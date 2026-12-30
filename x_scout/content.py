"""Own posts and the daily article. Once a day (launchd, 20:00): refresh our numbers → writer drafts posts and one article from
the owner's notes → independent critic → blind before/after check of its edits → fact check against the notes → posts go into
X's own scheduler for the free slots (00:00, 12:00, 16:00, 22:00), the article is published (the owner's choice 2026-12-24; before that it stayed a draft).

    uv run python -m x_scout.content            # dry run: everything except X
    uv run python -m x_scout.content --send     # what launchd runs
    uv run python -m x_scout.content --send --no-article --limit 1

Nothing weak is posted to fill a slot: when fewer posts pass, fewer go out. Passed leftovers stay as stock and are judged again
next time. Prompts: data/prompts/. Pause: data/auto/PAUSED (everything) or data/auto/PAUSED_POSTS (only this).
"""
import argparse
import asyncio
import base64
import fcntl
import html
import json
import random
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import auto, config, db, own_stats, visual

BRAIN = Path.home() / "dev" / "brain"
RUNS = auto.AUTO / "content"
PAUSED_POSTS = auto.AUTO / "PAUSED_POSTS"
SLOTS = (11, 14, 16, 18, 20, 22)  # local hours. The owner 2026-12-30: always 6 posts a day at different times (was 16 and 22)
COVER_FALLBACK = ["minimalist", "landscape", "night sky", "abstract"]  # moods that always have good photos
POST_LIMIT = 700  # Premium account: room for the how and the why, not only the event (was 280)
MIN_LEAD = timedelta(minutes=20)
SPARE = 4  # drafts above the number of slots, so the critic has something to kill
log = auto.log

# data/content.json (private repo): which notes may be read (always, logs, cards) and "private", a regex of words that never reach
# a prompt or a post. No file = no run: without the list nothing guards the owner's private life.
CONF = config.DATA / "content.json"
_conf = json.loads(CONF.read_text()) if CONF.exists() else {}
ALWAYS, LOGS, CARDS = _conf.get("always", []), _conf.get("logs", []), _conf.get("cards", [])
CARDS_PER_RUN = _conf.get("cards_per_run", 5)
PRIVATE = re.compile(_conf.get("private") or r"(?!)", re.I)

SCHEMA = """
create table if not exists own_queue (
  id integer primary key, kind text, status text, created_at text, slot text, title text, text text, data text, note text, url text
);
"""
# status: stock (passed, seeded, or X failed to take it: waits for a slot) | scheduled | draft (article in X) | published | killed | error


# ---------- small helpers ----------

def init():
    own_stats.init()
    with db.conn() as c:
        c.executescript(SCHEMA)


def rows(where, *args):
    with db.conn() as c:
        return [{**dict(r), "data": json.loads(r["data"] or "{}")} for r in c.execute(f"select * from own_queue where {where}", args)]


DRY = False  # a dry run leaves the queue as it was


def put(kind, status, title, text, data, note="", slot=None, url=None, id=None):
    if DRY:
        return id
    with db.conn() as c:
        if id:
            c.execute("update own_queue set status=?, title=?, text=?, data=?, note=?, slot=?, url=? where id=?",
                      (status, title, text, json.dumps(data, ensure_ascii=False), note, slot, url, id))
            return id
        return c.execute("insert into own_queue (kind, status, created_at, slot, title, text, data, note, url) values (?,?,?,?,?,?,?,?,?)",
                         (kind, status, db.now_iso(), slot, title, text, json.dumps(data, ensure_ascii=False), note, url)).lastrowid


def parse_json(out):
    """The object in a model answer, with or without a code fence."""
    a, b = out.find("{"), out.rfind("}")
    if a < 0 or b < a:
        raise ValueError(f"no JSON in the answer: {out[:200]}")
    return json.loads(out[a:b + 1], strict=False)


DEADLINE = [0.0]  # set by run(): how long a call may wait for Claude to come back


def call(prompt, system, pause=600):
    """auto.claude, but an outage is waited out: on 2026-12-23 one refused call cost a whole day of posts and the article."""
    while True:
        try:
            return auto.claude(prompt, system, config.CLAUDE_CWD, tools="")
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            if time.time() + pause > DEADLINE[0]:
                raise
            log(f"claude is not available, next try in {pause // 60} min: {str(e)[:160]}")
            time.sleep(pause)


def ask(name, prompt, run_dir, tag):
    """One agent call without tools, answer kept in the run folder. A broken JSON gets one more try."""
    (run_dir / f"{tag}_prompt.txt").write_text(prompt)
    system = (auto.PROMPTS / f"{name}.md").read_text()
    for attempt in (1, 2):
        out = call(prompt, system)
        (run_dir / f"{tag}_out.txt").write_text(out)
        try:
            return parse_json(out)
        except ValueError as e:
            log(f"{tag}: bad JSON, try {attempt}: {str(e)[:120]}")
    raise RuntimeError(f"{tag}: no usable JSON twice")


