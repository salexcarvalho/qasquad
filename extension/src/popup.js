/*
 * Popup: start and stop a recording, add assertions, list saved recordings and export one as a
 * ZIP. Exporting runs here (not in the service worker) because the ZIP is handed to the browser
 * as a Blob download and the popup shares IndexedDB with the worker.
 */
(function () {
  "use strict";

  const libs = globalThis.__qaSquadLibs;
  const { allowlist: allowlistLib, session: sessionLib, zip: zipLib, store, bridge: bridgeLib } = libs;

  const STATE_KEY = "qa.recording";
  const POLL_MS = 1000;
  const RECENT_STEPS = 6;
  const MAX_SAVED = 10;
  const BLOB_URL_TTL_MS = 60000;
  const $ = (id) => document.getElementById(id);
  const t = (key, subs) => chrome.i18n.getMessage(key, subs) || key;

  function applyI18n() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
  }

  function showMessage(key, subs, kind) {
    $("message").textContent = key ? t(key, subs) : "";
    $("message").className = kind === "ok" ? "ok" : "";
  }

  function workerCall(message) {
    return chrome.runtime.sendMessage({ target: "worker", ...message });
  }

  // ------------------------------------------------------------------ live view
  function stepLabel(row) {
    const step = row.step;
    return step.type + " " + (step.name || step.url || step.key || "");
  }

  async function renderLive(state) {
    $("idle").hidden = true;
    $("live").hidden = false;
    $("live-status").textContent = t("statusRecording", [state.id]);
    const events = await store.bySession("events", state.id);
    const stepRows = events.filter((e) => e.kind === "step");
    const countOf = (kind) => String(events.filter((e) => e.kind === kind).length);
    $("counters").textContent = t("counters", [String(stepRows.length), countOf("console"), countOf("net")]);
    $("recent").replaceChildren(...stepRows.slice(-RECENT_STEPS).map((row) => {
      const item = document.createElement("li");
      item.textContent = stepLabel(row);
      return item;
    }));
  }

  async function refresh() {
    const state = (await chrome.storage.session.get(STATE_KEY))[STATE_KEY];
    if (state) {
      await renderLive(state);
    } else {
      $("live").hidden = true;
      $("idle").hidden = false;
    }
    await renderSaved();
  }

  // ------------------------------------------------------------------ start and stop
  function readOptions() {
    return {
      video: $("opt-video").checked, frames: $("opt-frames").checked,
      captureBodies: $("opt-bodies").checked, maskAll: $("opt-mask-all").checked,
    };
  }

  async function onStart() {
    showMessage("");
    const allowlist = allowlistLib.parseAllowlist($("allowlist").value);
    if (!allowlist.length || allowlistLib.invalidEntries(allowlist).length) {
      showMessage("errAllowlist");
      return;
    }
    // Must run first: Chrome only shows the permission prompt inside the click's user gesture.
    const granted = await chrome.permissions.request({ origins: allowlistLib.originPatterns(allowlist) });
    if (!granted) {
      showMessage("errPermission");
      return;
    }
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const answer = await workerCall({ type: "start", tabId: tab.id, title: $("title").value, allowlist, options: readOptions() });
    if (!answer.ok) showMessage("errStart", [String(answer.error)]);
    else if (answer.warning) showMessage("warnInject");
    await refresh();
  }

  async function onStop() {
    const answer = await workerCall({ type: "stop" });
    if (!answer.ok) showMessage("errStop", [String(answer.error)]);
    await refresh();
    const settings = await bridgeLib.loadSettings(chrome.storage.local);
    if (answer.ok && bridgeLib.daemonEnabled(settings)) await onSend(answer.id);
  }

  async function onAssert(type) {
    showMessage("");
    const answer = await workerCall({ type });
    if (!answer.ok) showMessage("errAssert", [String(answer.error)]);
  }

  // ------------------------------------------------------------------ saved recordings and export
  async function bytesOf(blob) {
    return new Uint8Array(await blob.arrayBuffer());
  }

  async function loadVideo(meta) {
    if (!meta.video) return null;
    const chunks = (await store.bySession("video", meta.id)).sort((a, b) => a.seq - b.seq);
    if (!chunks.length) return null;
    const blob = new Blob(chunks.map((c) => c.blob), { type: "video/webm" });
    return { startedMs: meta.video.startedMs, bytes: await bytesOf(blob) };
  }

  async function loadFrames(id) {
    const frames = {};
    for (const row of await store.bySession("frames", id)) frames[row.seq] = await bytesOf(row.blob);
    return frames;
  }

  async function buildExport(id) {
    const meta = await store.get("sessions", id);
    if (!meta) throw new Error("unknown-session");
    const events = await store.bySession("events", id);
    return sessionLib.buildSession({
      id: meta.id, title: meta.title, startUrl: meta.startUrl, startedMs: meta.startedMs, endedMs: meta.endedMs,
      userAgent: meta.userAgent, viewport: meta.viewport, recorderVersion: meta.recorderVersion,
      allowlist: meta.allowlist, events, video: await loadVideo(meta), frames: await loadFrames(id),
    });
  }

  function download(name, bytes) {
    const url = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), BLOB_URL_TTL_MS);
  }

  function errorText(error) {
    return String(error && error.message ? error.message : error);
  }

  /** Build the session; a session that still holds an unmasked value is never exported (fail closed). */
  async function builtOrRefuse(id) {
    const built = await buildExport(id);
    if (!built.leaks.length) return built;
    showMessage("errLeak", [built.leaks.map((l) => l.file + ": " + l.rule).join(", ")]);
    return null;
  }

  function downloadZip(id, built) {
    download("qa-session-" + id + ".zip", zipLib.createZip(sessionLib.zipEntries(id, built.files)));
  }

  async function onExport(id) {
    showMessage("");
    try {
      const built = await builtOrRefuse(id);
      if (built) downloadZip(id, built);
    } catch (error) {
      showMessage("errExport", [errorText(error)]);
    }
  }

  /** Send to the daemon; when it is down (refuses the key, or does not prove it is the daemon) fall back to the ZIP download. */
  async function onSend(id) {
    showMessage("");
    try {
      const built = await builtOrRefuse(id);
      if (!built) return;
      const settings = await bridgeLib.loadSettings(chrome.storage.local);
      try {
        const client = bridgeLib.createClient({ port: settings.port, key: settings.key });
        const result = await client.sendSession(id, built.files);
        showMessage("msgSent", [result.id], "ok");
      } catch (error) {
        if (!bridgeLib.shouldFallback(error)) throw error;
        downloadZip(id, built);
        showMessage("msgFallbackZip", [errorText(error)]);
      }
    } catch (error) {
      showMessage("errSend", [errorText(error)]);
    }
  }

  async function onDelete(id) {
    await store.removeSession(id);
    await renderSaved();
  }

  function savedRow(meta, daemonOn) {
    const item = document.createElement("li");
    const label = document.createElement("span");
    label.className = "label";
    label.textContent = meta.title + " (" + new Date(meta.startedMs).toLocaleString() + ")";
    label.title = meta.id;
    const exportButton = document.createElement("button");
    exportButton.type = "button";
    exportButton.textContent = t("btnExport");
    exportButton.addEventListener("click", () => onExport(meta.id));
    const deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.textContent = t("btnDelete");
    deleteButton.addEventListener("click", () => onDelete(meta.id));
    item.append(label);
    if (daemonOn) {
      const sendButton = document.createElement("button");
      sendButton.type = "button";
      sendButton.textContent = t("btnSend");
      sendButton.addEventListener("click", () => onSend(meta.id));
      item.append(sendButton);
    }
    item.append(exportButton, deleteButton);
    return item;
  }

  async function renderSaved() {
    const rows = (await store.list("sessions")).sort((a, b) => b.startedMs - a.startedMs).slice(0, MAX_SAVED);
    const daemonOn = bridgeLib.daemonEnabled(await bridgeLib.loadSettings(chrome.storage.local));
    $("sessions").replaceChildren(...rows.map((row) => savedRow(row, daemonOn)));
    if (!rows.length) {
      const empty = document.createElement("li");
      empty.textContent = t("savedEmpty");
      $("sessions").replaceChildren(empty);
    }
  }

  // ------------------------------------------------------------------ init
  async function prefillAllowlist() {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    try {
      const url = new URL(tab.url);
      if (url.protocol === "http:" || url.protocol === "https:") $("allowlist").value = url.host;
    } catch (_error) {
      $("allowlist").placeholder = "example.com";
    }
  }

  applyI18n();
  $("open-options").addEventListener("click", () => chrome.runtime.openOptionsPage());
  $("start").addEventListener("click", onStart);
  $("stop").addEventListener("click", onStop);
  $("assert-url").addEventListener("click", () => onAssert("assert-url"));
  $("assert-text").addEventListener("click", () => onAssert("assert-text"));
  $("assert-element").addEventListener("click", () => onAssert("assert-element"));
  prefillAllowlist().then(refresh);
  setInterval(refresh, POLL_MS);
})();
