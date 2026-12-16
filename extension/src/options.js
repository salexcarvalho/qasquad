/*
 * Options page: pair the extension with the local daemon and choose what happens to a finished
 * recording. The pairing code is turned once into the signing key (the code itself is never sent),
 * which is kept in chrome.storage.local (never in a page-readable place) and never leaves it.
 */
(function () {
  "use strict";

  const { bridge } = globalThis.__qaSquadLibs;
  const $ = (id) => document.getElementById(id);
  const t = (key, subs) => chrome.i18n.getMessage(key, subs) || key;

  function applyI18n() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
  }

  function say(key, subs, kind) {
    $("message").textContent = key ? t(key, subs) : "";
    $("message").className = kind === "ok" ? "ok" : "";
  }

  function readPort() {
    const port = Number($("port").value);
    return bridge.isValidPort(port) ? port : null;
  }

  async function render() {
    const settings = await bridge.loadSettings(chrome.storage.local);
    $("mode").value = settings.mode;
    $("port").value = String(settings.port);
    $("state").textContent = settings.key ? t("statePaired") : t("stateNotPaired");
  }

  async function onPair() {
    say("");
    const port = readPort();
    if (port === null) {
      say("errPort");
      return;
    }
    try {
      const key = await bridge.createClient({ port }).pair($("code").value);
      await bridge.saveSettings(chrome.storage.local, { port, key, mode: "daemon" });
      $("code").value = "";
      say("msgPaired", [], "ok");
    } catch (error) {
      say("errPair", [String(error && error.message ? error.message : error)]);
    }
    await render();
  }

  async function onTest() {
    say("");
    const port = readPort();
    if (port === null) {
      say("errPort");
      return;
    }
    const settings = await bridge.loadSettings(chrome.storage.local);
    const state = await bridge.createClient({ port, key: settings.key }).check();
    if (state === "verified") say("msgDaemonVerified", [], "ok");
    else if (state === "unverified") say("msgDaemonUp", [], "ok");
    else if (state === "untrusted") say("msgDaemonUntrusted");
    else say("msgDaemonDown");
  }

  async function onForget() {
    const settings = await bridge.loadSettings(chrome.storage.local);
    await bridge.saveSettings(chrome.storage.local, { ...settings, key: "", mode: "zip" });
    say("msgForgotten", [], "ok");
    await render();
  }

  async function onMode() {
    const settings = await bridge.loadSettings(chrome.storage.local);
    await bridge.saveSettings(chrome.storage.local, { ...settings, mode: $("mode").value, port: readPort() || settings.port });
    await render();
  }

  applyI18n();
  $("pair").addEventListener("click", onPair);
  $("test").addEventListener("click", onTest);
  $("forget").addEventListener("click", onForget);
  $("mode").addEventListener("change", onMode);
  render();
})();