# ---------- what the agents see ----------

def clean(text):
    return "\n".join(ln[:1200] for ln in text.splitlines() if not PRIVATE.search(ln))


def sources(today, log_lines=45, cap=16_000):
    """Plan + log tails + a few project cards. Cards rotate by day; the ones edited in the last 3 days come first."""
    cards = [c for c in CARDS if (BRAIN / c).exists()]
    fresh = [c for c in cards if time.time() - (BRAIN / c).stat().st_mtime < 3 * 86400]
    k = today.toordinal() * CARDS_PER_RUN % max(len(cards), 1)
    pick = list(dict.fromkeys(fresh[:2] + (cards + cards)[k:k + CARDS_PER_RUN]))[:CARDS_PER_RUN + 1]
    out = []
    for rel in ALWAYS + LOGS + pick:
        f = BRAIN / rel
        if not f.exists():
            continue
        t = f.read_text()
        if rel in LOGS:
            t = "\n".join(t.splitlines()[-log_lines:])
        out.append(f"=== {rel}\n{clean(t)[:cap]}")
    return "\n\n".join(out)


def full_sources(items):
    """For the fact check: the whole cards named in the facts, not the cut ones."""
    names = {f.get("file") or f.get("source") or "" for it in items for f in it["data"].get("facts", [])}
    want = [c for c in ALWAYS + LOGS + CARDS if any(c in n for n in names)]
    parts = [f"=== {c}\n{clean((BRAIN / c).read_text())}" for c in want if (BRAIN / c).exists()]
    # evidence gathered outside the notes (a git log, a game analysis) travels with the item
    parts += [f"=== checked evidence for {it['key']}\n{it['data']['extra']}" for it in items if it["data"].get("extra")]
    return "\n\n".join(parts)


def voice():
    t = (BRAIN / ".claude/commands/tweet.md").read_text()
    return "VOICE (rules in Russian, the texts are in English)\n" + t[t.index("# Голос"):]


def published():
    """Everything already out or waiting, so no story runs twice."""
    with db.conn() as c:
        own = [r["text"] for r in c.execute("select text from own_posts where kind='post' order by created_at desc limit 60")]
    f = BRAIN / "posting/2-areas/публикации.md"
    old = [ln[:260] for ln in (f.read_text().splitlines() if f.exists() else []) if ln.startswith("| 20")][:40]
    q = [f"[{r['kind']}, {r['status']}] {r['title'] or ''} {r['text'][:260]}" for r in rows("status in ('scheduled','draft','published')")]
    return "ALREADY PUBLISHED OR QUEUED\n" + "\n".join("- " + re.sub(r"\s+", " ", t)[:260] for t in q + own + old)


def context(today):
    return f"TODAY: {today:%A, %d %B %Y}\n\n{voice()}\n\n{published()}\n\n{own_stats.learned()}"


# ---------- rules in code: a model's word is not enough for these ----------

def numbers(text):
    """Numbers as comparable strings: 484,000 = 484k = 484 000 = 484 тыс."""
    out = set()
    # a range shares its unit: "1,1–1,3 тыс" is 1100 to 1300
    text = re.sub(r"(\d+(?:[.,]\d+)?)\s*([–—-]|to|до)\s*(\d+(?:[.,]\d+)?)\s*(k\b|к\b|тыс|млн)", r"\1 \4 \2 \3 \4", text, flags=re.I)
    for m in re.finditer(r"(\d[\d,. \u00a0]*\d|\d)\s*(k\b|к\b|тыс|m\b|млн)?", text, re.I):
        raw, unit = m.group(1), (m.group(2) or "").lower()
        whole = re.sub(r"[, \u00a0](?=\d{3}(\D|$))", "", raw)
        for part in re.split(r"[ \u00a0]", whole):
            v = part.strip(".,").replace(",", ".")
            if not re.fullmatch(r"\d+(\.\d+)?", v):
                out.update(re.findall(r"\d+", v))
                continue
            x = float(v) * (1000 if unit in ("k", "к", "тыс") else 1_000_000 if unit else 1)
            out.add(f"{x:g}" if x < 1e6 else str(int(x)))
    return out


def unknown_numbers(text, src):
    have = numbers(src) | {f"{int(x):d}" for x in re.findall(r"\d+", src)}  # 27.10 is a date in the notes: 27 and 10 count too
    return sorted(n for n in numbers(text) if n not in have and float(n) > 12)


def lint(text, limit=POST_LIMIT):
    """→ reason the text can't go out, or None."""
    if not text.strip():
        return "empty"
    if len(text) > limit:
        return f"{len(text)} characters"
    prose = re.sub(r"```.*?```", "", text, flags=re.S)  # code in an article may hold anything
    if re.search(r"https?:|www\.|(^|\s)[#@]\w", prose):
        return "link, hashtag or mention"
    if re.search(r"[—–]", prose):
        return "long dash"
    if re.search(r"[А-Яа-яЁё]", prose):
        return "Russian letters"
    if re.search(r"\[(уточнить|\?|todo)", text, re.I):
        return "an open question in brackets"
    if m := PRIVATE.search(text):
        return f"private: {m.group(0)}"
    return None


