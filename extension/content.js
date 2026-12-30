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
    if (r.data.job) return ownJob(r.data);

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
      // one debugger session for the whole reply: attaching per letter and per click moves the page (debugging bar) under the click
      let k = await input("hold");
      if (!k.ok) return finish("error", { error: `no debugger session: ${k.error}` });
      await sleep(800);
      await press(box, "reply box");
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
      const under = () => { const r = btn.getBoundingClientRect(), e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return e ? `${e.tagName}${btn.contains(e) || e.contains(btn) ? " (the button)" : ""} "${norm(e.innerText).slice(0, 30)}"` : "nothing"; };
      const before = under(), clicked = Date.now();
      let again = false;
      await press(btn, "Reply"); // waits until it stands still and checks that nothing covers it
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
        // the whole text is still in the box, X says nothing and Reply is still active = the click missed: one more, never a third.
        // An empty box is never clicked again (X took the reply), a disabled button means it is being sent.
        if (!again && Date.now() - clicked > 4000 && b && norm(val(b)) === norm(draft) && !norm(alerts)) {
          const now = sendButton(b);
          if (now && !off(now)) { again = true; await press(now, "Reply, second click"); }
        }
      }
      // why: text still in the box = the click missed; box empty = X took the reply and did not show it
      const said = [...document.querySelectorAll('[data-testid="toast"], [role="alert"], [role="status"], [role="dialog"]')].map((a) => norm(a.innerText)).filter(Boolean).join(" / ").slice(0, 200);
      return finish("error", { error: `reply not visible 15 s after the click${again ? " (clicked twice)" : ""} | box: ${norm(val(document.querySelector(BOX))) ? "text still there" : "empty"} | under the click before: ${before}, now: ${under()} | X says: ${said || "nothing"} | page ${document.visibilityState}, ${innerWidth}x${innerHeight}`, typed });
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

  // ---- own posts (content.py): X's own scheduler, article drafts. Every step is checked; a mismatch stops before the final click.
  const btns = (root) => [...(root || document).querySelectorAll('button, [role="button"]')];
  const byText = (re, root) => btns(root).filter((b) => re.test(norm(b.innerText)) && b.getClientRects().length);
  const off = (b) => !b || b.disabled || b.getAttribute("aria-disabled") === "true";
  async function until(fn, ms = 15000, step = 300) {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      const v = fn();
      if (v) return v;
      await sleep(step);
    }
    return null;
  }
  async function press(el, what) {
    if (!el) throw new Error(`${what} not found`);
    // measure only when it stands still: lists scroll smoothly, dialogs re-center
    let p = center(el), was = null;
    for (let i = 0; i < 20; i++) {
      const r = el.getBoundingClientRect(), now = `${Math.round(r.left)}:${Math.round(r.top)}`;
      if (now === was) break;
      was = now;
      await sleep(250);
    }
    const r = el.getBoundingClientRect();
    p = { x: Math.round(r.left + r.width * rand(0.35, 0.65)), y: Math.round(r.top + r.height * rand(0.35, 0.65)) };
    const at = document.elementFromPoint(p.x, p.y);
    if (!at || !(el.contains(at) || at.contains(el))) throw new Error(`${what} is covered by something else`);
    const k = await input("click", p);
    if (!k.ok) throw new Error(`click on ${what} failed: ${k.error}`);
    await sleep(rand(400, 900));
  }
  const toFile = (m) => {
    const raw = atob(m.b64), a = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) a[i] = raw.charCodeAt(i);
    return new File([a], m.name, { type: /\.jpe?g$/i.test(m.name) ? "image/jpeg" : "image/png" });
  };
  const filesOf = (list) => { const dt = new DataTransfer(); list.forEach((m) => dt.items.add(toFile(m))); return dt; };
  const alertText = () => [...document.querySelectorAll('[data-testid="toast"], [role="alert"], [role="status"]')].map((a) => norm(a.innerText)).join(" ");
  const dialog = () => [...document.querySelectorAll('[role="dialog"]')].find((d) => d.querySelector("textarea"));

  async function ownJob(job) {
    const me = (job.own_handle || "").toLowerCase();
    const mine = await until(() => [...document.querySelectorAll("a[href]")].some((a) => a.getAttribute("href").toLowerCase() === `/${me}`), 20000);
    if (!me || !mine) return finish("error", { error: `this Chrome is not logged in as @${me}` });
    const h = await input("hold");
    if (!h.ok) return finish("error", { error: `no debugger session: ${h.error}` });
    await sleep(800);
    if (job.job === "schedule") return schedulePost(job);
    if (job.job === "list") return listScheduled();
    if (job.job === "article") return articleDraft(job);
  }

  async function schedulePost(job) {
    const { day, time, chip } = job.when; // "Thursday, December 24, 2026", "12:00 AM", "Thu, Dec 24, 2026 at 12:00 AM"
    const dayBtn = () => btns().find((b) => (b.getAttribute("aria-label") || "") === day && !off(b));
    await until(() => document.querySelector('button[aria-label="Next month"]'), 20000);
    if (!(await until(dayBtn, 2000))) await press(document.querySelector('button[aria-label="Next month"]'), "next month");
    await press(await until(dayBtn, 4000), `day ${day}`);
    await press([...document.querySelectorAll('[role="option"]')].find((o) => norm(o.innerText) === time), `time ${time}`);
    await press(byText(/^Schedule$/)[0], "Schedule in the calendar");
    const chipOk = () => btns(dialog()).some((b) => norm(b.innerText) === `Will send on ${chip}`);
    if (!(await until(chipOk, 6000))) return finish("error", { error: `X does not show the slot ${chip}, it shows: ${(norm(dialog()?.innerText).match(/Will send on[^M]*M/) || ["nothing"])[0]}` });

    const box = dialog().querySelector("textarea");
    await press(box, "text box");
    for (const ch of job.draft) {
      const k = await input("text", { text: ch });
      if (!k.ok) return finish("error", { error: `typing failed: ${k.error}` });
      await sleep(rand(12, 40));
    }
    const same = () => (dialog()?.querySelector("textarea")?.value || "").trim() === job.draft.trim();
    if (!(await until(same, 4000))) return finish("error", { error: "typed text differs from the approved text" });

    if (job.media?.length) {
      const inp = dialog().querySelector('input[type="file"]');
      if (!inp) return finish("error", { error: "media input not found" });
      const before = dialog().querySelectorAll("img").length;
      inp.files = filesOf(job.media).files;
      inp.dispatchEvent(new Event("change", { bubbles: true }));
      if (!(await until(() => dialog().querySelectorAll("img").length > before, 20000))) return finish("error", { error: "the picture did not attach" });
      await sleep(5000); // upload
    }
    const send = () => byText(/^Schedule$/, dialog()).find((b) => !off(b));
    const btn = await until(send, 20000);
    if (!btn) return finish("error", { error: "Schedule button stays disabled" });
    if (!same() || !chipOk()) return finish("error", { error: "text or slot changed before the last click" });
    await press(btn, "Schedule");
    const done = await until(() => !dialog() || !same(), 20000);
    const said = alertText();
    if (!done) return finish("error", { error: `not scheduled: ${said || "the window stayed open"}`, alarm: /automated|restricted|suspended|limit/i.test(said) });
    await sleep(1500);
    return finish("sent", { result: said || "window closed" });
  }

  async function listScheduled() {
    await press(await until(() => byText(/^View Scheduled Posts$/i)[0], 20000), "View Scheduled Posts");
    const dlg = await until(() => [...document.querySelectorAll('[role="dialog"]')].find((d) => /Scheduled posts/i.test(d.innerText) && !/View Scheduled/i.test(d.innerText)), 8000);
    if (!dlg) return finish("error", { error: "the list of scheduled posts did not open" });
    await until(() => /Will send on|Hold that thought/i.test(dlg.innerText), 10000);
    await sleep(1000);
    return finish("sent", { result: dlg.innerText });
  }

  async function articleDraft(job) {
    const title = () => document.querySelector('textarea[aria-label="Article Title"]');
    const body = () => document.querySelector('[aria-label="Article body"]');
    await press(await until(() => byText(/^Write$/)[0], 20000), "Write");
    if (!(await until(() => title() && body(), 20000))) return finish("error", { error: "the article editor did not open" });
    if (norm(title().value) || norm(body().innerText)) return finish("error", { error: "the editor is not empty, nothing touched" });
    await press(title(), "title");
    await input("text", { text: job.title });
    if (!(await until(() => title().value === job.title, 4000))) return finish("error", { error: "title differs" });
    await press(body(), "body");
    const paste = (dt) => body().dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
    const dt = new DataTransfer();
    dt.setData("text/html", job.html);
    dt.setData("text/plain", " ");
    paste(dt);
    if (!(await until(() => norm(body().innerText).length > 200, 6000))) return finish("error", { error: "the text did not paste" });
    const pics = job.media || [];
    for (let i = 0; i < pics.length; i++) {
      const p = [...body().querySelectorAll("p")].find((x) => norm(x.innerText) === `[[IMG${i + 1}]]`);
      if (!p) return finish("error", { error: `no place for picture ${i + 1}`, result: location.href });
      p.scrollIntoView({ block: "center" });
      const sel = getSelection(), rg = document.createRange();
      rg.selectNodeContents(p);
      sel.removeAllRanges();
      sel.addRange(rg);
      await sleep(500);
      const n = body().querySelectorAll("img").length;
      paste(filesOf([pics[i]]));
      if (!(await until(() => body().querySelectorAll("img").length > n, 20000))) return finish("error", { error: `picture ${i + 1} did not paste`, result: location.href });
      await sleep(2500);
    }
    if (job.cover) {
      const inp = document.querySelector('main input[type="file"]'); // the first one is the cover
      inp.files = filesOf([job.cover]).files;
      inp.dispatchEvent(new Event("change", { bubbles: true }));
      await sleep(5000);
    }
    const left = /\[\[IMG\d\]\]/.test(body().innerText);
    const saved = await until(() => /Draft .*Saved/.test(norm(document.querySelector("main").innerText)), 20000, 700);
    if (left || !saved) return finish("error", { error: left ? "a picture marker is still in the text" : "X did not say Saved", result: location.href });
    const draftUrl = location.href, nPics = body().querySelectorAll("img").length;
    if (!job.publish) return finish("sent", { result: `${draftUrl} | ${nPics} pictures` });
    if (job.cover && !(await until(() => document.querySelector('img[alt="Article cover image"], [aria-label="Article cover image"]'), 20000)))
      return finish("error", { error: "the cover did not attach, not published", result: draftUrl });
    // the header button; X may ask once more in a dialog. The draft stays saved whatever happens below.
    const head = () => btns(document.querySelector("main")).find((b) => norm(b.innerText) === "Publish" && !b.closest('[role="dialog"]') && !off(b));
    await press(await until(head, 10000), "Publish");
    const confirm = () => { const d = [...document.querySelectorAll('[role="dialog"]')].find((x) => /publish/i.test(x.innerText)); return d && byText(/^Publish$/, d).find((b) => !off(b)); };
    // X keeps the editor's URL; the header turns into "Published · Saved" with a View link to the post (checked 2026-12-25)
    const view = () => [...document.querySelectorAll('main a[href*="/status/"]')].find((a) => norm(a.innerText) === "View");
    const gone = () => view() || !location.href.includes("/compose/articles/edit") || /published|Your Article was posted/i.test(alertText());
    const next = await until(() => (gone() ? true : confirm()), 10000);
    if (next && next !== true) await press(next, "Publish in the dialog");
    if (!(await until(gone, 30000))) {
      const said = alertText();
      return finish("error", { error: `not published: ${said || "still in the editor"}`, result: draftUrl, alarm: /automated|restricted|suspended|limit/i.test(said) });
    }
    await sleep(2000);
    const link = view()?.href || [...document.querySelectorAll('a[href*="/status/"], a[href*="/article/"]')].map((a) => a.href).find((h) => h.includes(`/${(job.own_handle || "").toLowerCase()}/`) || h.includes("/article/"));
    return finish("sent", { result: `${link || location.href} | published | ${nPics} pictures | draft ${draftUrl}` });
  }

  let autoJob = false;
  async function finish(status, extra = {}) {
    await report(status, extra);
    if (autoJob) await input("close"); // auto runs leave no tabs behind; the reason is in x-scout
  }

  run().catch((e) => finish("error", { error: String(e) }));
})();
