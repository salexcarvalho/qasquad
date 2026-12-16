/*
 * Offscreen document: turns the captured tab stream into WebM chunks with MediaRecorder and writes
 * each chunk to IndexedDB as it arrives, so a stopped service worker never loses video.
 * Based on the tabCapture spike (spikes/tabcapture/, docs/specs/001-recorder-roadmap/spike-tabcapture.md).
 * An open port to the service worker keeps that worker alive while a recording runs.
 */
(function () {
  "use strict";

  const store = globalThis.__qaSquadLibs.store;
  const TIMESLICE_MS = 1000;
  const MIME_TYPE = "video/webm;codecs=vp8";
  const KEEPALIVE_PORT = "qa-keepalive";
  const KEEPALIVE_MS = 20000;
  const MAX_WIDTH = 1280;
  const MAX_HEIGHT = 720;
  const MAX_FRAME_RATE = 15;
  const VIDEO_BITS_PER_SECOND = 1500000;

  let recorder = null;
  let stream = null;
  let keepalive = null;
  let keepaliveTimer = null;
  let session = "";
  let seq = 0;
  let bytes = 0;

  function report(message) {
    return chrome.runtime.sendMessage({ target: "background", ...message });
  }

  function onChunk(event) {
    if (!event.data || event.data.size === 0) return;
    seq += 1;
    bytes += event.data.size;
    store.addMany("video", [{ session, seq, blob: event.data }]).catch((error) => report({ type: "video-failed", error: String(error) }));
  }

  function release() {
    if (stream) stream.getTracks().forEach((track) => track.stop());
    if (keepaliveTimer) clearInterval(keepaliveTimer);
    if (keepalive) keepalive.disconnect();
    stream = null;
    keepalive = null;
    keepaliveTimer = null;
  }

  function onStop() {
    release();
    report({ type: "video-finished", chunks: seq, bytes });
  }

  async function start(streamId, sessionId) {
    session = sessionId;
    seq = 0;
    bytes = 0;
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        mandatory: {
          chromeMediaSource: "tab", chromeMediaSourceId: streamId,
          maxWidth: MAX_WIDTH, maxHeight: MAX_HEIGHT, maxFrameRate: MAX_FRAME_RATE,
        },
      },
    });
    keepalive = chrome.runtime.connect({ name: KEEPALIVE_PORT });
    keepaliveTimer = setInterval(() => keepalive.postMessage({ type: "ping" }), KEEPALIVE_MS);
    recorder = new MediaRecorder(stream, { mimeType: MIME_TYPE, videoBitsPerSecond: VIDEO_BITS_PER_SECOND });
    recorder.ondataavailable = onChunk;
    recorder.onstop = onStop;
    recorder.onstart = () => report({ type: "video-started", startedMs: Date.now() });
    recorder.start(TIMESLICE_MS);
  }

  chrome.runtime.onMessage.addListener((message) => {
    if (message.target !== "offscreen") return false;
    if (message.type === "start") {
      start(message.streamId, message.session).catch((error) => {
        release();
        report({ type: "video-failed", error: String(error && error.message ? error.message : error) });
      });
    } else if (message.type === "stop" && recorder && recorder.state !== "inactive") {
      recorder.stop();
    }
    return false;
  });
})();