# ---------- posts ----------

NOTES = auto.PROMPTS / "critic_notes.md"


def critic_notes():
    """What the critic said about the last batches: goes into the writer's prompt, so the same mistake is not made every night."""
    return "WHAT THE CRITIC KEEPS FINDING (newest first)\n" + NOTES.read_text() if NOTES.exists() else ""


def add_note(note):
    if note and not DRY:
        old = NOTES.read_text().splitlines() if NOTES.exists() else []
        NOTES.write_text("\n".join([f"- {datetime.now():%Y-%m-%d}: " + re.sub(r"\s+", " ", note)] + old[:6]) + "\n")


def item_block(it, facts=True):
    f = "\n".join(f"  - {x.get('claim')} ({x.get('file') or x.get('source')}): \"{x.get('quote', '')}\"" for x in it["data"].get("facts", []))
    img = it["data"].get("image")
    return f"ID: {it['key']}\nTEXT:\n{it['text']}" + (f"\nFACTS:\n{f}" if facts else "") + \
        (f"\nPICTURE: {json.dumps(img, ensure_ascii=False)}" if isinstance(img, dict) else "")


def write_posts(n, src, ctx, run_dir, tag, notes=""):
    hooks = (auto.PROMPTS / "hooks.md").read_text()
    d = ask("writer_posts", f"{ctx}\n\n{hooks}\n\nWrite {n} posts.\n{critic_notes()}\n{notes}\n\nSOURCES\n{src}", run_dir, tag)
    out = []
    for i, p in enumerate(d.get("posts") or []):
        vs = [t for v in p.get("versions") or [] if (t := (v.get("text") or "").strip()) and not lint(t)]
        if vs:
            out.append({"key": f"{tag}-{i}", "id": None, "title": p.get("topic", ""), "text": vs[0], "versions": vs,
                        "data": {k: p.get(k) for k in ("take",)} | {"facts": p.get("facts") or []}})
    return out


MIN_HOOK = 4  # of 5: "I stop". 3 is "nice, but my thumb keeps moving"


def judge_hooks(items, run_dir, tag):
    """A reader who sees only texts, no facts and no author, picks the version that stops the scroll. → (kept, dropped)"""
    if not items:
        return [], []
    cards = [(it, f"{it['key']}/v{j}", t) for it in items for j, t in enumerate(it.get("versions") or [it["text"]])]
    groups = [[c for c in cards if c[0] is it] for it in items]
    for g in groups:
        random.shuffle(g)
    random.shuffle(groups)
    d = ask("hook_judge", "\n\n".join(f"POST {g[0][0]['key']}\n" + "\n\n".join(f"ID: {k}\n{t}" for _, k, t in g) for g in groups), run_dir, tag)
    said = {str(x.get("id")): x for x in d.get("items") or []}
    best = d.get("best") or {}
    kept, dropped = [], []
    for it in items:
        mine = [(int((said.get(k) or {}).get("stop") or 0), best.get(it["key"]) == k, k, t) for o, k, t in cards if o is it]
        score, _, k, text = max(mine, key=lambda m: m[:2])
        if it.pop("versions", None):
            it["text"] = text
            it["data"]["history"] = [["writer", text]]
        it["data"]["hook"] = {"stop": score, "why": (said.get(k) or {}).get("why")}
        if score >= MIN_HOOK:
            kept.append(it)
        else:
            it["dead"] = f"hook {score} of 5: {it['data']['hook']['why']}"
            dropped.append(it)
    log(f"{tag}: {len(kept)} of {len(items)} first lines stop the scroll")
    return kept, dropped


def critic_posts(items, ctx, run_dir, tag):
    """→ (survivors, best first, note for the writer, killed). An edit counts only when it is not worse in a blind comparison."""
    d = ask("critic_post", ctx + "\n\nDRAFTS\n\n" + "\n\n".join(item_block(it) for it in random.sample(items, len(items))), run_dir, tag)
    said = {str(x.get("id")): x for x in d.get("items") or []}
    live, killed, edits = [], [], []
    for it in items:
        s = said.get(it["key"])
        it["data"]["critic"] = s
        v = (s or {}).get("verdict", "KILL").upper()
        sc = (s or {}).get("scores") or {}
        if any(isinstance(sc.get(k), (int, float)) and sc[k] <= 2 for k in ("hook", "edge", "value", "send")):
            v = "KILL"  # rule in code: nothing to take away or no reason to stop = a dead post, whatever the verdict said
        if v == "KILL":
            killed.append(it)
            continue
        new = ((s or {}).get("text") or "").strip()
        if v == "EDIT" and new and new != it["text"] and not lint(new):
            edits.append((it, new))
        live.append(it)
    for it, new in keep_better(edits, run_dir, tag) if edits else []:
        it["data"].setdefault("history", []).append(["critic", new])
        it["text"] = new
    rank = {k: i for i, k in enumerate(d.get("ranking") or [])}
    live.sort(key=lambda it: rank.get(it["key"], 99))
    log(f"{tag}: {len(items)} drafts, {len(live)} live, {len(edits)} edited, {len(killed)} killed")
    return live, d.get("note") or "", killed


