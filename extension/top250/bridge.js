"use strict";
importScripts("detail.js", "selected.js");

// No content script or external website can forward data to the loopback handler.
function permitted(sender, op) {
  return sender.id === chrome.runtime.id && sender.url === chrome.runtime.getURL("panel.html")
    && ["status", "preview", "list", "plan", "batch", "inspect"].includes(op);
}

async function forward(message) {
  const response = await fetch("http://127.0.0.1:8015/s3/top250", {
    method: "POST", cache: "no-store", credentials: "omit", redirect: "error",
    referrerPolicy: "no-referrer", signal: AbortSignal.timeout(25000),
    headers: {"Content-Type": "application/json", "X-PJ2": "top250-v1"},
    body: JSON.stringify(message)
  });
  const data = await response.json();
  if (data?.ok !== response.ok) throw new Error("bad_response");
  return data;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!permitted(sender, message?.op)) {
    sendResponse({ok: false, error: "not_allowed"});
    return false;
  }
  const operation = ["batch", "inspect"].includes(message.op)
    ? collectSelected(message.windowId, message.op === "inspect") : forward(message);
  operation.then(sendResponse, () => sendResponse({ok: false, error: "unavailable"}));
  return true;
});
