// Isolated world: the only part that can reach x-scout and the debugger (through background.js). content.js runs in the
// page's own world (typing from the isolated world made X's old Draft.js editor duplicate text, 2026-11-18) and asks here.
// Only /api/type/ paths and the three input actions pass; background.js allows input only on a tab with a live job.
window.addEventListener("message", (e) => {
  const m = e.data;
  if (e.source !== window || !m) return;
  let msg = null;
  if (m.xs === "api" && typeof m.path === "string" && m.path.startsWith("/api/type/")) msg = { path: m.path, body: m.body };
  else if (m.xs === "input" && ["click", "text", "hold", "close"].includes(m.action)) msg = { input: m.action, x: m.x, y: m.y, text: m.text };
  if (!msg) return;
  chrome.runtime.sendMessage(msg, (r) => {
    window.postMessage({ xs: "api-res", req: m.req, res: r || { ok: false } }, location.origin);
  });
});
