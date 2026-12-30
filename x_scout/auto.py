"""Auto reply run: search a few topics from the scout's X account (headless Chrome, read only), score every post with the
radar model, log all of them for scoring calibration, let agent1 (writer) draft replies and agent2 (editor) judge them.

    uv run python -m x_scout.auto --topics ai,bignews,gamedev,trash --replies 2-3      # dry run: nothing is typed

Typing and sending are not here yet: the dry run ends with the approved replies in data/auto/<run>/run.json and the
auto_replies table. Prompts live in data/prompts/ (private data repo).
"""
import argparse
import asyncio
import json
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import config, db, scoring
from . import parse_v2

SCORING_VERSION = "v3-2026-12-23"
AUTO = config.DATA / "auto"
PROMPTS = config.DATA / "prompts"

# name → (query, product). within_time keeps it fresh; min_faves skips posts the reply checks drop anyway.
TOPICS = {
    "ai": ('(AI OR OpenAI OR Anthropic OR ChatGPT OR Claude OR Gemini OR Grok OR "vibe coding" OR LLM) '
           'lang:en -filter:replies min_faves:100 within_time:3h', "top"),
    "bignews": ("(Apple OR Google OR Microsoft OR Nvidia OR Meta OR Tesla OR SpaceX OR Amazon OR Netflix OR Samsung) "
                "lang:en -filter:replies min_faves:200 within_time:3h", "top"),
    "gamedev": ('(gamedev OR indiedev OR "game dev" OR Steam OR Nintendo OR PlayStation OR Xbox OR GTA OR "video game") '
                "lang:en -filter:replies min_faves:100 within_time:3h", "top"),
    "bigaccounts": ("(from:sama OR from:elonmusk OR from:karpathy OR from:levelsio OR from:paulg OR from:naval OR "
                    "from:AnthropicAI OR from:OpenAI OR from:GoogleDeepMind OR from:theo OR from:ThePrimeagen OR "
                    "from:garrytan OR from:mckaywrigley OR from:amasad) -filter:replies within_time:3h", "live"),
    "trash": ("min_faves:500 lang:en -filter:replies within_time:2h", "top"),
    # no keywords: whatever is big right now
    "viral": ("min_faves:2000 lang:en -filter:replies within_time:2h", "top"),
    "viralmedia": ("min_faves:1000 filter:media lang:en -filter:replies within_time:2h", "top"),
    "viralaccounts": ("(from:elonmusk OR from:MarioNawfal OR from:DiscussingFilm OR from:PopBase OR from:Dexerto OR "
                      "from:IGN OR from:HYPEX OR from:NBA OR from:SportsCenter OR from:FabrizioRomano OR from:pubity OR "
                      "from:culturecrave OR from:kirawontmiss OR from:historyinmemes) -filter:replies within_time:3h", "live"),
    "career": ('(job OR career OR layoffs OR hiring OR salary OR "9-5" OR boss OR founder OR startup) '
               "lang:en -filter:replies min_faves:200 within_time:3h", "top"),
}
SKIP_WORDS = re.compile(r"\b(crypto|bitcoin|btc|eth|solana|memecoin|airdrop|giveaway|trump|biden|election|democrat|"
                        r"republican|onlyfans|nsfw|killed|murder|shooting|stabbed|dies|died|dead|death|funeral|war|missile|hostage)\b|\$[A-Z]{2,6}\b", re.I)
TOP_CANDIDATES = 12
TRENDS_PER_RUN = 2
# v2 (2026-12-14): the v1 crowd gate (< 10 replies per 10k views) dropped the biggest fresh posts (2.6M projected at
# 12/10k). Gate looser, aim higher; reply_value still ranks with the crowd penalty. scoring_log keeps both versions.
# v3 (2026-12-23): 74 sent replies against their views. Under 6 replies per 10k views the median reply got ~1600 views, at 6-12
# it got 254; under posts with 300+ replies ~470. Size of the post did not help. So a quiet thread first, size second;
# LOOSE (close to v2) fills in when a run finds few.
AUTO_FIT = {"fit_max_crowd": 8, "crowd_max_replies": 500, "fit_min_views": 100_000}
LOOSE_FIT = {"fit_max_crowd": 15, "crowd_max_replies": 1000, "fit_min_views": 60_000}
MIN_STRICT = 10
# The owner 2026-12-30: every run sends 5. Two spare drafts for the critics to kill; when few posts pass, LAST_FIT fills the list.
LAST_FIT = {"fit_max_crowd": 40, "crowd_max_replies": 2000, "fit_min_views": 20_000}
SPARE = 2


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------- db ----------

