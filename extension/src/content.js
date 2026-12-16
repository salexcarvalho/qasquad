/*
 * Content script (isolated world, all frames). Records clicks, committed value changes, relevant
 * key presses, programmatic form submits and navigation, and relays the console and network
 * events of the MAIN-world wrapper to the service worker.
 *
 * It is registered only for the allowlisted origins while a recording runs, and it still asks the
 * service worker first: nothing is captured unless the answer says this tab and this URL are
 * being recorded. Masking happens here, before a value leaves the page (lib/mask.js).
 */
(function () {
  "use strict";

  const MARKER = "__qaSquadContentActive";
  const HELLO = "qa-squad:hello";
  const PING = "qa-squad:ping";
  const FLUSH_MS = 250;
  const ASSERT_DELAY_MS = 1000;
  const MAX_TEXT = 200;
  const INTERACTIVE = "a[href],button,input,select,textarea,summary,label,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[onclick]";
  const DESCRIBED_ATTRIBUTES = ["type", "name", "placeholder", "href", "role", "aria-label", "title", "alt", "list"];
  const BUTTON_INPUT_TYPES = ["submit", "button", "reset"];
  const BANNER_TAG = "qa-squad-recording-indicator";

  const libs = globalThis.__qaSquadLibs || {};
  if (globalThis[MARKER] || !libs.steps || !libs.allowlist) return;
  globalThis[MARKER] = true;
  const { steps: stepLib, allowlist: allowlistLib, selectors: selectorLib } = libs;

  const isTop = window === window.top;
  const state = { options: {}, port: null, pendingConfig: null, queue: [], lastActionMs: null, lastLabel: null, stopped: false };
  const cleanups = [];
  let flushTimer = null;

  // ------------------------------------------------------------------ messaging
  function toWorker(message) {
    return chrome.runtime.sendMessage(message).catch(() => shutdown());
  }

  function flush() {
    flushTimer = null;
    if (!state.queue.length) return;
    toWorker({ type: "events", events: state.queue.splice(0) });
  }

  function enqueue(event) {
    state.queue.push(event);
    if (!flushTimer) flushTimer = setTimeout(flush, FLUSH_MS);
  }

  function onMainWorldEvent(event) {
    const data = event.data;
    if (data.kind === "route") {
      if (isTop) toWorker({ type: "route", url: data.url });
    } else {
      enqueue(data);
    }
  }

  function connectMainWorld() {
    const onMessage = (event) => {
      const data = event.data;
      if (event.source !== window || !data || data.qaSquad !== HELLO || !event.ports.length || state.port) return;
      state.port = event.ports[0];
      state.port.onmessage = (e) => onMainWorldEvent(e);
      state.port.postMessage({ type: "ack" });
      if (state.pendingConfig) state.port.postMessage(state.pendingConfig);
    };
    window.addEventListener("message", onMessage);
    cleanups.push(() => window.removeEventListener("message", onMessage));
    window.postMessage({ qaSquad: PING }, "*");
  }

  function configureMainWorld(config) {
    state.pendingConfig = config;
    if (state.port) state.port.postMessage(config);
  }

  // ------------------------------------------------------------------ element description
  function eventElement(event) {
    const first = typeof event.composedPath === "function" ? event.composedPath()[0] : event.target;
    const node = first || event.target;
    return node && node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
  }

  function closestInteractive(element) {
    let current = element;
    for (let depth = 0; current && depth < 5; depth += 1) {
      if (current.matches && current.matches(INTERACTIVE)) return current;
      current = current.parentElement;
    }
    return element;
  }

  function textOf(node) {
    return selectorLib.collapse(node && (node.innerText || node.textContent)).slice(0, MAX_TEXT);
  }

  function labelTextOf(element) {
    if (!element.labels) return "";
    return selectorLib.collapse(Array.from(element.labels).map(textOf).join(" "));
  }

  function labelledByTextOf(element) {
    const ids = (element.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean);
    return selectorLib.collapse(ids.map((id) => textOf(element.ownerDocument.getElementById(id))).join(" "));
  }

  function pathOf(element) {
    const path = [];
    for (let node = element; node && node.nodeType === Node.ELEMENT_NODE; node = node.parentElement) {
      const siblings = node.parentElement ? Array.from(node.parentElement.children).filter((c) => c.tagName === node.tagName) : [node];
      path.unshift({ tag: node.tagName.toLowerCase(), id: node.id || "", classes: Array.from(node.classList || []), nth: siblings.indexOf(node) + 1, siblings: siblings.length });
    }
    return path;
  }

  function attributesOf(element) {
    const attrs = {};
    for (const name of [...DESCRIBED_ATTRIBUTES, ...selectorLib.TESTID_ATTRIBUTES]) {
      if (element.hasAttribute(name)) attrs[name] = element.getAttribute(name);
    }
    // The `value` attribute is read only for button-like inputs: it is their label, never typed data.
    const isButtonInput = element.tagName === "INPUT" && BUTTON_INPUT_TYPES.includes(String(element.type).toLowerCase());
    if (isButtonInput && element.hasAttribute("value")) attrs.value = element.getAttribute("value");
    return attrs;
  }

  function describeElement(element) {
    const labelText = labelTextOf(element);
    return {
      tag: element.tagName.toLowerCase(),
      id: element.id || "",
      classes: Array.from(element.classList || []),
      attrs: attributesOf(element),
      text: ["INPUT", "SELECT", "TEXTAREA"].includes(element.tagName) ? "" : textOf(element),
      labelText,
      labelledByText: labelledByTextOf(element),
      path: pathOf(element),
      field: {
        type: element.type || "",
        autocomplete: element.autocomplete || element.getAttribute("autocomplete") || "",
        name: element.getAttribute("name") || "",
        id: element.id || "",
        label: labelText,
        hasMaskAttribute: Boolean(element.closest("[data-qa-mask]")) || element.type === "file",
      },
    };
  }

  function stepContext() {
    const doc = document;
    return {
      nowMs: Date.now(),
      frame: framePath(),
      options: state.options,
      isUnique: (css) => {
        try {
          return doc.querySelectorAll(css).length === 1;
        } catch (_error) {
          return false;
        }
      },
    };
  }

  function framePath() {
    const path = [];
    let current = window;
    while (current !== current.top) {
      const parent = current.parent;
      let index = -1;
      for (let i = 0; i < parent.frames.length; i += 1) {
        if (parent.frames[i] === current) index = i;
      }
      path.unshift(Math.max(index, 0));
      current = parent;
    }
    return path;
  }

  // ------------------------------------------------------------------ recording
  function sendStep(built) {
    state.lastActionMs = built.tsMs;
    toWorker({ type: "step", envelope: built });
  }

  function headingText() {
    const heading = document.querySelector("h1, [role=heading][aria-level='1']");
    return { heading: textOf(heading), title: document.title };
  }

  function scheduleAssertions() {
    const before = headingText();
    setTimeout(() => {
      const after = headingText();
      for (const assertion of [stepLib.suggestTextAssertion(before.heading, after.heading), stepLib.suggestTitleAssertion(before.title, after.title)]) {
        if (assertion) toWorker({ type: "assertion", assertion, tsMs: Date.now() });
      }
    }, ASSERT_DELAY_MS);
  }

  function isOwnUi(element) {
    return Boolean(element && element.tagName && element.tagName.toLowerCase() === BANNER_TAG);
  }

  function onClick(event, double) {
    const target = eventElement(event);
    if (!event.isTrusted || !target || isOwnUi(target)) return;
    const element = closestInteractive(target);
    const label = element.tagName === "LABEL" ? element.control : null;
    const duplicate = state.lastLabel && state.lastLabel.control === element && Date.now() - state.lastLabel.ms < 150;
    if (label) state.lastLabel = { control: label, ms: Date.now() };
    if (duplicate) return;
    sendStep(stepLib.clickStep(describeElement(element), stepContext(), double));
    scheduleAssertions();
  }

  function valueOf(element) {
    const type = String(element.type || "").toLowerCase();
    if (type === "checkbox" || type === "radio") return String(element.checked);
    if (type === "file") return "";
    return element.value === undefined ? "" : String(element.value);
  }

  function onChange(event) {
    const element = eventElement(event);
    if (!event.isTrusted || !element || !["INPUT", "SELECT", "TEXTAREA"].includes(element.tagName)) return;
    sendStep(stepLib.changeStep(describeElement(element), valueOf(element), stepContext()));
  }

  function onKeyDown(event) {
    const element = eventElement(event);
    if (!event.isTrusted || !element || !stepLib.isRelevantKey(event.key) || element.tagName === "TEXTAREA") return;
    sendStep(stepLib.keyStep(describeElement(element), event.key, stepContext()));
    if (event.key === "Enter") scheduleAssertions();
  }

  function onSubmit(event) {
    const form = eventElement(event);
    if (!form || !stepLib.shouldRecordSubmit(state.lastActionMs, Date.now())) return;
    sendStep(stepLib.submitStep(form.getAttribute("name") || form.id, stepContext()));
  }

  function listen(type, handler) {
    document.addEventListener(type, handler, true);
    cleanups.push(() => document.removeEventListener(type, handler, true));
  }

  // ------------------------------------------------------------------ assertions from the popup
  function pickElement() {
    const finish = (event) => {
      event.preventDefault();
      event.stopPropagation();
      document.removeEventListener("click", finish, true);
      document.documentElement.style.cursor = "";
      const element = eventElement(event);
      if (!element || isOwnUi(element)) return;
      const ranked = selectorLib.rankSelectors(describeElement(element), { isUnique: stepContext().isUnique });
      const assertion = stepLib.userAssertion("element_visible", true, ranked.primary);
      if (assertion) toWorker({ type: "assertion", assertion, tsMs: Date.now() });
    };
    document.documentElement.style.cursor = "crosshair";
    document.addEventListener("click", finish, true);
  }

  function selectionAssertion() {
    const assertion = stepLib.userAssertion("text", String(window.getSelection() || ""));
    if (assertion) toWorker({ type: "assertion", assertion, tsMs: Date.now() });
    return Boolean(assertion);
  }

  // ------------------------------------------------------------------ indicator and lifecycle
  function showIndicator() {
    if (!isTop || document.querySelector(BANNER_TAG)) return;
    const host = document.createElement(BANNER_TAG);
    const shadow = host.attachShadow({ mode: "closed" });
    const pill = document.createElement("div");
    pill.textContent = "● " + chrome.i18n.getMessage("recordingIndicator");
    pill.style.cssText = "position:fixed;top:8px;right:8px;z-index:2147483647;padding:3px 10px;border-radius:12px;" +
      "background:#c62828;color:#fff;font:600 12px system-ui,sans-serif;opacity:.85;pointer-events:none;";
    shadow.append(pill);
    host.style.cssText = "all:initial;position:fixed;top:0;right:0;pointer-events:none;z-index:2147483647;";
    document.documentElement.append(host);
    cleanups.push(() => host.remove());
  }

  function shutdown() {
    if (state.stopped) return;
    state.stopped = true;
    flush();
    if (state.port) state.port.postMessage({ type: "stop" });
    cleanups.splice(0).forEach((undo) => undo());
    delete globalThis[MARKER];
  }

  function onWorkerMessage(message, _sender, sendResponse) {
    if (message.type === "stop") shutdown();
    else if (message.type === "pick-element" && isTop) pickElement();
    else if (message.type === "assert-selection" && isTop) sendResponse({ ok: selectionAssertion() });
    return false;
  }

  async function start() {
    connectMainWorld();
    const answer = await chrome.runtime.sendMessage({ type: "hello", top: isTop }).catch(() => null);
    const allowed = answer && answer.record && allowlistLib.matchesAllowlist(location.href, answer.allowlist);
    if (!allowed) {
      configureMainWorld({ type: "config", record: false });
      globalThis[MARKER] = false;
      return;
    }
    state.options = answer.options || {};
    configureMainWorld({ type: "config", record: true, options: { captureBodies: Boolean(state.options.captureBodies) } });
    listen("click", (e) => onClick(e, false));
    listen("dblclick", (e) => onClick(e, true));
    listen("change", onChange);
    listen("keydown", onKeyDown);
    listen("submit", onSubmit);
    chrome.runtime.onMessage.addListener(onWorkerMessage);
    cleanups.push(() => chrome.runtime.onMessage.removeListener(onWorkerMessage));
    showIndicator();
    if (isTop) toWorker({ type: "page-load", url: location.href });
  }

  start().catch(() => shutdown());
})();
