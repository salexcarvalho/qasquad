/*
 * Options page: pair the extension with the local daemon and choose what happens to a finished
 * recording. The pairing code is exchanged once for the daemon token, which is kept in
 * chrome.storage.local (never in a page-readable place).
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
    $("state").textContent = settings.token ? t("statePaired") : t("stateNotPaired");
  }

  async function onPair() {
    say("");
    const port = readPort();
    if (port === null) {
      say("errPort");
      return;
    }
    try {
      const token = await bridge.createClient({ port }).pair($("code").value);
      await bridge.saveSettings(chrome.storage.local, { port, token, mode: "daemon" });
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
    const up = await bridge.createClient({ port }).health();
    if (up) say("msgDaemonUp", [], "ok");
    else say("msgDaemonDown");
  }

  async function onForget() {
    const settings = await bridge.loadSettings(chrome.storage.local);
    await bridge.saveSettings(chrome.storage.local, { ...settings, token: "", mode: "zip" });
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
