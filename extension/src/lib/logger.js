/*
 * Leveled logger for the extension. It writes through console.debug/info/warn/error only and is
 * silent below the configured level, so production builds stay quiet by default.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;

  const LEVELS = { debug: 10, info: 20, warn: 30, error: 40, silent: 99 };

  function createLogger(scope, level, sink) {
    const threshold = Object.hasOwn(LEVELS, level) ? LEVELS[level] : LEVELS.warn;
    const out = sink || globalThis.console;
    const emit = (name) => (...args) => {
      if (LEVELS[name] >= threshold) out[name]("[qa-squad:" + scope + "]", ...args);
    };
    return { debug: emit("debug"), info: emit("info"), warn: emit("warn"), error: emit("error") };
  }

  const api = { LEVELS, createLogger };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).logger = api;
  }
})(globalThis);
