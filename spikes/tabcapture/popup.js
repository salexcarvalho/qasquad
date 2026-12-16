// SPIKE ONLY. Starts and stops the recording and shows the state kept in chrome.storage.session.

const STATE_KEY = "spikeState";
const statusEl = document.getElementById("status");

function render(state) {
  statusEl.textContent = state ? JSON.stringify(state, null, 2) : "idle";
}

async function activeTabId() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab.id;
}

document.getElementById("start").addEventListener("click", async () => {
  const tabId = await activeTabId();
  await chrome.runtime.sendMessage({ target: "background", type: "popup-start", tabId });
});

document.getElementById("stop").addEventListener("click", () => {
  chrome.runtime.sendMessage({ target: "background", type: "popup-stop" });
});

chrome.storage.session.get(STATE_KEY).then((items) => render(items[STATE_KEY]));
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "session" && Object.hasOwn(changes, STATE_KEY)) {
    render(changes[STATE_KEY].newValue);
  }
});
