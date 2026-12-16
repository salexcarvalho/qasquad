// SPIKE ONLY. Not part of the product, not shipped in the npm package.
// Coordinates the popup and the offscreen document. All state lives in chrome.storage.session
// because this worker can be stopped by Chrome after about 30 seconds of inactivity.

const OFFSCREEN_PATH = "offscreen.html";
const STATE_KEY = "spikeState";

async function setState(state) {
  await chrome.storage.session.set({ [STATE_KEY]: state });
}

async function hasOffscreenDocument() {
  const contexts = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] });
  return contexts.length > 0;
}

async function ensureOffscreenDocument() {
  if (await hasOffscreenDocument()) {
    return;
  }
  await chrome.offscreen.createDocument({
    url: OFFSCREEN_PATH,
    reasons: ["USER_MEDIA"],
    justification: "Record the active tab to a WebM file with MediaRecorder",
  });
}

async function startRecording(tabId) {
  const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
  await ensureOffscreenDocument();
  await setState({ status: "recording", startedAt: Date.now() });
  await chrome.runtime.sendMessage({ target: "offscreen", type: "start", streamId });
}

async function stopRecording() {
  await chrome.runtime.sendMessage({ target: "offscreen", type: "stop" });
}

async function finishRecording(message) {
  await chrome.downloads.download({
    url: message.blobUrl,
    filename: `qa-squad-tabcapture-spike-${Date.now()}.webm`,
  });
  await setState({ status: "idle", stats: message.stats });
  // The offscreen document stays open on purpose: closing it right away could revoke the blob URL
  // before the download has read it. The next start reuses the same document.
}

async function failRecording(message) {
  await setState({ status: "error", error: message.error });
  if (await hasOffscreenDocument()) {
    await chrome.offscreen.closeDocument();
  }
}

const HANDLERS = {
  "popup-start": (message) => startRecording(message.tabId),
  "popup-stop": () => stopRecording(),
  "recording-finished": finishRecording,
  "recording-failed": failRecording,
};

chrome.runtime.onMessage.addListener((message) => {
  if (message.target !== "background" || !Object.hasOwn(HANDLERS, message.type)) {
    return false;
  }
  HANDLERS[message.type](message).catch((error) =>
    setState({ status: "error", error: String(error && error.message ? error.message : error) })
  );
  return false;
});