COMPARE = """You compare two versions of the same post for X as a stranger scrolling the feed. Which one would you rather read, is
clearer in 2 seconds and sounds more like a person talking? Length and order are no argument. "same" is a normal answer.
Output one JSON object, nothing else: {"pairs":[{"id":"...","better":"1|2|same"}]}"""


def keep_better(edits, run_dir, tag):
    """Each pair is shown in both orders. The original stays only when it wins in both."""
    pairs = []
    for it, new in edits:
        pairs += [(f"{it['key']}/a", it["text"], new), (f"{it['key']}/b", new, it["text"])]
    random.shuffle(pairs)
    out = call("\n\n".join(f"ID: {k}\n[1]\n{a}\n[2]\n{b}" for k, a, b in pairs), COMPARE)
    (run_dir / f"{tag}_compare.txt").write_text(out)
    try:
        got = {p["id"]: str(p["better"]) for p in parse_json(out)["pairs"]}
    except (ValueError, KeyError, TypeError):
        return edits
    lost = {it["key"] for it, _ in edits if got.get(f"{it['key']}/a") == "1" and got.get(f"{it['key']}/b") == "2"}
    if lost:
        log(f"{tag}: the original won in both orders: {', '.join(sorted(lost))}")
    return [(it, new) for it, new in edits if it["key"] not in lost]


def fact_check(items, today, src, run_dir, tag, limit=POST_LIMIT, more=""):
    """→ items that may go out. A model checks claims against the notes, then code checks numbers and format."""
    if not items:
        return []
    src = (full_sources(items) or src) + more + "\n\n=== already published by the author himself (newer than the notes)\n" + published()
    d = ask("factcheck", f"TODAY: {today:%A, %d %B %Y}\n\nSOURCES\n{src}\n\nTEXTS\n\n" + "\n\n".join(item_block(it) for it in items), run_dir, tag)
    said = {str(x.get("id")): x for x in d.get("items") or []}
    ok = []
    for it in items:
        s = said.get(it["key"]) or {"verdict": "KILL", "problems": ["no answer from the fact check"]}
        it["data"]["facts_check"] = s
        v = str(s.get("verdict")).upper()
        if v == "FIX" and (s.get("text") or "").strip():
            it["text"] = s["text"].strip()
            it["data"].setdefault("history", []).append(["facts", it["text"]])
        elif v == "FIX" and s.get("edits"):
            it["text"], n = apply_edits(it["text"], s["edits"])
            if n < len(s["edits"]):
                v = "KILL"
                s["problems"] = (s.get("problems") or []) + ["a fact fix could not be applied"]
        elif v != "OK":
            v = "KILL"
        extra = json.dumps(it["data"].get("facts") or [], ensure_ascii=False)
        why = lint(it["text"], limit) or (f"numbers not in the notes: {bad}" if (bad := unknown_numbers(it["text"], src + extra)) else None)
        if v == "KILL" or why:
            it["dead"] = why or "; ".join(s.get("problems") or ["fact check"])
            log(f"{tag}: {it['key']} out: {it['dead'][:160]}")
        else:
            ok.append(it)
    return ok


def apply_edits(text, edits):
    done = 0
    for e in edits:
        if e.get("find") and text.count(e["find"]) == 1:
            text, done = text.replace(e["find"], e.get("replace") or ""), done + 1
    return re.sub(r"\n{3,}", "\n\n", text), done


