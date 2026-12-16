/*
 * Bridge to the local qa-squad daemon (ADR 0002). Pure functions over an injected `fetch`, so the
 * same file runs in the popup, the options page and `node --test`. The daemon listens on loopback
 * only; the extension never talks to any other host. The token lives in chrome.storage.local,
 * which web pages cannot read.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;

  // The daemon binds this address and no other: it is the whole network surface of the bridge.
  const LOOPBACK_HOST = "127.0.0.1";
  const DEFAULT_PORT = 47615;
  const SETTINGS_KEY = "qa.bridge";
  const CHUNK_BYTES = 4 * 1024 * 1024;
  const VIDEO_FILE = "video.webm";
  const SUMS_FILE = "SHA256SUMS";
  const JSON_HEADERS = { "Content-Type": "application/json" };
  const FALLBACK_STATUSES = [401, 403];
  const SERVER_ERROR = 500;
  const MODES = ["daemon", "zip"];

  /** The daemon cannot be reached at all: the caller should fall back to the ZIP export. */
  class DaemonDown extends Error {
    constructor(message) {
      super(message);
      this.name = "DaemonDown";
    }
  }

  /** The daemon answered with an error status. */
  class DaemonRejected extends Error {
    constructor(status, message) {
      super(message);
      this.name = "DaemonRejected";
      this.status = status;
    }
  }

  function isValidPort(port) {
    return Number.isInteger(port) && port > 0 && port < 65536;
  }

  function baseUrl(port) {
    if (!isValidPort(port)) throw new Error("invalid port");
    return "http://" + LOOPBACK_HOST + ":" + port;
  }

  /** True when a failed send should end in the ZIP download instead of an error. */
  function shouldFallback(error) {
    if (error instanceof DaemonDown) return true;
    return error instanceof DaemonRejected && (FALLBACK_STATUSES.includes(error.status) || error.status >= SERVER_ERROR);
  }

  function sessionPath(id, tail) {
    return "/v1/sessions/" + encodeURIComponent(id) + tail;
  }

  function encodePath(name) {
    return name.split("/").map(encodeURIComponent).join("/");
  }

  function createClient(options) {
    const fetchFn = options.fetch || globalThis.fetch.bind(globalThis);
    const base = baseUrl(options.port);

    async function call(method, path, extra) {
      const headers = { ...(extra && extra.headers) };
      if (options.token) headers.Authorization = "Bearer " + options.token;
      let reply;
      try {
        reply = await fetchFn(base + path, { method, headers, body: extra && extra.body });
      } catch (error) {
        throw new DaemonDown(String(error && error.message ? error.message : error));
      }
      const text = await reply.text();
      let data = {};
      try {
        data = text ? JSON.parse(text) : {};
      } catch (_error) {
        data = { error: text.slice(0, 200) };
      }
      if (!reply.ok) throw new DaemonRejected(reply.status, data.error || "HTTP " + reply.status);
      return data;
    }

    const json = (method, path, body) => call(method, path, { headers: JSON_HEADERS, body: JSON.stringify(body || {}) });

    async function health() {
      try {
        const data = await call("GET", "/v1/health");
        return data.service === "qa-squad-daemon";
      } catch (error) {
        if (error instanceof DaemonDown || error instanceof DaemonRejected) return false;
        throw error;
      }
    }

    async function pair(code) {
      const data = await json("POST", "/v1/pair", { code });
      if (typeof data.token !== "string" || !data.token) throw new DaemonRejected(502, "no token in the reply");
      return data.token;
    }

    async function putChunks(id, bytes, chunkBytes) {
      let index = 0;
      for (let at = 0; at < bytes.length; at += chunkBytes) {
        await call("PUT", sessionPath(id, "/chunks/video?index=" + index), { body: bytes.slice(at, at + chunkBytes) });
        index += 1;
      }
    }

    async function openUpload(id) {
      try {
        return await json("POST", "/v1/sessions", { id });
      } catch (error) {
        if (!(error instanceof DaemonRejected) || error.status !== 409) throw error;
        await abort(id);
        return json("POST", "/v1/sessions", { id });
      }
    }

    function abort(id) {
      return call("DELETE", sessionPath(id, "/upload")).catch(() => undefined);
    }

    /** Upload the files built by session.buildSession and finish; returns {id, status}. */
    async function sendSession(id, files, sendOptions) {
      const opts = sendOptions || {};
      await openUpload(id);
      try {
        const names = Object.keys(files).filter((n) => n !== VIDEO_FILE && n !== SUMS_FILE).sort();
        for (const name of names) {
          await call("PUT", sessionPath(id, "/files/" + encodePath(name)), { body: files[name] });
        }
        if (files[VIDEO_FILE]) await putChunks(id, files[VIDEO_FILE], opts.chunkBytes || CHUNK_BYTES);
        await call("PUT", sessionPath(id, "/files/" + SUMS_FILE), { body: files[SUMS_FILE] });
        return await json("POST", sessionPath(id, "/finish"), { force: opts.force === true });
      } catch (error) {
        await abort(id);
        throw error;
      }
    }

    return { health, pair, sendSession, abort };
  }

  function normalizeSettings(raw) {
    const value = raw && typeof raw === "object" ? raw : {};
    const port = Number(value.port);
    return {
      port: isValidPort(port) ? port : DEFAULT_PORT,
      token: typeof value.token === "string" ? value.token : "",
      mode: MODES.includes(value.mode) ? value.mode : "zip",
    };
  }

  async function loadSettings(area) {
    const stored = await area.get(SETTINGS_KEY);
    return normalizeSettings(stored[SETTINGS_KEY]);
  }

  async function saveSettings(area, settings) {
    await area.set({ [SETTINGS_KEY]: normalizeSettings(settings) });
  }

  /** The daemon mode is on only when it is selected and a token was obtained by pairing. */
  function daemonEnabled(settings) {
    return settings.mode === "daemon" && settings.token.length > 0;
  }

  const api = {
    LOOPBACK_HOST, DEFAULT_PORT, SETTINGS_KEY, CHUNK_BYTES, DaemonDown, DaemonRejected, isValidPort,
    baseUrl, shouldFallback, createClient, normalizeSettings, loadSettings, saveSettings, daemonEnabled,
  };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).bridge = api;
  }
})(globalThis);
