/*
 * MAIN-world entry point (ADR 0001). Runs in the page's own JavaScript context at document_start,
 * before the page scripts, and wraps fetch, XMLHttpRequest, console.*, window errors and history.
 *
 * The wrapper starts buffering at once (so the first requests are not lost) and only reports once
 * the content script of the same frame confirms, over a private MessageChannel port, that this tab
 * is being recorded. If it is not, the wrappers are removed and the buffer is dropped.
 * A hostile page runs in the same context and could still forge events; it can already forge DOM
 * events, so this is an accepted limit (threat model T1): the page cannot read recorder state.
 */
(function () {
  "use strict";

  const MARKER = Symbol.for("qa-squad.main-world");
  const MAX_BUFFER = 1000;
  const HELLO = "qa-squad:hello";
  const PING = "qa-squad:ping";
  const libs = globalThis.__qaSquadLibs;

  if (globalThis[MARKER] || !libs || !libs.wrapper) {
    delete globalThis.__qaSquadLibs;
    return;
  }
  globalThis[MARKER] = true;
  const wrapperLib = libs.wrapper;
  delete globalThis.__qaSquadLibs;

  const buffer = [];
  let port = null;
  let reporting = false;
  let connected = false;

  function emit(event) {
    if (reporting && port) {
      port.postMessage(event);
    } else if (buffer.length < MAX_BUFFER) {
      buffer.push(event);
    }
  }

  const wrappers = wrapperLib.installWrappers(window, emit, {});

  function applyConfig(message) {
    if (!message.record) {
      wrappers.uninstall();
      buffer.length = 0;
      reporting = false;
      return;
    }
    wrappers.configure(message.options || {});
    reporting = true;
    buffer.splice(0).forEach((event) => port.postMessage(event));
  }

  function onPortMessage(event) {
    const message = event.data || {};
    if (message.type === "config") {
      applyConfig(message);
    } else if (message.type === "stop") {
      wrappers.uninstall();
      reporting = false;
      port.close();
    } else if (message.type === "ack") {
      connected = true;
    }
  }

  function sendHello() {
    if (connected) return;
    const channel = new MessageChannel();
    port = channel.port1;
    port.onmessage = onPortMessage;
    window.postMessage({ qaSquad: HELLO }, "*", [channel.port2]);
  }

  window.addEventListener("message", (event) => {
    if (event.source === window && event.data && event.data.qaSquad === PING) sendHello();
  });
  sendHello();
})();