SCHEMA = """
create table if not exists scoring_log (
  run_id text not null, post_id text not null, seen_at text not null, topic text,
  age_min real, views integer, likes integer, replies integer, reposts integer, quotes integer, bookmarks integer,
  followers integer, following integer, verified integer, media text, lang text, author text, text text,
  score integer, label text, parts text, projected integer, reply_value integer, fit_ok integer, fit_why text,
  candidate integer default 0, picked integer default 0, verdict text, scoring_version text,
  views_3h integer, replies_3h integer, views_24h integer, replies_24h integer,
  primary key (run_id, post_id)
);
create table if not exists auto_runs (
  id text primary key, started_at text, finished_at text, status text, mode text, stats text
);
create table if not exists auto_replies (
  run_id text, post_id text, url text, author text, mode text, draft_a text, draft_b text,
  verdict text, reason text, final_text text, status text, sent_at text, sent_id text,
  primary key (run_id, post_id)
);
"""


def init_db():
    db.init()
    with db.conn() as c:
        c.executescript(SCHEMA)


def log_posts(run_id, rows):
    with db.conn() as c:
        c.executemany(
            """insert or replace into scoring_log (run_id, post_id, seen_at, topic, age_min, views, likes, replies, reposts,
               quotes, bookmarks, followers, following, verified, media, lang, author, text, score, label, parts, projected,
               reply_value, fit_ok, fit_why, candidate, scoring_version)
               values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(run_id, p["id"], p["seen_at"], p["topic"], p["age_min"], p["views"], p["likes"], p["replies"], p["reposts"],
              p["quotes"], p["bookmarks"], p["author"]["followers"], p["author"]["following"], int(p["author"]["verified"]),
              ",".join(m["type"] for m in p["media"]), p["lang"], p["author"]["handle"], p["text"],
              p["s"]["score"], p["s"]["label"], json.dumps(p["s"]["parts"]), p["fit"]["projected"], p["rv"]["score"],
              int(p["fit"]["ok"]), ",".join(p["fit"]["why"]), int(p.get("candidate", False)), SCORING_VERSION)
             for p in rows])


def mark(run_id, post_id, **cols):
    with db.conn() as c:
        sets = ", ".join(f"{k}=?" for k in cols)
        c.execute(f"update scoring_log set {sets} where run_id=? and post_id=?", (*cols.values(), run_id, post_id))


def replied_targets():
    with db.conn() as c:
        a = {r[0] for r in c.execute("select target_id from sent")}
        b = {r[0] for r in c.execute("select post_id from auto_replies where status in ('sent', 'approved')")}
    return a | b


# ---------- search (scout account, read only) ----------

class NeedCheck(RuntimeError):
    """X asks the owner to confirm the scout account. Never retried: more requests only make it worse."""


RETRY_WAITS = ((600, 900), (600, 900))  # seconds before the 2nd and the 3rd try


async def search_patient(topics, pause, waits=RETRY_WAITS):
    """search, but a page that did not open (no network, timeout) is tried again. Safe: nothing is sent before search ends."""
    from playwright.async_api import Error as BrowserError
    for w in (*waits, None):
        try:
            return await search(topics, pause=pause)
        except BrowserError as e:  # TimeoutError is one of these
            if w is None:
                raise
            s = random.randint(*w)
            log(f"X did not open ({str(e).splitlines()[0][:150]}), next try in {s // 60} min")
            await asyncio.sleep(s)


def notify(text):
    subprocess.run(["osascript", "-e", "on run a", "-e", 'display notification (item 1 of a) with title "x-scout: реплаи" sound name "Ping"',
                    "-e", "end run", text[:200]], capture_output=True)


async def search(topics, scrolls=(1, 2), pause=(30, 90), queries=None):
    """queries: other name → (query, product) pairs instead of TOPICS (own_stats reads our own replies this way)."""
    known = queries or TOPICS
    from playwright.async_api import async_playwright
    from .browser import _context, _lock, logged_out, needs_check

    found = {}
    async with _lock, async_playwright() as pw:
        ctx = await _context(pw, True)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        xhr, side = [], []

        async def on_resp(r):
            if "exploreSidebarQuery" in r.url:
                try:
                    side.append(await r.json())
                except Exception:
                    pass
            if "SearchByRawQuery" in r.url:
                try:
                    xhr.append(await r.json())
                except Exception:
                    pass
        page.on("response", on_resp)

        async def stop_if_check(resp):
            if needs_check(page.url, resp.status if resp else None):
                await ctx.close()
                raise NeedCheck("X просит подтвердить аккаунт-скаут: открой его и пройди проверку")
        resp = await page.goto("https://x.com/home", wait_until="domcontentloaded")
        await page.wait_for_timeout(random.randint(4000, 8000))
        await stop_if_check(resp)
        if logged_out(page.url):
            await ctx.close()
            raise RuntimeError("scout account is logged out")
        plan = [(n, *known[n]) for n in topics if n in known]
        if "trends" in topics:
            for t in trend_names(side)[:TRENDS_PER_RUN]:
                plan.append((f"trend:{t}", f'"{t}" lang:en -filter:replies min_faves:300 within_time:3h', "top"))
        random.shuffle(plan)
        for i, (name, q, product) in enumerate(plan):
            url = f"https://x.com/search?q={quote(q)}&src=typed_query" + ("&f=live" if product == "live" else "")
            xhr.clear()
            resp = await page.goto(url, wait_until="domcontentloaded")
            await stop_if_check(resp)
            html = await resp.text() if resp else ""
            await page.wait_for_timeout(random.randint(3000, 6000))
            for _ in range(random.randint(*scrolls)):
                await page.mouse.wheel(0, random.randint(1800, 3200))
                await page.wait_for_timeout(random.randint(2500, 5000))
            now = datetime.now(timezone.utc)
            got = [p for pl in parse_v2.ssr_payloads(html) for p in parse_v2.posts(pl, now)]
            got += [p for pl in xhr for p in parse_v2.posts(pl, now)]
            new = 0
            for p in got:
                if p["id"] not in found:
                    p["topic"], p["seen_at"] = name, now.isoformat()
                    found[p["id"]] = p
                    new += 1
            log(f"search {name}: {len(got)} posts, {new} new")
            if i < len(plan) - 1:
                wait = random.randint(*pause)
                log(f"pause {wait}s")
                await asyncio.sleep(wait)
        await ctx.close()
    return list(found.values())


def trend_names(payloads):
    """Trend names from exploreSidebarQuery; politics and hashtags (18+ spam lives there) are skipped."""
    out = []
    for d in payloads:
        for ins in parse_v2._get(d, "data", "explore_sidebar", "timeline", "instructions") or []:
            for e in ins.get("entries") or []:
                for it in parse_v2._get(e, "content", "items") or []:
                    c = parse_v2._get(it, "item", "content") or {}
                    name, ctx = c.get("name") or "", parse_v2._get(c, "trend_metadata", "domain_context") or ""
                    if c.get("__typename") == "TimelineTrend" and name and not name.startswith("#") \
                            and "Politics" not in ctx and not SKIP_WORDS.search(name):
                        out.append(name)
    return list(dict.fromkeys(out))


# ---------- scoring ----------

def score_all(posts):
    for p in posts:
        t = {"views": p["views"], "likes": p["likes"], "replies": p["replies"], "reposts": p["reposts"],
             "bookmarks": p["bookmarks"], "age_min": p["age_min"]}
        p["s"] = scoring.score(t, {"followers": p["author"]["followers"]})
        p["fit"] = scoring.reply_fit(t, AUTO_FIT)
        p["rv"] = scoring.reply_value(t, {"crowd_max_replies": AUTO_FIT["crowd_max_replies"]})
    return posts


def pick_candidates(posts, done, top=TOP_CANDIDATES):
    """Reply checks first; under MIN_STRICT passing posts the looser feed checks fill in. One post per author."""
    ok = lambda p: (p["lang"] == "en" and p["id"] not in done and not SKIP_WORDS.search(p["text"] or ""))
    strict = [p for p in posts if ok(p) and p["fit"]["ok"]]
    pool = strict
    if len({p["author"]["handle"].lower() for p in strict}) < MIN_STRICT:
        loose = [p for p in posts if ok(p) and not p["fit"]["ok"]
                 and scoring.reply_fit(p, LOOSE_FIT)["ok"]]
        for p in loose:
            p["relaxed"] = True
        pool = strict + loose
    if len({p["author"]["handle"].lower() for p in pool}) < MIN_STRICT:
        have = {p["id"] for p in pool}
        last = [p for p in posts if ok(p) and p["id"] not in have and scoring.reply_fit(p, LAST_FIT)["ok"]]
        for p in last:
            p["relaxed"] = p["last"] = True
        pool = pool + last
    pool.sort(key=lambda p: (not p.get("relaxed"), not p.get("last"), p["rv"]["score"], p["s"]["score"]), reverse=True)
    out, authors = [], set()
    for p in pool:
        if p["author"]["handle"].lower() in authors:
            continue
        authors.add(p["author"]["handle"].lower())
        out.append(p)
        if len(out) >= top:
            break
    return out


# ---------- media ----------

def fetch_media(posts, run_dir):
    """Images and the thumb of each video, plus 3 frames of every video, into run_dir/media. → post["files"]."""
    import urllib.request
    mdir = run_dir / "media"
    mdir.mkdir(parents=True, exist_ok=True)
    for n, p in enumerate(posts, 1):
        files = []
        for k, m in enumerate(p["media"][:4]):
            base = f"p{n}_{k}"
            if m.get("thumb"):
                f = mdir / f"{base}.jpg"
                try:
                    url = m["thumb"] + ("?name=small" if "pbs.twimg.com/media" in m["thumb"] else "")
                    # since 2026-12-30 X's image server answers 403 to Python's default User-Agent
                    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "x-scout/1.0"}), timeout=20) as r:
                        f.write_bytes(r.read())
                    files.append(f.name)
                except Exception as e:
                    log(f"media {base}: {e}")
            if m.get("mp4") and m.get("duration_s"):
                for j, frac in enumerate((0.15, 0.5, 0.85)):
                    f = mdir / f"{base}_f{j}.jpg"
                    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{m['duration_s'] * frac:.1f}",
                                        "-i", m["mp4"], "-frames:v", "1", "-vf", "scale=480:-2", str(f)],
                                       capture_output=True, timeout=60)
                    if r.returncode == 0 and f.exists():
                        files.append(f.name)
        p["files"] = files


# ---------- agents ----------

def claude(prompt, system, cwd, model="opus", timeout=900, tools="Read"):
    cmd = [config.claude_bin(), "-p", "--model", model, "--system-prompt", system,
           "--tools", tools, *(["--allowedTools", tools] if tools else []), "--strict-mcp-config", "--setting-sources", "",
           "--no-session-persistence", "--output-format", "json"]
    t0 = time.time()
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"claude -p failed: {(r.stderr or r.stdout)[-600:]}")
    if out.get("is_error"):
        raise RuntimeError(f"claude -p error: {out.get('result')}")
    u = out.get("usage") or {}
    log(f"claude {model}: turns {out.get('num_turns')} · in {u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)}"
        f" out {u.get('output_tokens', 0)} in {time.time() - t0:.0f}s")
    return out.get("result") or ""


def patient(prompt, system, cwd, wait=300, total=3600):
    """claude, but a usage limit or an outage is waited out: 2026-12-29 a limit at the writer cost a whole run."""
    end = time.time() + total
    while True:
        try:
            return claude(prompt, system, cwd)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            if time.time() + wait > end:
                raise
            log(f"claude is not available, next try in {wait // 60} min: {str(e)[:160]}")
            time.sleep(wait)


def fmt_k(n):
    return "?" if n is None else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def post_block(n, p):
    a = p["author"]
    lines = [f"#{n} @{a['handle']} ({fmt_k(a['followers'])} followers{', verified' if a['verified'] else ''}) · "
             f"{p['age_min']:.0f} min old · {fmt_k(p['views'])} views · {p['likes']} likes · {p['replies']} replies"
             f" · topic {p['topic']}",
             "TEXT: " + (p["text"] or "").replace("\n", " ")[:700]]
    if p.get("quoted"):
        lines.append("QUOTES: " + p["quoted"].replace("\n", " ")[:300])
    if p["media"]:
        kinds = ", ".join(f"{m['type']}" + (f" {m['duration_s']}s" if m.get("duration_s") else "") for m in p["media"])
        lines.append(f"MEDIA: {kinds} · files: {', '.join('media/' + f for f in p.get('files', [])) or 'none'}")
    return "\n".join(lines)


def recent_lines(limit=30):
    sent, _ = db.recent_sent(limit)
    with db.conn() as c:
        auto = [r[0] for r in c.execute("select final_text from auto_replies where status='sent' order by sent_at desc limit ?",
                                        (limit,))]
    items = list(dict.fromkeys(auto + sent))[:limit]  # the sent table also holds auto replies
    return "RECENT SENT REPLIES (newest first):\n" + ("\n".join(f"- {t}" for t in items) if items else "- none yet")


def learned_block():
    from .own_stats import learned
    t = learned()
    return f"\n{t}" if t else ""


def agent1(cands, n, run_dir, feedback="", tag=""):
    refs = (PROMPTS / "references.md").read_text()
    body = "\n\n".join(post_block(i, p) for i, p in enumerate(cands, 1))
    prompt = f"N = {n}\n\n{refs}\n{recent_lines()}\n{learned_block()}\nPOSTS:\n\n{body}" + (f"\n\n{feedback}" if feedback else "")
    (run_dir / f"agent1{tag}_prompt.txt").write_text(prompt)
    out = patient(prompt, (PROMPTS / "agent1.md").read_text(), run_dir)
    (run_dir / f"agent1{tag}_out.txt").write_text(out)
    picks = []
    for line in out.splitlines():
        parts = [x.strip() for x in line.split("|")]
        m = re.match(r"#?(\d+)$", parts[0]) if parts else None
        if m and len(parts) >= 5 and 1 <= int(m.group(1)) <= len(cands):
            picks.append({"n": int(m.group(1)), "mode": parts[1].upper(), "attached": parts[2], "a": parts[3], "b": parts[4]})
    return picks


def agent2(cands, picks, run_dir, tag=""):
    refs = (PROMPTS / "references.md").read_text()
    blocks = []
    for k in picks:
        blocks.append(post_block(k["n"], cands[k["n"] - 1]) + f"\nMODE: {k['mode']}\nA: {k['a']}\nB: {k['b']}")
    prompt = f"{refs}\n{recent_lines()}\n\nDRAFTS:\n\n" + "\n\n".join(blocks)
    (run_dir / f"agent2{tag}_prompt.txt").write_text(prompt)
    out = patient(prompt, (PROMPTS / "agent2.md").read_text(), run_dir)
    (run_dir / f"agent2{tag}_out.txt").write_text(out)
    verdicts, repeat = {}, None
    for line in out.splitlines():
        parts = [x.strip() for x in line.split("|")]
        if parts and parts[0].upper() == "REPEAT":
            repeat = " | ".join(parts[1:])
            continue
        m = re.match(r"#?(\d+)$", parts[0]) if parts else None
        if m and len(parts) >= 2:
            verdicts[int(m.group(1))] = {"verdict": parts[1], "reason": parts[2] if len(parts) > 2 else ""}
    return verdicts, repeat


def critic(cands, picks, verdicts, run_dir, tag=""):
    """Last independent reader: sees only the post and the final text of what the editor approved. KEEP leaves the verdict,
    EDIT becomes a REWRITE, KILL becomes a SKIP (redo_rejected then sends it back to the writer). Unsure output = no send."""
    live = [(k, t) for k in picks if (t := final_text(k, verdicts.get(k["n"], {})))]
    if not live:
        return verdicts
    prompt = f"{recent_lines()}\n{learned_block()}\nREPLIES:\n\n" + "\n\n".join(
        post_block(k["n"], cands[k["n"] - 1]) + f"\nREPLY: {t}" for k, t in live)
    out = patient(prompt, (PROMPTS / "critic_reply.md").read_text(), run_dir)
    (run_dir / f"critic{tag}_out.txt").write_text(out)
    said = {}
    for line in out.splitlines():
        parts = [x.strip() for x in line.split("|")]
        if (m := re.match(r"#?(\d+)$", parts[0])) and len(parts) >= 2:
            said[int(m.group(1))] = (parts[1], parts[2] if len(parts) > 2 else "")
    verdicts = dict(verdicts)
    for k, text in live:
        word, weak = said.get(k["n"], ("KILL: no verdict from the critic", ""))
        old = verdicts[k["n"]].get("reason", "")
        if word.upper().startswith("KEEP"):
            verdicts[k["n"]] = {**verdicts[k["n"]], "reason": f"{old} | critic: keep, {weak}"}
        elif word.upper().startswith("EDIT") and ":" in word and bad_reply(new := word.split(":", 1)[1].strip().strip('"'), cands[k["n"] - 1]) is None:
            verdicts[k["n"]] = {"verdict": f"REWRITE: {new}", "reason": f"{old} | critic edit of '{text}': {weak}"}
        elif word.upper().startswith("EDIT"):
            verdicts[k["n"]] = {**verdicts[k["n"]], "reason": f"{old} | critic edit broke the format, kept: {word[:80]}"}
        else:
            verdicts[k["n"]] = {"verdict": f"SKIP: critic {word}", "reason": weak}
    log("critic: " + ", ".join(f"#{k['n']} {said.get(k['n'], ('none',))[0].split(':')[0]}" for k, _ in live))
    return verdicts


def bad_reply(text, cand):
    """Format rules a critic edit must keep. → reason or None"""
    if not text or len(text) > 200:
        return "empty or too long"
    if re.search(r"[—–;#@]|https?:", text):
        return "dash, semicolon, hashtag, @ or link"
    known = (cand.get("text") or "") + " " + (cand.get("quoted") or "")
    if [n for n in re.findall(r"\d+", text) if n not in known]:
        return "a number that is not in the post"
    return None


REDO_ROUNDS = 2


def redo_rejected(cands, picks, verdicts, run_dir, rounds=REDO_ROUNDS):
    """A draft the editor skips goes back to the writer with the reason: a new angle on the same post,
    or another post from the list when the reason is the post itself. → (picks, verdicts, redone count)"""
    redone = 0
    for rnd in range(1, rounds + 1):
        ok = [k for k in picks if final_text(k, verdicts.get(k["n"], {}))]
        bad = [k for k in picks if k not in ok]
        if not bad:
            break
        done = {k["n"] for k in ok}
        lines = [f"#{k['n']} @{cands[k['n'] - 1]['author']['handle']}: A: {k['a']} / B: {k['b']} → editor: "
                 f"{verdicts.get(k['n'], {}).get('verdict', 'SKIP')} {verdicts.get(k['n'], {}).get('reason', '')}" for k in bad]
        feedback = ("EDITOR REJECTED THESE DRAFTS, redo them (N above = how many to redo):\n" + "\n".join(lines) +
                    "\nWrite a new pair with a different angle for the same post. When the reason is the post itself "
                    "(politics, crowded thread, nothing fresh left to say), pick another post from the list instead."
                    + (f"\nDo not pick {', '.join(f'#{n}' for n in sorted(done))}: already approved." if done else ""))
        new = [k for k in agent1(cands, len(bad), run_dir, feedback, f"_redo{rnd}") if k["n"] not in done]
        log(f"redo {rnd}: {len(bad)} rejected, writer gave {len(new)} new")
        if not new:
            break
        v2, _ = agent2(cands, new, run_dir, f"_redo{rnd}")
        v2 = critic(cands, new, v2, run_dir, f"_redo{rnd}")
        verdicts = {**{k["n"]: verdicts[k["n"]] for k in ok}, **v2}
        picks = ok + new
        redone += len(new)
    return picks, verdicts, redone


UNSAFE = re.compile(r"politic|tragedy|death|dead|died|illness|disaster|slur|racis|sexual|18\+|nsfw|accus|cruel|unsafe|private|victim|abuse|false to the post|wrong (person|team|game)", re.I)


def last_version(cands, n, picks, verdicts, run_dir):
    """The owner 2026-12-30: a run always sends n. First one more round for the missing ones, then the last version of what the
    critics refused, except a reply refused as unsafe or false. → (picks, verdicts, how many were filled in)"""
    good = lambda: [k for k in picks if final_text(k, verdicts.get(k["n"], {}))]
    if len(good()) < min(n, len(cands)):
        used = {k["n"] for k in good()}
        new = [k for k in agent1(cands, n - len(used), run_dir, "Do not pick " + ", ".join(f"#{x}" for x in sorted(used)) + ": already approved." if used else "", "_topup")
               if k["n"] not in used]
        if new:
            v, _ = agent2(cands, new, run_dir, "_topup")
            v = critic(cands, new, v, run_dir, "_topup")
            old = {k["n"]: (k, verdicts.get(k["n"], {})) for k in picks}
            for k in new:
                old[k["n"]] = (k, v.get(k["n"], {}))
            picks, verdicts = [k for k, _ in old.values()], {x: w for x, (_, w) in old.items()}
    filled = 0
    for k in picks:
        if len(good()) >= n:
            break
        v = verdicts.get(k["n"], {})
        if final_text(k, v) or UNSAFE.search(f"{v.get('verdict', '')} {v.get('reason', '')}"):
            continue
        text = next((t for t in (k["a"], k["b"]) if bad_reply(t.strip('"'), cands[k["n"] - 1]) is None), None)
        if text:
            verdicts[k["n"]] = {"verdict": f"REWRITE: {text}", "reason": f"добран последней версией, критики были против: {v.get('verdict', '')} {v.get('reason', '')}"}
            filled += 1
    return picks, verdicts, filled


def final_text(pick, verdict):
    v = verdict.get("verdict", "")
    if v.upper().startswith("SEND A"):
        return pick["a"]
    if v.upper().startswith("SEND B"):
        return pick["b"]
    if v.upper().startswith("REWRITE"):
        return v.split(":", 1)[1].strip() if ":" in v else None
    return None


# ---------- send (main account, his own Chrome, through the typer extension) ----------

API = f"http://localhost:{config.PORT}"
PAUSED = AUTO / "PAUSED"          # kill switch: while this file exists nothing is sent
DAILY_CAP = 20
MAX_AGE_AT_SEND = 200             # minutes; older posts are skipped at send time


def http(method, path, body=None, timeout=10):
    import urllib.request
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def sent_today():
    with db.conn() as c:
        return c.execute("select count(*) from auto_replies where status='sent' and sent_at >= date('now')").fetchone()[0]


def pause_auto(reason):
    PAUSED.write_text(f"{datetime.now():%Y-%m-%d %H:%M} {reason}\n")
    log(f"AUTO PAUSED: {reason}")


def send_one(row):
    """Queue the approved text; the typer extension opens the post in a background tab of its own Chrome profile
    (not `open -a`, which used whatever window was last active, e.g. the work profile) and sends it. → state dict."""
    http("POST", "/api/type", {"run_id": row.get("run_id"), "id": row["post_id"], "url": row["url"], "author": row["author"],
                               "stage": "auto", "draft": row["text"], "auto": True, "open": True})
    end, state = time.time() + 180, {}
    while time.time() < end:
        time.sleep(2)
        state = http("GET", "/api/type") or {}
        if state.get("id") == row["post_id"] and state.get("status") in ("sent", "error", "already"):
            return state
    return {"status": "error", "error": "no answer from the extension in 3 min (is Chrome running, extension on?)"}


def send_all(run_id, rows, cap=DAILY_CAP, want=None):
    errors, sent = 0, 0
    for i, row in enumerate(rows):
        if want and sent >= want:  # the rest were spares
            break
        if PAUSED.exists():
            log(f"paused: {PAUSED.read_text().strip()}")
            break
        if sent_today() >= cap:
            log(f"daily cap {cap} reached")
            break
        created = datetime.fromisoformat(row["created_at"]) if row.get("created_at") else None
        if created and (datetime.now(timezone.utc) - created).total_seconds() / 60 > MAX_AGE_AT_SEND:
            log(f"skip {row['url']}: older than {MAX_AGE_AT_SEND} min now")
            continue
        st = send_one(row)
        status = {"sent": "sent", "already": "already"}.get(st.get("status"), "error")
        with db.conn() as c:
            c.execute("update auto_replies set status=?, sent_at=?, reason=coalesce(reason,'') || ? where run_id=? and post_id=?",
                      (status, db.now_iso() if status == "sent" else None,
                       f" | send error: {st.get('error')}" if status == "error" else "", run_id, row["post_id"]))
        log(f"{status}: {row['url']} · {row['text']}" + (f" · {st.get('error')}" if status == "error" else ""))
        if st.get("alarm"):
            pause_auto(f"X warning after reply to {row['url']}")
            break
        errors = errors + 1 if status == "error" else 0
        if errors >= 2:
            pause_auto("2 send errors in a row: " + str(st.get("error")))
            break
        sent += status == "sent"
        if i < len(rows) - 1 and not (want and sent >= want):
            wait = random.randint(60, 180)
            log(f"pause {wait}s")
            time.sleep(wait)
    return sent


# ---------- run ----------

async def run(topics, n_range, pause=(30, 90), dry=True, cap=DAILY_CAP):
    init_db()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = AUTO / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    with db.conn() as c:
        c.execute("insert into auto_runs (id, started_at, status, mode) values (?,?,?,?)",
                  (run_id, db.now_iso(), "running", "dry" if dry else "live"))
    stats, status = {"topics": topics}, "error"
    try:
        posts = score_all(await search_patient(topics, pause))
        if not posts:
            raise RuntimeError("X returned no posts in any search: page format changed or no network")
        done = replied_targets()
        cands = pick_candidates(posts, done)
        ids = {p["id"] for p in cands}
        for p in posts:
            p["candidate"] = p["id"] in ids
        log_posts(run_id, posts)
        stats.update(posts=len(posts), fit=sum(p["fit"]["ok"] for p in posts), candidates=len(cands),
                     relaxed=sum(1 for p in cands if p.get("relaxed")))
        log(f"{len(posts)} posts, {stats['fit']} pass reply checks, {len(cands)} candidates")
        want = random.randint(*n_range)
        n = min(want + SPARE, len(cands))
        stats["n"], stats["want"] = n, want
        result, picks = [], []
        if n:
            fetch_media(cands, run_dir)
            picks = agent1(cands, n, run_dir)
            log(f"agent1 picked {len(picks)}")
            verdicts, repeat = agent2(cands, picks, run_dir) if picks else ({}, None)
            stats["repeat"] = repeat
            verdicts = critic(cands, picks, verdicts, run_dir)
            picks, verdicts, stats["redone"] = redo_rejected(cands, picks, verdicts, run_dir)
            picks, verdicts, stats["filled"] = last_version(cands, want, picks, verdicts, run_dir)
            for k in picks:
                p, v = cands[k["n"] - 1], verdicts.get(k["n"], {"verdict": "SKIP: no verdict", "reason": ""})
                text = final_text(k, v)
                mark(run_id, p["id"], picked=1, verdict=v["verdict"][:200])
                row = {"post": p["url"], "author": p["author"]["handle"], "followers": p["author"]["followers"],
                       "age_min": p["age_min"], "views": p["views"], "replies": p["replies"], "rv": p["rv"]["score"],
                       "score": p["s"]["score"], "relaxed": bool(p.get("relaxed")), "text": p["text"][:280],
                       "mode": k["mode"], "attached": k["attached"], "a": k["a"], "b": k["b"],
                       "verdict": v["verdict"], "reason": v["reason"], "final": text}
                result.append(row)
                with db.conn() as c:
                    c.execute("insert or replace into auto_replies (run_id, post_id, url, author, mode, draft_a, draft_b, "
                              "verdict, reason, final_text, status) values (?,?,?,?,?,?,?,?,?,?,?)",
                              (run_id, p["id"], p["url"], p["author"]["handle"], k["mode"], k["a"], k["b"], v["verdict"],
                               v["reason"], text, ("dry" if dry else "approved") if text else "skipped"))
        stats["approved"] = sum(1 for r in result if r["final"])
        if not dry:
            to_send = [{"post_id": cands[k["n"] - 1]["id"], "url": cands[k["n"] - 1]["url"], "author": r["author"],
                        "created_at": cands[k["n"] - 1]["created_at"], "text": r["final"]}
                       for k, r in zip(picks, result) if r["final"]]
            random.shuffle(to_send)
            to_send.sort(key=lambda r: r["post_id"] in {cands[k["n"] - 1]["id"] for k in picks if verdicts[k["n"]]["reason"].startswith("добран")})
            stats["sent"] = send_all(run_id, to_send, cap, want)
        out = {"run": run_id, "stats": stats, "replies": result,
               "candidates": [{"n": i, "url": p["url"], "author": p["author"]["handle"], "followers": p["author"]["followers"],
                               "age_min": p["age_min"], "views": p["views"], "replies": p["replies"], "rv": p["rv"]["score"],
                               "score": p["s"]["score"], "fit": p["fit"], "relaxed": bool(p.get("relaxed")),
                               "media": [m["type"] for m in p["media"]], "text": p["text"][:200]}
                              for i, p in enumerate(cands, 1)]}
        (run_dir / "run.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
        status = "done"
        return out
    except Exception as e:
        stats["error"] = str(e) if isinstance(e, NeedCheck) else repr(e)[:500]
        if isinstance(e, NeedCheck):
            notify(str(e))
        raise
    finally:
        with db.conn() as c:
            c.execute("update auto_runs set finished_at=?, status=?, stats=? where id=?",
                      (db.now_iso(), status, json.dumps(stats), run_id))


HOST = AUTO / "HOST"  # the one mac allowed to send: hardware UUID (+ name), in x-scout-data so both macs see it


def mac_id():
    out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True).stdout
    m = re.search(r'"IOPlatformUUID" = "([^"]+)"', out)
    return m.group(1) if m else ""


def is_send_host():
    return HOST.exists() and HOST.read_text().split()[0] == mac_id()


def sync_data(msg):
    """Commit and push data/ (x-scout-data) so another mac can pick up from here. Best effort: a failure only logs."""
    d = str(config.DATA)
    try:
        subprocess.run(["git", "-C", d, "add", "-A"], check=True, capture_output=True)
        if subprocess.run(["git", "-C", d, "diff", "--cached", "--quiet"]).returncode:
            subprocess.run(["git", "-C", d, "commit", "-qm", msg], check=True, capture_output=True)
        r = subprocess.run(["git", "-C", d, "push", "-q"], capture_output=True, text=True, timeout=60)
        if r.returncode:
            log(f"data push failed: {r.stderr.strip()[:200]}")
    except Exception as e:  # noqa: BLE001
        log(f"data sync failed: {e}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--topics", default="ai,gamedev,viral,viralmedia,viralaccounts,trends")
    ap.add_argument("--replies", default="2-3", help="random range, e.g. 4-8")
    ap.add_argument("--pause", default="30-90", help="seconds between searches")
    ap.add_argument("--send", action="store_true", help="send approved replies from the main account (default: dry run)")
    ap.add_argument("--jitter", default="0-0", help="minutes to sleep before starting, e.g. 0-30 for cron runs")
    ap.add_argument("--cap", type=int, default=DAILY_CAP, help="max auto replies sent per day")
    a = ap.parse_args(argv)
    jlo, jhi = (int(x) for x in a.jitter.split("-"))
    if jhi:
        j = random.randint(jlo * 60, jhi * 60)
        log(f"start in {j // 60} min")
        time.sleep(j)
    if a.send and PAUSED.exists():  # a dry run sends nothing, so the pause does not stop it
        log(f"auto is paused, nothing done: {PAUSED.read_text().strip()}")
        return 0
    if a.send and not is_send_host():
        log(f"this mac is not the send host ({HOST.read_text().strip() if HOST.exists() else 'no data/auto/HOST'}), "
            "nothing done; scripts/bootstrap.sh on this mac makes it the host")
        return 0
    lo, hi = (int(x) for x in a.replies.split("-"))
    plo, phi = (int(x) for x in a.pause.split("-"))
    topics = [t for t in a.topics.split(",") if t in TOPICS or t == "trends"]
    from .content import lock
    held = lock()  # posts and replies share the scout profile and the extension
    out = asyncio.run(run(topics, (lo, hi), (plo, phi), dry=not a.send, cap=a.cap))
    held.close()
    if a.send:
        sync_data(f"auto: run {out.get('run', '')}")
    print(json.dumps(out["stats"], ensure_ascii=False))
    for r in out["replies"]:
        print(f"\n{r['post']}  @{r['author']} ({r['followers']})  {r['age_min']:.0f}m  {r['views']} views  rv {r['rv']}")
        print(f"  {r['mode']} · {r['attached']}\n  A: {r['a']}\n  B: {r['b']}\n  → {r['verdict']} · {r['reason']}")


if __name__ == "__main__":
    sys.exit(main())
