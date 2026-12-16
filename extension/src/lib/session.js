/*
 * Session assembly: turns the events stored while recording (steps, assertions, console and
 * network observations) into the files of a `qa-squad/session/1` folder, correlates every
 * console line and request with the step during which it happened, and checks the result for
 * unmasked values before anything can be exported. Pure functions, no chrome.* APIs.
 */
(function (root) {
  "use strict";
  const isNode = typeof module === "object" && module.exports;
  const mask = isNode ? require("./mask.js") : root.__qaSquadLibs.mask;
  const zipLib = isNode ? require("./zip.js") : root.__qaSquadLibs.zip;

  const SCHEMA_ID = "qa-squad/session/1";
  const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const RECORDER_NAME = "qa-squad-recorder";
  const SUMS_FILE = "SHA256SUMS";
  const FIRST_RECORDED_STEP = 1;
  const MASKING_RULES = [
    "input-password", "input-sensitive-field", "header-authorization", "header-cookie",
    "header-set-cookie", "query-token", "body-sensitive-field", "text-secret-shapes",
  ];

  function newSessionId(nowMs, randomHex) {
    const stamp = new Date(nowMs).toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "").replace("T", "-");
    return "rec-" + stamp + "-" + String(randomHex || "0000").slice(0, 8);
  }

  function isValidId(id) {
    return ID_RE.test(String(id || ""));
  }

  /** Index of the last step whose time is <= tsMs; steps are sorted. -1 when none. */
  function lastStepAtOrBefore(stepTimes, tsMs) {
    let found = -1;
    for (let i = FIRST_RECORDED_STEP; i < stepTimes.length; i += 1) {
      if (stepTimes[i] <= tsMs) found = i;
      else break;
    }
    return found;
  }

  function offsetFor(tsMs, video) {
    if (!video || typeof video.startedMs !== "number") return null;
    return Math.max(0, Math.round(tsMs - video.startedMs));
  }

  function orderedSteps(events) {
    return events
      .filter((e) => e.kind === "step")
      .map((e, order) => ({ ...e, order }))
      .sort((a, b) => a.tsMs - b.tsMs || a.order - b.order);
  }

  function viewportStep(input) {
    const vp = input.viewport || { width: 1280, height: 720 };
    return {
      step: {
        type: "setViewport", ts: new Date(input.startedMs).toISOString(), width: vp.width, height: vp.height,
        deviceScaleFactor: 1, isMobile: false, hasTouch: false, isLandscape: vp.width >= vp.height, video_offset_ms: null,
      },
      tsMs: input.startedMs,
    };
  }

  function buildSteps(input, events) {
    const recorded = orderedSteps(events);
    const all = [viewportStep(input), ...recorded];
    const times = all.map((s) => s.tsMs);
    const seqToIndex = new Map();
    const steps = all.map((item, index) => {
      if (item.seq !== undefined) seqToIndex.set(item.seq, index);
      const step = { ...item.step };
      step.video_offset_ms = index === 0 ? null : offsetFor(item.tsMs, input.video);
      return step;
    });
    for (const event of events.filter((e) => e.kind === "assertion")) {
      const at = lastStepAtOrBefore(times, event.tsMs);
      if (at >= FIRST_RECORDED_STEP) steps[at].assertions = [...(steps[at].assertions || []), event.assertion];
    }
    return { steps, times, seqToIndex };
  }

  function buildConsole(events, times) {
    return events
      .filter((e) => e.kind === "console")
      .sort((a, b) => a.tsMs - b.tsMs)
      .map((e) => {
        const at = lastStepAtOrBefore(times, e.tsMs);
        return { ...e.entry, step_ref: at >= FIRST_RECORDED_STEP ? at : null };
      });
  }

  function buildEntries(events, times, video) {
    return events
      .filter((e) => e.kind === "net")
      .sort((a, b) => a.tsMs - b.tsMs)
      .map((e) => {
        const at = lastStepAtOrBefore(times, e.tsMs);
        return { ...e.entry, _qa_step_ref: at >= FIRST_RECORDED_STEP ? at : null, _qa_video_offset_ms: offsetFor(e.tsMs, video) };
      });
  }

  function countRedactions(events, steps) {
    const fromEvents = events.reduce((sum, e) => sum + (e.redactions || 0), 0);
    return fromEvents + steps.filter((s) => s.masked === true).length;
  }

  function buildMeta(input, steps, redactions, hasVideo, hasFrames) {
    const meta = {
      schema: SCHEMA_ID,
      id: input.id,
      title: input.title,
      started_at: new Date(input.startedMs).toISOString(),
      ended_at: new Date(input.endedMs).toISOString(),
      start_url: input.startUrl,
      recorder: { name: RECORDER_NAME, version: String(input.recorderVersion) },
      capture: { network: "wrapper", console: true, video: hasVideo, frames: hasFrames, rrweb: false },
      masking: { applied: true, redactions, rules: MASKING_RULES },
      allowlist: input.allowlist,
    };
    if (input.userAgent) meta.user_agent = input.userAgent;
    if (input.viewport) meta.viewport = { width: input.viewport.width, height: input.viewport.height };
    return meta;
  }

  function frameFiles(input, seqToIndex) {
    const files = {};
    for (const [seq, bytes] of Object.entries(input.frames || {})) {
      const index = seqToIndex.get(Number(seq));
      if (index !== undefined) files["frames/step-" + index + ".jpg"] = bytes;
    }
    return files;
  }

  function stepLeaks(steps) {
    const leaks = [];
    for (const step of steps) {
      if (step.masked === true && step.value !== mask.MASKED) leaks.push({ file: "steps.json", rule: "masked-step-with-value" });
      const exposed = typeof step.value === "string" && step.value !== mask.MASKED && mask.redactText(step.value).count > 0;
      if (exposed) leaks.push({ file: "steps.json", rule: "secret-shape-in-step" });
      if (typeof step.url === "string" && mask.redactUrl(step.url).count > 0) leaks.push({ file: "steps.json", rule: "unredacted-query-parameter" });
    }
    return leaks;
  }

  function harLeaks(har) {
    const leaks = [];
    for (const entry of har.log.entries) {
      const headers = [...entry.request.headers, ...entry.response.headers];
      if (headers.some((h) => mask.isSensitiveHeader(h.name) && h.value !== mask.REDACTED)) leaks.push({ file: "network.har", rule: "unredacted-header" });
      if (mask.redactUrl(entry.request.url).count > 0) leaks.push({ file: "network.har", rule: "unredacted-query-parameter" });
    }
    return leaks;
  }

  function consoleLeaks(text) {
    const exposed = (value) => mask.redactText(value || "").count > 0;
    return text.split("\n").filter(Boolean).map((line) => JSON.parse(line))
      .filter((item) => exposed(item.text) || exposed(item.stack))
      .map(() => ({ file: "console.jsonl", rule: "secret-shape-in-console" }));
  }

  /** Scan the assembled files for values that must have been masked. Returns [{file, rule}]. */
  function findLeaks(files) {
    return [
      ...stepLeaks(JSON.parse(files["steps.json"]).steps),
      ...harLeaks(JSON.parse(files["network.har"])),
      ...consoleLeaks(files["console.jsonl"]),
    ];
  }

  /**
   * input: {id, title, startUrl, startedMs, endedMs, userAgent, viewport, recorderVersion,
   *         allowlist, events, video: {startedMs, bytes} | null, frames: {seq: Uint8Array}}
   * Returns {files: {name: string | Uint8Array}, stats, leaks}. `files` includes SHA256SUMS.
   */
  async function buildSession(input) {
    if (!isValidId(input.id)) throw new Error("invalid session id: " + input.id);
    const events = input.events || [];
    const { steps, times, seqToIndex } = buildSteps(input, events);
    const consoleEntries = buildConsole(events, times);
    const entries = buildEntries(events, times, input.video);
    const frames = frameFiles(input, seqToIndex);
    const hasVideo = Boolean(input.video && input.video.bytes && input.video.bytes.length);
    const redactions = countRedactions(events, steps);
    const meta = buildMeta(input, steps, redactions, hasVideo, Object.keys(frames).length > 0);
    const files = {
      "meta.json": JSON.stringify(meta, null, 2) + "\n",
      "steps.json": JSON.stringify({ schema: SCHEMA_ID, title: input.title, steps }, null, 2) + "\n",
      "network.har": JSON.stringify({
        log: { version: "1.2", creator: { name: RECORDER_NAME, version: String(input.recorderVersion) }, pages: [], entries },
      }, null, 2) + "\n",
      "console.jsonl": consoleEntries.map((c) => JSON.stringify(c)).join("\n") + (consoleEntries.length ? "\n" : ""),
      ...frames,
    };
    if (hasVideo) files["video.webm"] = input.video.bytes;
    const leaks = findLeaks(files);
    const sums = [];
    for (const name of Object.keys(files).sort()) {
      sums.push((await zipLib.sha256Hex(files[name])) + "  " + name);
    }
    files[SUMS_FILE] = sums.join("\n") + "\n";
    return { files, leaks, stats: { steps: steps.length, console: consoleEntries.length, requests: entries.length, redactions } };
  }

  /** ZIP entries for the export: everything under a top-level `<id>/` folder. */
  function zipEntries(id, files) {
    return Object.keys(files).sort().map((name) => ({ name: id + "/" + name, data: files[name] }));
  }

  const api = { SCHEMA_ID, newSessionId, isValidId, buildSession, findLeaks, zipEntries };
  if (isNode) {
    module.exports = api;
  } else {
    (root.__qaSquadLibs = root.__qaSquadLibs || {}).session = api;
  }
})(globalThis);
