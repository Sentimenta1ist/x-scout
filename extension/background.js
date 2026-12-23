// Talks to the local x-scout server for the content script (a page on x.com can't call localhost itself), and for auto
// drafts gives trusted input through the debugger protocol: a click and inserted text are real input events (isTrusted),
// unlike element.click(), which X flagged as "probable spam" (2026-11-20). The real mouse is never moved.
const API = "http://localhost:8765";
const armed = new Map(); // tab id → time a draft was handed to it; input is allowed only there, for 5 minutes

// Own-post jobs keep one debugger session for the whole job ("hold"): attaching shows Chrome's debugging bar, the page gets
// ~50 px shorter, and X's centered dialogs move away from the point measured a moment before (2026-12-23).
const held = new Set();
chrome.debugger.onDetach.addListener((src) => held.delete(src.tabId));

async function cdp(tabId, fn) {
  const target = { tabId };
  if (held.has(tabId)) return fn((method, params) => chrome.debugger.sendCommand(target, method, params));
  await chrome.debugger.attach(target, "1.3");
  try {
    return await fn((method, params) => chrome.debugger.sendCommand(target, method, params));
  } finally {
    await chrome.debugger.detach(target).catch(() => {});
  }
}

async function input(msg, tabId) {
  const t = armed.get(tabId);
  if (!t || Date.now() - t > 5 * 60 * 1000) throw new Error("no live x-scout job on this tab");
  if (msg.input === "close") {
    armed.delete(tabId);
    await chrome.tabs.remove(tabId);
    return {};
  }
  if (msg.input === "hold") {
    if (!held.has(tabId)) {
      await chrome.debugger.attach({ tabId }, "1.3");
      held.add(tabId);
    }
    return {};
  }
  return cdp(tabId, async (send) => {
    if (msg.input === "click") {
      const p = { x: msg.x, y: msg.y, button: "left", clickCount: 1 };
      await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: msg.x, y: msg.y });
      await send("Input.dispatchMouseEvent", { type: "mousePressed", ...p });
      await new Promise((r) => setTimeout(r, 60 + Math.random() * 80));
      await send("Input.dispatchMouseEvent", { type: "mouseReleased", ...p });
    } else if (msg.input === "text") {
      await send("Input.insertText", { text: String(msg.text || "") });
    }
    return {};
  });
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  const tabId = sender.tab && sender.tab.id;
  if (msg.input) {
    input(msg, tabId).then((d) => reply({ ok: true, data: d })).catch((e) => reply({ ok: false, error: String(e) }));
    return true;
  }
  fetch(API + msg.path, msg.body ? { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(msg.body) } : {})
    .then(async (r) => {
      const data = r.ok ? await r.json() : null;
      if (r.ok && msg.path.startsWith("/api/type/next/") && tabId != null) armed.set(tabId, Date.now());
      reply({ ok: r.ok, data });
    })
    .catch((e) => reply({ ok: false, error: String(e) }));
  return true; // async reply
});

// Self-update: after git pull the manifest on disk has a new version; the server reports it and the extension reloads
// itself (chrome.runtime.reload rereads an unpacked extension from disk). Also tells x-scout which version runs here.
const EXT_NAME = "typer";
async function checkUpdate() {
  try {
    const mine = chrome.runtime.getManifest().version;
    const r = await fetch(`http://localhost:8765/api/ext/${EXT_NAME}?v=${encodeURIComponent(mine)}`);
    const { disk } = await r.json();
    if (disk && disk !== mine) chrome.runtime.reload();
  } catch (e) { /* x-scout off: nothing to do */ }
}
chrome.alarms.create("xscout-update", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "xscout-update") checkUpdate(); });

// Open queue: x-scout can't pick the Chrome profile (`open -a` takes the last active window, 2026-12-19 that was the work
// profile without this extension), so it queues the post and the extension opens it here. The tab must be the active one
// of its window (X doesn't render the reply box in a background tab), but the window is not raised. One post per poll:
// a second active tab would push the first one into the background before it is typed.
async function openQueued() {
  let url;
  try {
    url = (await (await fetch(`${API}/api/type/open`)).json()).url;
  } catch (e) { return; } // x-scout off
  if (!url || !/^https:\/\/x\.com\//.test(url)) return;
  try {
    await chrome.tabs.create({ url, active: true });
  } catch (e) {
    await chrome.windows.create({ url, focused: false }); // no window of this profile open
  }
}
chrome.alarms.create("xscout-open", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "xscout-open") openQueued(); });
openQueued();
chrome.runtime.onStartup.addListener(checkUpdate);
checkUpdate();