def make_posts(need, today, run_dir, rounds=3, theme=None, avoid=None):
    """→ (passed, best first; dead). Stock goes through the same critic and fact check as new drafts: it may be stale by now."""
    ctx, src, more = context(today), sources(today), ""
    if theme:  # the article of the day: its posts stay with the same project, and its checked text is a source too
        more = f"\n\n=== article of the day (facts already checked)\n{theme['title']}\n\n{theme['text']}"
        names = {f.get("file") or "" for f in theme["data"].get("facts") or [] if isinstance(f, dict)}
        cards = [c for c in CARDS if any(c in n for n in names) or c.split("/")[0].lower() in theme["text"].lower() or Path(c).stem in theme["text"].lower()]
        src = "\n\n".join(f"=== {c}\n{clean((BRAIN / c).read_text())[:16_000]}" for c in dict.fromkeys(cards[:6]) if (BRAIN / c).exists()) + "\n\n" + src
        ctx += f"\n\nTHEME: the project of today's article, \"{theme['title']}\". It goes out tonight, the posts tomorrow: do not retell its main story."
    else:
        ctx += "\n\nTHEME: none. Take the strongest events from any project; the posts of one day are about different projects."
    if avoid:
        ctx += f"\n\nTONIGHT'S ARTICLE (do not retell its story in a post): {avoid['title']}\n{avoid['text'][:1500]}"
    passed, dead, notes = [], [], ""
    for rnd in range(1, rounds + 1):
        stock = [{**r, "key": f"stock-{r['id']}"} for r in rows("kind='post' and status='stock' order by id limit 9")] if rnd == 1 else []
        n = need - len(passed) + SPARE - len(stock)
        new = write_posts(n, src + more, ctx, run_dir, f"posts{rnd}", notes) if n > 0 else []
        new, flat = judge_hooks(new, run_dir, f"hooks{rnd}")
        live, note, killed = critic_posts(stock + new, ctx, run_dir, f"critic{rnd}")
        for it in killed:
            it["dead"] = "critic: " + str((it["data"].get("critic") or {}).get("why") or "no verdict")
        add_note(note)
        good = fact_check(live, today, src, run_dir, f"facts{rnd}", more=more)
        fixed = [it for it in good if it["data"].get("history", [["", ""]])[-1][0] == "facts"]
        if fixed:  # a fact fix can kill the joke: the critic looks once more, its new edits are not taken (they'd need a new fact check)
            texts = {it["key"]: it["text"] for it in fixed}
            alive, _, lost = critic_posts(fixed, ctx, run_dir, f"critic{rnd}_after_facts")
            for it in alive:
                it["text"] = texts[it["key"]]
                if it["data"]["history"][-1][0] == "critic":
                    it["data"]["history"].pop()
            good = [it for it in good if it not in lost]
            killed += lost
            for it in lost:
                it["dead"] = "critic after the fact fix: " + str((it["data"].get("critic") or {}).get("why") or "")
        good, weak = judge_hooks(good, run_dir, f"hooks{rnd}_final")  # edits may have made the first line flat
        killed += flat + weak
        dead += killed + [it for it in live if it not in good and it not in killed]
        passed += good
        if len(passed) >= need:
            break
        notes = ("THE CRITIC ON THE LAST BATCH: " + note + "\nDo not bring these back:\n" +
                 "\n".join(f"- {it['title']}: {it['text'][:100]!r} → {it['dead'][:200]}" for it in dead) +
                 "\nAlready chosen, pick other events:\n" + "\n".join(f"- {it['title']}" for it in passed))
    if len(passed) < need:
        passed, dead = fill_posts(need, passed, dead, today, src, run_dir, more)
    return passed, dead


def fill_posts(need, passed, dead, today, src, run_dir, more=""):
    """The owner 2026-12-30: always 6 posts a day; when writer and critic did not agree, the last version goes out. Best scores
    first, one post per event. The fact check and the rules in code still decide: nothing false or private fills a slot."""
    rank = lambda it: ((it["data"].get("hook") or {}).get("stop") or 0, sum(v for v in ((it["data"].get("critic") or {}).get("scores") or {}).values() if isinstance(v, (int, float))))
    pool = sorted((it for it in dead if str(it["dead"]).startswith(("critic", "hook")) and not re.search(r"private|invented|not in the facts|already published", str(it["dead"]), re.I)), key=rank, reverse=True)
    seen, one = {it["title"].lower() for it in passed}, []
    for it in pool:
        if it["title"].lower() not in seen:
            seen.add(it["title"].lower())
            one.append(it)
    why = {id(it): it["dead"] for it in one}
    ok = fact_check(one[:(need - len(passed)) * 2], today, src, run_dir, "facts_fill", more=more)[:need - len(passed)] if one else []
    for it in ok:
        it["data"]["filled"] = why[id(it)]
        it.pop("dead", None)
    log(f"filled {len(ok)} of {need - len(passed)} missing posts with last versions")
    return passed + ok, [it for it in dead if not any(it is o for o in ok)]


# ---------- article ----------

def to_html(body):
    """Our small markup → what X's article editor accepts by paste (checked 2026-12-23: h2, p, b, ul, pre)."""
    inline = lambda s: re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(s, quote=False))
    out, ul, code = [], [], None
    def flush():
        if ul:
            out.append("<ul>" + "".join(f"<li>{x}</li>" for x in ul) + "</ul>")
            ul.clear()
    for ln in body.splitlines():
        if ln.strip().startswith("```"):
            if code is None:
                flush()
                code = []
            else:
                out.append("<pre><code>" + html.escape("\n".join(code), quote=False) + "</code></pre>")
                code = None
        elif code is not None:
            code.append(ln)
        elif ln.startswith("- "):
            ul.append(inline(ln[2:].strip()))
        elif ln.strip():
            flush()
            out.append(f"<h2>{inline(ln[3:].strip())}</h2>" if ln.startswith("## ") else f"<p>{inline(ln.strip())}</p>")
    flush()
    if code:
        out.append("<pre><code>" + html.escape("\n".join(code), quote=False) + "</code></pre>")
    return "".join(out)


