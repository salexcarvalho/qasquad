/*
 * MAIN-world wrapper of fetch, XMLHttpRequest, console.*, window errors and history routing
 * (ADR 0001). `installWrappers(win, emit, options)` is a pure factory over a window-like object so
 * it can be tested under `node --test` with fakes. Every observation is redacted here, before it
 * leaves the page, and only emitted; nothing is stored in the page.
 *
 * Emitted events:
 *   {kind: "net", tsMs, entry, redactions}      HAR entry (see har.js)
 *   {kind: "console", tsMs, entry, redactions}  console.jsonl line (without step_ref)
 *   {kind: "route", tsMs, url}                  history.pushState/replaceState/popstate/hashchange
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;
  const mask = isNode ? require("./mask.js") : root.__qaSquadLibs.mask;
  const harLib = isNode ? require("./har.js") : root.__qaSquadLibs.har;

  const CONSOLE_LEVELS = ["debug", "log", "info", "warn", "error"];
  const MAX_TEXT = 2000;
  const MAX_STACK = 4000;
  const MAX_DEPTH = 3;

  function clip(text, max) {
    const value = String(text);
    return value.length > max ? value.slice(0, max) + "..." : value;
  }

  function formatArg(arg, depth) {
    if (typeof arg === "string") return arg;
    if (arg instanceof Error) return arg.message + (arg.stack ? "\n" + arg.stack : "");
    if (arg === null || typeof arg !== "object") return String(arg);
    if (depth >= MAX_DEPTH) return "[object]";
    try {
      const seen = new WeakSet();
      return JSON.stringify(arg, (_key, value) => {
        if (typeof value === "object" && value !== null) {
          if (seen.has(value)) return "[circular]";
          seen.add(value);
        }
        return typeof value === "bigint" ? String(value) : value;
      });
    } catch (_error) {
      return Object.prototype.toString.call(arg);
    }
  }

  function absoluteUrl(url, base) {
    try {
      return new URL(String(url), base).href;
    } catch (_error) {
      return String(url);
    }
  }

  function mimeOf(headers) {
    const found = (headers || []).find((h) => h.name.toLowerCase() === "content-type");
    return found ? found.value.split(";")[0].trim() : "";
  }

  function parseRawHeaders(raw) {
    return String(raw || "").split(/\r?\n/).filter(Boolean).map((line) => {
      const at = line.indexOf(":");
      return at === -1 ? { name: line.trim(), value: "" } : { name: line.slice(0, at).trim(), value: line.slice(at + 1).trim() };
    });
  }

  /** Shared state of one installation: emitters, the restore list and the failure counter. */
  function createContext(win, emit, options) {
    const opts = { captureBodies: false, bodyLimit: mask.DEFAULT_BODY_LIMIT, now: () => Date.now(), ...(options || {}) };
    const ctx = { win, opts, restore: [], listeners: [], failures: 0 };
    ctx.send = (event) => {
      try {
        emit(event);
      } catch (_error) {
        ctx.failures += 1;
      }
    };
    ctx.emitNet = (raw) => {
      const built = harLib.buildEntry(raw, { captureBodies: opts.captureBodies, bodyLimit: opts.bodyLimit });
      ctx.send({ kind: "net", tsMs: raw.startedMs, entry: built.entry, redactions: built.redactions });
    };
    ctx.emitConsole = (level, source, text, extra) => {
      const cleanText = mask.redactText(clip(text, MAX_TEXT));
      const entry = { ts: new Date(opts.now()).toISOString(), level, source, text: cleanText.text };
      let redactions = cleanText.count;
      if (extra && extra.stack) {
        const stack = mask.redactText(clip(extra.stack, MAX_STACK));
        entry.stack = stack.text;
        redactions += stack.count;
      }
      entry.url = mask.redactUrl((extra && extra.url) || win.location.href).url;
      ctx.send({ kind: "console", tsMs: opts.now(), entry, redactions });
    };
    return ctx;
  }

  function patch(ctx, target, name, replacement) {
    const original = target[name];
    if (typeof original !== "function") return;
    target[name] = replacement(original);
    ctx.restore.push(() => {
      target[name] = original;
    });
  }

  function listen(ctx, type, handler) {
    ctx.win.addEventListener(type, handler);
    ctx.listeners.push([type, handler]);
  }

  // ---- fetch
  function fetchRequest(ctx, input, init) {
    const isObject = typeof input === "object" && input !== null;
    const request = isObject && typeof input.url === "string" ? input : null;
    const settings = init || {};
    return {
      method: settings.method || (request && request.method) || "GET",
      url: absoluteUrl(request ? request.url : input, ctx.win.location.href),
      requestHeaders: harLib.headersToList(settings.headers || (request && request.headers)),
      requestBody: typeof settings.body === "string" ? settings.body : null,
    };
  }

  function fetchSize(response) {
    const getter = response.headers && response.headers.get;
    return Number((getter && response.headers.get("content-length")) || 0);
  }

  function finishFetch(ctx, base, started, response) {
    const responseHeaders = harLib.headersToList(response.headers);
    const raw = {
      ...base, status: response.status, statusText: response.statusText, responseHeaders,
      mimeType: mimeOf(responseHeaders), size: fetchSize(response), startedMs: started,
      durationMs: ctx.opts.now() - started, initiator: "fetch", responseBody: null,
    };
    if (!ctx.opts.captureBodies || typeof response.clone !== "function") {
      ctx.emitNet(raw);
      return;
    }
    Promise.resolve()
      .then(() => response.clone().text())
      .then((text) => ctx.emitNet({ ...raw, responseBody: text, size: raw.size || text.length }))
      .catch(() => ctx.emitNet(raw));
  }

  function failedFetch(ctx, base, started, error) {
    ctx.emitNet({
      ...base, status: 0, statusText: String(error && error.message ? error.message : error),
      responseHeaders: [], mimeType: "", size: 0, startedMs: started,
      durationMs: ctx.opts.now() - started, initiator: "fetch",
    });
  }

  function patchFetch(ctx) {
    patch(ctx, ctx.win, "fetch", (original) => function qaFetch(input, init) {
      const started = ctx.opts.now();
      const base = fetchRequest(ctx, input, init);
      return Reflect.apply(original, this, [input, init]).then(
        (response) => {
          finishFetch(ctx, base, started, response);
          return response;
        },
        (error) => {
          failedFetch(ctx, base, started, error);
          throw error;
        },
      );
    });
  }

  // ---- XMLHttpRequest
  function finishXhr(ctx, xhr, state) {
    const responseHeaders = parseRawHeaders(xhr.getAllResponseHeaders());
    const textual = xhr.responseType === "" || xhr.responseType === "text";
    const responseBody = ctx.opts.captureBodies && textual ? xhr.responseText : null;
    ctx.emitNet({
      method: state.method, url: state.url, requestHeaders: state.requestHeaders, requestBody: state.body,
      status: xhr.status, statusText: xhr.statusText, responseHeaders, mimeType: mimeOf(responseHeaders),
      responseBody, size: responseBody ? responseBody.length : Number(xhr.getResponseHeader("content-length") || 0),
      startedMs: state.started, durationMs: ctx.opts.now() - state.started, initiator: "xhr",
    });
  }

  function patchXhr(ctx) {
    const XHR = ctx.win.XMLHttpRequest;
    if (!XHR || !XHR.prototype) return;
    const states = new WeakMap();
    patch(ctx, XHR.prototype, "open", (original) => function qaOpen(method, url) {
      states.set(this, { method, url: absoluteUrl(url, ctx.win.location.href), requestHeaders: [], body: null });
      return Reflect.apply(original, this, arguments);
    });
    patch(ctx, XHR.prototype, "setRequestHeader", (original) => function qaSetHeader(name, value) {
      const state = states.get(this);
      if (state) state.requestHeaders.push({ name, value });
      return Reflect.apply(original, this, arguments);
    });
    patch(ctx, XHR.prototype, "send", (original) => function qaSend(body) {
      const state = states.get(this);
      if (state) {
        state.started = ctx.opts.now();
        state.body = typeof body === "string" ? body : null;
        this.addEventListener("loadend", () => finishXhr(ctx, this, state));
      }
      return Reflect.apply(original, this, arguments);
    });
  }

  // ---- console, errors and rejections
  function patchConsole(ctx) {
    for (const level of CONSOLE_LEVELS) {
      patch(ctx, ctx.win.console, level, (original) => function qaConsole(...args) {
        const extra = level === "error" ? { stack: new Error("console.error").stack } : null;
        ctx.emitConsole(level, "console", args.map((a) => formatArg(a, 0)).join(" "), extra);
        return Reflect.apply(original, this, args);
      });
    }
  }

  function listenForErrors(ctx) {
    listen(ctx, "error", (event) => {
      if (!event || !event.message) return;
      ctx.emitConsole("error", "window.onerror", event.message, { stack: event.error && event.error.stack, url: event.filename });
    });
    listen(ctx, "unhandledrejection", (event) => {
      const reason = event && event.reason;
      const text = formatArg(reason === undefined ? "unhandled rejection" : reason, 0);
      ctx.emitConsole("error", "unhandledrejection", text, { stack: reason && reason.stack });
    });
  }

  // ---- history routing (SPA navigation)
  function patchRouting(ctx) {
    const route = () => ctx.send({ kind: "route", tsMs: ctx.opts.now(), url: ctx.win.location.href });
    if (ctx.win.history) {
      for (const name of ["pushState", "replaceState"]) {
        patch(ctx, ctx.win.history, name, (original) => function qaHistory() {
          const result = Reflect.apply(original, this, arguments);
          route();
          return result;
        });
      }
    }
    listen(ctx, "popstate", route);
    listen(ctx, "hashchange", route);
  }

  /** Install every wrapper. Returns {failures(), configure(partial), uninstall()}. */
  function installWrappers(win, emit, options) {
    const ctx = createContext(win, emit, options);
    patchFetch(ctx);
    patchXhr(ctx);
    patchConsole(ctx);
    listenForErrors(ctx);
    patchRouting(ctx);
    return {
      failures: () => ctx.failures,
      configure: (partial) => Object.assign(ctx.opts, partial || {}),
      uninstall() {
        ctx.restore.splice(0).reverse().forEach((undo) => undo());
        ctx.listeners.splice(0).forEach(([type, handler]) => win.removeEventListener(type, handler));
      },
    };
  }

  const api = { CONSOLE_LEVELS, formatArg, installWrappers };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).wrapper = api;
  }
})(globalThis);
