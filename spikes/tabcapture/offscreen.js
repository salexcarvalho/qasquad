// SPIKE ONLY. Records the captured tab stream with MediaRecorder and reports simple statistics
// (chunk count, bytes, longest gap between chunks) so a 5-minute run can be judged for data loss.

const TIMESLICE_MS = 1000;
const MIME_TYPE = "video/webm;codecs=vp8";

let recorder = null;
let stream = null;
let chunks = [];
let chunkTimes = [];
let startedAt = 0;

function report(message) {
  return chrome.runtime.sendMessage({ target: "background", ...message });
}

function longestGapMs(times) {
  let longest = 0;
  for (let i = 1; i < times.length; i += 1) {
    longest = Math.max(longest, times[i] - times[i - 1]);
  }
  return longest;
}

function buildStats(blob) {
  return {
    chunks: chunks.length,
    bytes: blob.size,
    durationMs: Date.now() - startedAt,
    longestChunkGapMs: longestGapMs(chunkTimes),
  };
}

function onChunk(event) {
  if (event.data.size > 0) {
    chunks.push(event.data);
    chunkTimes.push(Date.now());
  }
}

function onStop() {
  const blob = new Blob(chunks, { type: "video/webm" });
  const stats = buildStats(blob);
  stream.getTracks().forEach((track) => track.stop());
  report({ type: "recording-finished", blobUrl: URL.createObjectURL(blob), stats });
}

async function start(streamId) {
  stream = await navigator.mediaDevices.getUserMedia({
    audio: false,
    video: { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: streamId } },
  });
  chunks = [];
  chunkTimes = [];
  startedAt = Date.now();
  recorder = new MediaRecorder(stream, { mimeType: MIME_TYPE });
  recorder.ondataavailable = onChunk;
  recorder.onstop = onStop;
  recorder.start(TIMESLICE_MS);
}

chrome.runtime.onMessage.addListener((message) => {
  if (message.target !== "offscreen") {
    return false;
  }
  if (message.type === "start") {
    start(message.streamId).catch((error) =>
      report({ type: "recording-failed", error: String(error && error.message ? error.message : error) })
    );
  } else if (message.type === "stop" && recorder && recorder.state !== "inactive") {
    recorder.stop();
  }
  return false;
});