def make_article(today, run_dir):
    """→ (item or None, why not). One try with stock, then one or two fresh ones."""
    ctx, why = context(today), "nothing passed"
    stock = rows("kind='article' and status='stock' order by id limit 1")
    src = sources(today, cap=30_000)
    notes = ""
    refused = []
    for attempt in range(3):
        tag = f"article{attempt + 1}"
        if stock and attempt == 0:
            it = {**stock[0], "key": "article"}
        else:
            d = ask("writer_article", f"{ctx}\n\n{notes}\n\nSOURCES\n{src}", run_dir, tag)
            it = {"key": "article", "id": None, "title": d["title"], "text": d["body"],
                  "data": {k: d.get(k) for k in ("facts", "wallpaper", "cover", "images", "post", "topic")}}
        d = ask("critic_article", f"{ctx}\n\nFACTS\n{it['data'].get('extra') or json.dumps(it['data'].get('facts'), ensure_ascii=False)}\n\nARTICLE\nTitle: {it['title']}\n\n{it['text']}",
                run_dir, tag + "_critic")
        it["data"]["critic"] = {k: d.get(k) for k in ("scores", "stopped_at", "weakest", "verdict", "why")}
        if str(d.get("verdict")).upper() == "KILL":
            why = "critic: " + str(d.get("why"))
            it["dead"] = why
            refused.append(it)
        else:
            it["text"], n = apply_edits(it["text"], d.get("edits") or [])
            if d.get("title") and len(d["title"]) <= 70:
                it["title"] = d["title"].strip()
            log(f"{tag}: critic {d.get('verdict')}, {n} of {len(d.get('edits') or [])} edits applied")
            it["text"] = f"TITLE: {it['title']}\n\n{it['text']}"
            good = fact_check([it], today, src, run_dir, tag + "_facts", limit=9000)
            it["title"], it["text"] = it["text"].split("\n\n", 1)
            it["title"] = it["title"].removeprefix("TITLE: ").strip()
            if good:
                return it, None
            why = it["dead"]
        log(f"{tag}: dropped, {why[:200]}")
        if it["id"]:
            put("article", "killed", it["title"], it["text"], it["data"], why, id=it["id"])
        notes = f"The last try was dropped ({it['title']}): {why}\nPick another story or avoid that problem."
    for it in reversed(refused):  # the owner 2026-12-30: always one article; no agreement = the last version whose facts hold
        text, it["text"] = it["text"], f"TITLE: {it['title']}\n\n{it['text']}"
        if fact_check([it], today, src, run_dir, "article_fill_facts", limit=9000):
            title, it["text"] = it["text"].split("\n\n", 1)
            it["title"] = title.removeprefix("TITLE: ").strip()
            it["data"]["filled"] = it.pop("dead", None)
            log("article: filled with the last version the critic refused")
            return it, None
        it["text"] = text
    return None, why


# ---------- X ----------

def free_slots(now, limit=6):
    """Slots from now to tomorrow's last one that have no post yet."""
    taken = {r["slot"] for r in rows("kind='post' and status='scheduled'")}
    out = []
    for d in (0, 1):
        day = (now + timedelta(days=d)).replace(minute=0, second=0, microsecond=0)
        out += [day.replace(hour=h) for h in SLOTS]
    return [s for s in out if s >= now + MIN_LEAD and s.isoformat() not in taken][:limit]


def when(slot):
    clock = f"{slot.hour % 12 or 12}:{slot.minute:02d} {'AM' if slot.hour < 12 else 'PM'}"
    return {"day": f"{slot:%A, %B} {slot.day}, {slot.year}", "time": clock, "chip": f"{slot:%a, %b} {slot.day}, {slot.year} at {clock}"}


def media(path):
    return {"name": Path(path).name, "b64": base64.b64encode(Path(path).read_bytes()).decode()}


def x_job(job, timeout=300, **fields):
    """Hand a job to the extension in his Chrome and wait. → the last state ({"status": "sent" | "error", ...})"""
    jid = f"own-{job}-{int(time.time() * 1000)}"
    auto.http("POST", "/api/own", {"id": jid, "job": job, **fields}, timeout=30)
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(2)
        st = auto.http("GET", "/api/type") or {}
        if st.get("id") == jid and st.get("status") in ("sent", "error"):
            return st
    return {"status": "error", "error": f"no answer from the extension in {timeout} s (is Chrome running, extension on?)"}


def in_list(text, listing):
    flat = lambda s: re.sub(r"\W+", " ", s).strip().lower()
    return flat(text)[:60] in flat(listing)


