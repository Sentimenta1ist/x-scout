// x-scout typer, page world (see bridge.js). Runs only on a tab x-scout opened (#xscout in the URL): takes the queued draft
// for this post and types it into the reply box. A manual draft (type button) waits for you to press Reply. An auto draft
// (auto reply run) is typed with trusted input, checked against the approved text, sent with a trusted click on Reply,
// and the tab closes. Never element.click() on Reply: X flagged that as probable spam (2026-11-20).
(() => {
  // #xscout on a post page = reply to it; #xscout=<id> on /compose/post = an own post
  let id, own = false;
  if (location.hash === "#xscout") {
    const m = location.pathname.match(/\/status\/(\d+)/);
    if (!m) return;
    id = m[1];
  } else if (location.hash.startsWith("#xscout=")) {
    id = decodeURIComponent(location.hash.slice(8));
    own = true;
  } else return;
  history.replaceState(null, "", location.pathname + location.search); // a reload must not type again

  // X's 2026-12 redesign: the reply box is a plain textarea, the button has no test id. Old selectors kept as fallback.
  const BOX = 'textarea[aria-label="Post your reply"], textarea[aria-label="Post text"], [data-testid="tweetTextarea_0"]';
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const rand = (a, b) => a + Math.random() * (b - a);
  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();
  const val = (el) => (el ? (el.value !== undefined ? el.value : el.innerText) : "");
  let reqN = 0;
  const call = (msg) => new Promise((res) => {
    const req = `${id}:${++reqN}`;
    const on = (e) => {
      if (e.source !== window || !e.data || e.data.xs !== "api-res" || e.data.req !== req) return;
      window.removeEventListener("message", on);
      res(e.data.res);
    };
    window.addEventListener("message", on);
    window.postMessage({ ...msg, req }, location.origin);
  });
  const api = (path, body) => call({ xs: "api", path, body });
  const input = (action, extra = {}) => call({ xs: "input", action, ...extra });
  const report = (status, extra = {}) => api("/api/type/status", { id, status, ...extra });

  function delay(ch) {
    let d = rand(25, 70);
    if (ch === " ") d += rand(20, 60);
    else if (".,!?:;\n".includes(ch)) d += rand(60, 160);
    if (Math.random() < 0.02) d += rand(250, 700);
    return d;
  }

  async function waitFor(sel, ms = 20000) {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      const el = document.querySelector(sel);
      if (el) return el;
      await sleep(300);
    }
    return null;
  }

  // the inline Reply / Post button of the composer that holds the box
  function sendButton(box) {
    let scope = box;
    for (let i = 0; i < 12 && scope; i++, scope = scope.parentElement) {
      const b = [...scope.querySelectorAll('button, [role="button"]')].find((x) => /^(reply|post)$/i.test(norm(x.innerText)));
      if (b) return b;
    }
    return document.querySelector('[data-testid="tweetButtonInline"], [data-testid="tweetButton"]');
  }
  const center = (el) => {
    el.scrollIntoView({ block: "center" });
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left + r.width * rand(0.35, 0.65)), y: Math.round(r.top + r.height * rand(0.35, 0.65)) };
  };

  async function run() {
    const r = await api(`/api/type/next/${id}`);
    if (!r.ok) return; // nothing queued for this post: a normal visit
    const { draft, own_handle, auto } = r.data;
    autoJob = !!auto;
    report("typing");

    const box = await waitFor(BOX);
    if (!box) return finish("error", { error: "reply box not found" });

    const refuse = [...document.querySelectorAll('[role="button"], button')].find((b) => /refuse non-essential/i.test(b.textContent));
    if (refuse) refuse.click(); // cookie banner only, not a post action

    await sleep(rand(1500, 3500)); // read the post and let the thread load (for the already-replied check)
    const me = (own_handle || "").toLowerCase();
    if (!own && me && [...document.querySelectorAll('article a[href*="/status/"]')].some((a) => a.getAttribute("href").toLowerCase().startsWith(`/${me}/status/`))) {
      return finish("already");
    }

    if (auto) {
      // trusted click into the box, then trusted text, a character at a time
      let p = center(box);
      let k = await input("click", p);
      if (!k.ok) return finish("error", { error: `click into the box failed: ${k.error}` });
      await sleep(rand(300, 700));
      for (const ch of draft) {
        k = await input("text", { text: ch });
        if (!k.ok) return finish("error", { error: `typing failed: ${k.error}` });
        await sleep(delay(ch));
      }
      await sleep(300);
      const typed = norm(val(box));
      if (typed !== norm(draft)) return finish("error", { error: "typed text differs from the approved text", typed: typed.slice(0, 120) });
      report("waiting", { typed });
      await sleep(rand(1200, 3000));
      const btn = sendButton(box);
      if (!btn || btn.disabled || btn.getAttribute("aria-disabled") === "true") return finish("error", { error: "reply button not found or disabled", typed });
      k = await input("click", center(btn));
      if (!k.ok) return finish("error", { error: `reply click failed: ${k.error}`, typed });
      // sent = the box empties and our reply shows up in the thread
      const end = Date.now() + 15000;
      while (Date.now() < end) {
        await sleep(500);
        const b = document.querySelector(BOX);
        const shown = [...document.querySelectorAll("article")].some((a) => norm(a.innerText).includes(norm(draft)));
        if ((!b || !norm(val(b))) && shown) {
          await api("/api/type/sent", { id, text: draft });
          await sleep(rand(1500, 3000));
          return input("close");
        }
        // only X's own toasts and alerts: the page text also holds "Show probable spam" under every thread and post texts
        const alerts = [...document.querySelectorAll('[data-testid="toast"], [role="alert"]')].map((a) => a.innerText).join(" ");
        if (/automated|try again later|something went wrong|limit|restricted|suspended/i.test(alerts)) {
          return finish("error", { error: "X showed a warning after Reply", alarm: true });
        }
      }
      return finish("error", { error: "reply not visible 15 s after the click", typed });
    }

    // manual draft (type button): type it, you press Reply
    box.click();
    box.focus();
    await sleep(rand(250, 500));
    const clear = () => { document.execCommand("selectAll"); document.execCommand("delete"); };
    clear();
    await sleep(rand(150, 300));
    for (const ch of draft) {
      document.execCommand(ch === "\n" ? "insertLineBreak" : "insertText", false, ch);
      await sleep(delay(ch));
    }
    const typed = norm(val(box));
    if (typed !== norm(draft)) { clear(); return report("error", { error: "typing went wrong, cleared the box", typed: typed.slice(0, 80) }); }
    report("waiting", { typed });
    let done = false;
    const sent = () => {
      if (done) return;
      done = true;
      api("/api/type/sent", { id, text: val(document.querySelector(BOX) || box).trim() || draft });
    };
    const btn = sendButton(box);
    document.addEventListener("click", (e) => { if (btn && btn.contains(e.target)) sent(); }, true);
    document.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && e.target.closest(BOX)) sent(); }, true);
  }

  let autoJob = false;
  async function finish(status, extra = {}) {
    await report(status, extra);
    if (autoJob) await input("close"); // auto runs leave no tabs behind; the reason is in x-scout
  }

  run().catch((e) => finish("error", { error: String(e) }));
})();
