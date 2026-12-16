/*
 * Service worker (MV3). It coordinates the popup, the content scripts and the offscreen document
 * and writes everything to IndexedDB at once, because Chrome stops this worker after about 30 s of
 * inactivity. The recording state lives in chrome.storage.session; the video state has its own key
 * because the offscreen document updates it while a start or stop request is still in flight.
 */
importScripts(
  "lib/logger.js", "lib/allowlist.js", "lib/mask.js", "lib/selectors.js", "lib/steps.js", "lib/zip.js",
  "lib/session.js", "lib/store.js",
);

(function () {
  "use strict";

  const libs = globalThis.__qaSquadLibs;
  const { allowlist: allowlistLib, mask, steps: stepLib, session: sessionLib, store } = libs;
  const logger = libs.logger.createLogger("worker", "warn");

  const STATE_KEY = "qa.recording";
  const VIDEO_KEY = "qa.video";
  const OFFSCREEN_PATH = "src/offscreen.html";
  const MAIN_SCRIPTS = ["src/lib/mask.js", "src/lib/har.js", "src/lib/wrapper.js", "src/main-world.js"];
  const ISOLATED_SCRIPTS = ["src/lib/allowlist.js", "src/lib/mask.js", "src/lib/selectors.js", "src/lib/steps.js", "src/content.js"];
  const SCRIPT_IDS = ["qa-squad-main", "qa-squad-content"];
  const KEEPALIVE_PORT = "qa-keepalive";
  const MAX_EVENTS_PER_MESSAGE = 500;
  const MIN_SHOT_INTERVAL_MS = 600;
  const NAVIGATE_SHOT_DELAY_MS = 800;
  const VIDEO_START_TIMEOUT_MS = 5000;
  const VIDEO_STOP_TIMEOUT_MS = 10000;
  const POLL_MS = 100;
  const DEFAULT_VIEWPORT = { width: 1280, height: 720 };
  const BADGE_COLOR = "#c62828";
  const EVENT_KINDS = new Set(["net", "console"]);
  let lastShotMs = 0; // in memory on purpose: it only throttles screenshots and must not race the stored state

  // ------------------------------------------------------------------ state
  async function readKey(key) {
    return (await chrome.storage.session.get(key))[key] || null;
  }

  async function writeKey(key, value) {
    if (value === null) await chrome.storage.session.remove(key);
    else await chrome.storage.session.set({ [key]: value });
  }

  let chain = Promise.resolve();
  function serialized(work) {
    const run = chain.then(work, work);
    chain = run.catch((error) => logger.warn("task failed", error));
    return run;
  }

  async function waitFor(check, timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const value = await check();
      if (value) return value;
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
    return null;
  }

  function randomHex() {
    return Array.from(crypto.getRandomValues(new Uint8Array(4)), (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function setBadge(text) {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color: BADGE_COLOR });
  }

  // ------------------------------------------------------------------ content scripts
  async function registerScripts(origins) {
    await unregisterScripts();
    const common = { matches: origins, allFrames: true, runAt: "document_start", persistAcrossSessions: false };
    await chrome.scripting.registerContentScripts([
      { id: SCRIPT_IDS[0], js: MAIN_SCRIPTS, world: "MAIN", ...common },
      { id: SCRIPT_IDS[1], js: ISOLATED_SCRIPTS, world: "ISOLATED", ...common },
    ]);
  }

  async function unregisterScripts() {
    const existing = await chrome.scripting.getRegisteredContentScripts({ ids: SCRIPT_IDS });
    if (existing.length) await chrome.scripting.unregisterContentScripts({ ids: existing.map((s) => s.id) });
  }

  async function injectIntoTab(tabId) {
    const target = { tabId, allFrames: true };
    await chrome.scripting.executeScript({ target, files: MAIN_SCRIPTS, world: "MAIN" });
    await chrome.scripting.executeScript({ target, files: ISOLATED_SCRIPTS, world: "ISOLATED" });
  }

  // ------------------------------------------------------------------ video (tabCapture + offscreen)
  async function hasOffscreenDocument() {
    const contexts = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] });
    return contexts.length > 0;
  }

  async function startVideo(state) {
    try {
      await writeKey(VIDEO_KEY, { requested: true });
      const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: state.tabId });
      if (!(await hasOffscreenDocument())) {
        await chrome.offscreen.createDocument({
          url: OFFSCREEN_PATH, reasons: ["USER_MEDIA"], justification: "Record the active tab to a WebM file with MediaRecorder",
        });
      }
      await chrome.runtime.sendMessage({ target: "offscreen", type: "start", streamId, session: state.id });
      const started = await waitFor(async () => {
        const video = await readKey(VIDEO_KEY);
        return video && (video.startedMs || video.failed) ? video : null;
      }, VIDEO_START_TIMEOUT_MS);
      return Boolean(started && started.startedMs);
    } catch (error) {
      logger.warn("video could not start", error);
      return false;
    }
  }

  async function stopVideo() {
    const video = await readKey(VIDEO_KEY);
    if (!video || !video.startedMs) return video;
    await chrome.runtime.sendMessage({ target: "offscreen", type: "stop" }).catch((error) => logger.debug("offscreen gone", error));
    const finished = await waitFor(async () => {
      const current = await readKey(VIDEO_KEY);
      return current && (current.finished || current.failed) ? current : null;
    }, VIDEO_STOP_TIMEOUT_MS);
    if (await hasOffscreenDocument()) await chrome.offscreen.closeDocument();
    return finished || video;
  }

  // ------------------------------------------------------------------ start and stop
  function validateStart(request) {
    const allowlist = request.allowlist || [];
    if (!allowlist.length) throw new Error("allowlist-empty");
    if (allowlistLib.invalidEntries(allowlist).length) throw new Error("allowlist-invalid");
  }

  async function startRecording(request) {
    validateStart(request);
    if (await readKey(STATE_KEY)) throw new Error("already-recording");
    const tab = await chrome.tabs.get(request.tabId);
    if (!allowlistLib.matchesAllowlist(tab.url, request.allowlist)) throw new Error("tab-not-allowlisted");
    const origins = allowlistLib.originPatterns(request.allowlist);
    if (!(await chrome.permissions.contains({ origins }))) throw new Error("permission-missing");
    const startedMs = Date.now();
    const state = {
      id: sessionLib.newSessionId(startedMs, randomHex()), tabId: tab.id, windowId: tab.windowId,
      title: String(request.title || "").trim() || "Recording " + new Date(startedMs).toISOString(),
      startedMs, startUrl: mask.redactUrl(tab.url).url, userAgent: navigator.userAgent,
      viewport: { width: tab.width || DEFAULT_VIEWPORT.width, height: tab.height || DEFAULT_VIEWPORT.height },
      allowlist: request.allowlist, options: request.options || {}, seq: 0, lastNavUrl: null,
    };
    await writeKey(VIDEO_KEY, null);
    await writeKey(STATE_KEY, state);
    await registerScripts(origins);
    const warning = await injectIntoTab(tab.id).then(() => null, (error) => {
      logger.warn("could not inject into the current page", error);
      return "inject-failed";
    });
    if (state.options.video) await startVideo(state);
    setBadge("REC");
    return { ok: true, id: state.id, warning };
  }

  async function notifyContent(tabId) {
    await chrome.tabs.sendMessage(tabId, { type: "stop" }).catch((error) => logger.debug("no content script to stop", error));
  }

  async function stopRecording() {
    const state = await readKey(STATE_KEY);
    if (!state) return { ok: false, error: "not-recording" };
    const endedMs = Date.now();
    await unregisterScripts();
    await notifyContent(state.tabId);
    const video = state.options.video ? await stopVideo() : null;
    await store.put("sessions", {
      id: state.id, title: state.title, startedMs: state.startedMs, endedMs, startUrl: state.startUrl,
      userAgent: state.userAgent, viewport: state.viewport, allowlist: state.allowlist, options: state.options,
      video: video && video.startedMs && !video.failed ? { startedMs: video.startedMs } : null,
      recorderVersion: chrome.runtime.getManifest().version,
    });
    await writeKey(STATE_KEY, null);
    await writeKey(VIDEO_KEY, null);
    setBadge("");
    return { ok: true, id: state.id };
  }

  // ------------------------------------------------------------------ events from content scripts
  async function nextSeq(state) {
    state.seq += 1;
    await writeKey(STATE_KEY, state);
    return state.seq;
  }

  async function screenshot(state, seq, delayMs) {
    const now = Date.now();
    if (!state.options.frames || now - lastShotMs < MIN_SHOT_INTERVAL_MS) return;
    lastShotMs = now;
    try {
      if (delayMs) await new Promise((resolve) => setTimeout(resolve, delayMs));
      const dataUrl = await chrome.tabs.captureVisibleTab(state.windowId, { format: "jpeg", quality: 60 });
      const blob = await (await fetch(dataUrl)).blob();
      await store.addMany("frames", [{ session: state.id, seq, blob }]);
    } catch (error) {
      logger.warn("screenshot skipped", error);
    }
  }

  async function addStep(state, envelope) {
    const seq = await nextSeq(state);
    await store.addMany("events", [{
      session: state.id, kind: "step", seq, tsMs: envelope.tsMs, step: envelope.step, redactions: envelope.redactions || 0,
    }]);
    const delay = envelope.step.type === "navigate" ? NAVIGATE_SHOT_DELAY_MS : 0;
    screenshot(state, seq, delay).catch((error) => logger.warn("screenshot failed", error));
  }

  async function addNavigation(state, url, always) {
    if (!always && !stepLib.shouldRecordRoute(state.lastNavUrl, url)) return;
    state.lastNavUrl = url;
    await addStep(state, stepLib.navigateStep(url, { nowMs: Date.now(), options: state.options }));
  }

  async function addEvents(state, events) {
    const rows = events
      .filter((e) => e && EVENT_KINDS.has(e.kind) && e.entry)
      .slice(0, MAX_EVENTS_PER_MESSAGE)
      .map((e) => ({ session: state.id, kind: e.kind, tsMs: Number(e.tsMs) || Date.now(), entry: e.entry, redactions: e.redactions || 0 }));
    if (rows.length) await store.addMany("events", rows);
  }

  async function addAssertion(state, assertion, tsMs) {
    await store.addMany("events", [{ session: state.id, kind: "assertion", tsMs: tsMs || Date.now(), assertion }]);
  }

  function isTopFrame(sender) {
    return sender.frameId === 0;
  }

  const CONTENT_HANDLERS = {
    hello: async (state) => ({ record: true, allowlist: state.allowlist, options: state.options }),
    "page-load": (state, message, sender) => isTopFrame(sender) && addNavigation(state, message.url, true),
    route: (state, message, sender) => isTopFrame(sender) && addNavigation(state, message.url, false),
    step: (state, message) => addStep(state, message.envelope),
    events: (state, message) => addEvents(state, message.events || []),
    assertion: (state, message) => addAssertion(state, message.assertion, message.tsMs),
  };

  async function onContentMessage(message, sender) {
    const state = await readKey(STATE_KEY);
    const recorded = state && sender.tab && sender.tab.id === state.tabId && allowlistLib.matchesAllowlist(sender.url, state.allowlist);
    if (!recorded || !Object.hasOwn(CONTENT_HANDLERS, message.type)) return { record: false };
    const result = await CONTENT_HANDLERS[message.type](state, message, sender);
    return result && typeof result === "object" ? result : { ok: true };
  }

  // ------------------------------------------------------------------ popup requests
  async function assertUrl(state) {
    const tab = await chrome.tabs.get(state.tabId);
    const assertion = stepLib.userAssertion("url", mask.redactUrl(tab.url).url);
    if (!assertion) return { ok: false, error: "nothing-to-assert" };
    await addAssertion(state, assertion, Date.now());
    return { ok: true };
  }

  async function assertSelection(state) {
    const answer = await chrome.tabs.sendMessage(state.tabId, { type: "assert-selection" }, { frameId: 0 }).catch(() => null);
    return answer && answer.ok ? { ok: true } : { ok: false, error: "no-selection" };
  }

  async function assertElement(state) {
    await chrome.tabs.sendMessage(state.tabId, { type: "pick-element" }, { frameId: 0 });
    return { ok: true };
  }

  const POPUP_HANDLERS = {
    start: (_state, message) => startRecording(message),
    stop: () => stopRecording(),
    "assert-url": assertUrl,
    "assert-text": assertSelection,
    "assert-element": assertElement,
  };

  async function onPopupMessage(message) {
    const state = await readKey(STATE_KEY);
    if (message.type !== "start" && !state) return { ok: false, error: "not-recording" };
    return POPUP_HANDLERS[message.type](state, message);
  }

  // ------------------------------------------------------------------ offscreen document
  const OFFSCREEN_HANDLERS = {
    "video-started": (message) => writeKey(VIDEO_KEY, { requested: true, startedMs: message.startedMs }),
    "video-finished": async (message) => writeKey(VIDEO_KEY, { ...(await readKey(VIDEO_KEY)), finished: true, chunks: message.chunks, bytes: message.bytes }),
    "video-failed": async (message) => writeKey(VIDEO_KEY, { ...(await readKey(VIDEO_KEY)), failed: true, error: String(message.error || "") }),
  };

  // ------------------------------------------------------------------ wiring
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (sender.id !== chrome.runtime.id || !message || typeof message !== "object") return false;
    if (message.target === "background" && Object.hasOwn(OFFSCREEN_HANDLERS, message.type)) {
      OFFSCREEN_HANDLERS[message.type](message).catch((error) => logger.warn("offscreen message failed", error));
      return false;
    }
    const isPopup = !sender.tab && message.target === "worker" && Object.hasOwn(POPUP_HANDLERS, message.type);
    const isContent = Boolean(sender.tab) && typeof message.type === "string";
    if (!isPopup && !isContent) return false;
    const handler = isPopup ? onPopupMessage : (m) => onContentMessage(m, sender);
    serialized(() => handler(message)).then(sendResponse, (error) => sendResponse({ ok: false, error: String(error && error.message ? error.message : error) }));
    return true;
  });

  chrome.runtime.onConnect.addListener((port) => {
    if (port.name === KEEPALIVE_PORT) port.onMessage.addListener(() => logger.debug("keepalive"));
  });

  chrome.tabs.onRemoved.addListener((tabId) => {
    serialized(async () => {
      const state = await readKey(STATE_KEY);
      if (state && state.tabId === tabId) await stopRecording();
    });
  });
})();