def schedule(items, slots, run_dir):
    """Put posts into X's scheduler, then read X's own list: only what is there counts as scheduled."""
    done = []
    for it, slot in zip(items, slots):
        pic = None  # the owner 2026-12-26: posts go out as text only, no picture
        st = x_job("schedule", draft=it["text"], when=when(slot), media=None)
        log(f"{slot:%d.%m %H:%M} {st['status']}: {it['text'][:60]!r} {st.get('error') or ''}")
        it["slot"], it["picture"], it["error"] = slot, str(pic) if pic else None, st.get("error")
        done.append(it)
        if st.get("alarm"):
            PAUSED_POSTS.write_text(f"{datetime.now():%Y-%m-%d %H:%M} X warning: {st.get('error')}\n")
            break
        time.sleep(random.randint(20, 45))
    st = x_job("list", timeout=120)
    listing = st.get("result") or ""
    if not re.search(r"Will send on|Hold that thought", listing):
        listing = ""  # some other window was read: no evidence either way
    (run_dir / "x_scheduled.txt").write_text(listing or str(st))
    for it in done:
        # no list → trust the answer of the job itself; with a list, the list decides (a click may work after a timeout)
        ok = in_list(it["text"], listing) if listing else not it["error"]
        it["ok"] = ok
        note = "" if ok else (it["error"] or "not in X's list of scheduled posts")
        it["id"] = put("post", "scheduled" if ok else "stock", it["title"], it["text"], it["data"], note,
                       it["slot"].isoformat() if ok else None, id=it["id"])
    return done


def article_media(it, run_dir):
    """→ (cover, pictures, body). The owner 2026-12-26: the only picture is a good wallhaven photo as the cover; no drawn charts,
    tables or covers. Real files named in images (screenshots) still go in."""
    pics, body = [], it["text"]
    for i, spec in enumerate(it["data"].get("images") or [], 1):
        p = Path(spec) if isinstance(spec, str) else None
        mark = f"[[IMG{i}]]"
        if p and p.exists() and body.count(mark) == 1:
            pics.append(p)
            body = body.replace(mark, f"[[IMG_{len(pics)}]]")
        else:
            body = body.replace(mark, "")
    body = re.sub(r"\n{3,}", "\n\n", re.sub(r"\[\[IMG\d+\]\]", "", body)).replace("[[IMG_", "[[IMG")
    wp = it["data"].get("wallpaper") or (it["data"].get("topic") or "").split(":")[0]
    words = wp if isinstance(wp, list) else [wp]
    cover = visual.wallhaven_best([*words, *COVER_FALLBACK], run_dir / "article-cover")
    if not cover:
        log(f"no wallhaven cover for {words!r}: the article goes without a cover")
    return cover, pics, body


# ---------- run ----------

def report(run_dir, now, posts, spare, dead, article, art_why, sent):
    L = [f"# {now:%Y-%m-%d %H:%M} · посты и статья", ""]
    for it in posts:
        ok = it.get("ok")
        L += [f"## {it['slot']:%d.%m %H:%M} · {('запланирован' + (', добран последней версией, критик был против: ' + str(it['data']['filled'])[:300] if it['data'].get('filled') else '')) if ok else 'НЕ запланирован: ' + str(it.get('error') or 'нет в списке X') if sent else 'пробный прогон'}",
              "", it["text"], ""] if it.get("slot") else []
    L += ["## Статья", "", f"{article['title']} · {article.get('url') or article.get('error') or 'пробный прогон'}" if article else f"нет: {art_why}", ""]
    if spare:
        L += ["## Прошли, остались в запасе", ""] + [f"- {it['title']}" for it in spare] + [""]
    if dead:
        L += ["## Отклонено", ""] + [f"- {it['title']}: {it['dead'][:300]}" for it in dead] + [""]
    if article:
        (run_dir / "article.md").write_text(f"# {article['title']}\n\n{article['text']}\n")
    (run_dir / "report.md").write_text("\n".join(L))


def notify(text):
    subprocess.run(["osascript", "-e", f'display notification {json.dumps(text, ensure_ascii=False)} with title "x-scout: посты"'], capture_output=True)


def article_done(today):
    """One article a day: an early run (the owner travels) must not be followed by a second one at 20:00."""
    day = datetime.combine(today, datetime.min.time()).astimezone(timezone.utc).isoformat()
    return bool(rows("kind='article' and status in ('published','draft') and created_at >= ?", day))


def run(send, limit=6, article=True, posts=True, refresh=True, draft=False):
    global DRY
    DRY = not send
    init()
    now = datetime.now()
    run_dir = RUNS / now.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    if refresh:
        from . import pipeline
        try:
            log(f"own stats: {asyncio.run(own_stats.refresh((pipeline.load_settings().get('own_handle') or 'sentimentGod').lstrip('@')))}")
        except Exception as e:  # noqa: BLE001  old numbers are fine
            log(f"own stats failed, going on with the old ones: {e!r}"[:300])
    slots = free_slots(now, limit) if posts else []
    log("free slots: " + (", ".join(f"{s:%d.%m %H:%M}" for s in slots) or "none"))
    DEADLINE[0] = time.time() + 2 * 3600  # done before the 23:00 replies
    passed, dead, art, why, errors = [], [], None, "не просили", []
    if article and send and not draft and article_done(now.date()):
        article, why = False, "сегодня статья уже была"
        log("article: one is already out today, skipped")
    try:
        art, why = make_article(now.date(), run_dir) if article else (None, why)
    except Exception as e:  # noqa: BLE001
        why = f"ошибка: {e!r}"[:300]
        errors.append(f"статья {why}")
        log(traceback.format_exc())
    try:  # no theme of the day since 2026-12-26: one project gave leftovers (9 of 13 events died on the hook). The article only must not repeat.
        passed, dead = make_posts(len(slots), now.date(), run_dir, avoid=art) if slots else ([], [])
    except Exception as e:  # noqa: BLE001
        errors.append(f"посты: {e!r}"[:300])
        log(traceback.format_exc())
    chosen, spare = passed[:len(slots)], passed[len(slots):]
    for it in dead:
        put("post", "killed", it["title"], it["text"], it["data"], it["dead"], id=it["id"])
    for it in spare:
        it["id"] = put("post", "stock", it["title"], it["text"], it["data"], id=it["id"])
    if send and chosen:
        chosen = schedule(chosen, slots, run_dir)
    else:
        for it, s in zip(chosen, slots):
            it["slot"] = s
            put("post", "stock", it["title"], it["text"], it["data"], id=it["id"])
    if art:
        cover, pics, body = article_media(art, run_dir)
        if send:
            st = x_job("article", title=art["title"], html=to_html(body), cover=media(cover) if cover else None,
                       media=[media(p) for p in pics], publish=not draft, timeout=420)
            art["url"] = (st.get("result") or "").split(" | ")[0] or None
            art["error"] = st.get("error") or (None if draft or "published" in (st.get("result") or "") else "X kept it as a draft")
            if art["error"]:
                errors.append(f"статья не опубликована: {art['error']}")
            log(f"article {st['status']}: {art['title']} {st.get('result') or ''} {st.get('error') or ''}")
            put("article", ("published" if "published" in (st.get("result") or "") else "draft") if st["status"] == "sent" else "error", art["title"], art["text"], art["data"], art["error"] or "",
                url=art["url"], id=art["id"])
        else:
            put("article", "stock", art["title"], art["text"], art["data"], id=art["id"])
    report(run_dir, now, chosen, spare, dead, art, why, send)
    ok = sum(1 for it in chosen if it.get("ok"))
    art_st = "нет" if not art or art.get("error") or not art.get("url") else "опубликована" if "/status/" in art["url"] or "/article/" in art["url"] else "черновик в X"
    text = f"Запланировано {ok} из {len(slots)}. Статья: {art_st}."
    log(text + (" Ошибки: " + "; ".join(errors) if errors else ""))
    log(f"report: {run_dir / 'report.md'}")
    if send:
        notify(text)
        auto.sync_data(f"content: {run_dir.name}")
    return 1 if errors else 0


class Lock(list):
    def close(self):
        for f in self:
            f.close()


def lock(wait_min=90, others=None):
    """One job at a time: replies and posts share the scout profile and the extension. After a sleep launchd may start both.
    "chrome_locks" in content.json: lock files of other jobs that drive the same Chrome; the tab being typed into must stay active."""
    held = Lock()
    others = _conf.get("chrome_locks", []) if others is None else others
    for path in [auto.AUTO / ".lock", *map(Path, others)]:
        if not path.parent.exists():
            log(f"no such folder, this lock is skipped: {path}")
            continue
        f = open(path, "a")
        for i in range(wait_min * 6):
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if i == 0:
                    log(f"another job is using Chrome, waiting: {path}")
                time.sleep(10)
        else:
            held.close()
            raise SystemExit(f"another job held the lock for too long: {path}")
        held.append(f)
    return held


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--limit", type=int, default=6)
    ap.add_argument("--no-article", action="store_true")
    ap.add_argument("--no-posts", action="store_true")
    ap.add_argument("--article-draft", action="store_true", help="leave the article as a draft in X, the owner publishes it")
    ap.add_argument("--no-refresh", action="store_true")
    a = ap.parse_args(argv)
    for f in (auto.PAUSED, PAUSED_POSTS):
        if a.send and f.exists():  # a dry run sends nothing, so the pause does not stop it
            log(f"paused, nothing done: {f.name}: {f.read_text().strip()}")
            return 0
    if not _conf.get("private"):
        log(f"{CONF} is missing or has no private words, nothing done")
        return 1
    if a.send and not auto.is_send_host():
        log("this mac is not the send host, nothing done")
        return 0
    held = lock()
    try:
        return run(a.send, a.limit, not a.no_article, not a.no_posts, not a.no_refresh, a.article_draft)
    finally:
        held.close()


if __name__ == "__main__":
    sys.exit(main())
