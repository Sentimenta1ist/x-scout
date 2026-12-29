"""Our own replies and posts with fresh views, read from the scout account (read only), and LEARNED: a short block of numbers
that goes to the writers and critics. Runs once a day on its own timer (com.xscout.stats, 19:30), or by hand:

    uv run python -m x_scout.own_stats            # collect + rewrite data/prompts/learned.md
    uv run python -m x_scout.own_stats --no-fetch # only rewrite learned.md from the table
    uv run python -m x_scout.own_stats --job      # what the timer runs
"""
import argparse
import asyncio
import html
import re
from datetime import datetime, timedelta, timezone
from statistics import median

from . import auto, config, db

SCHEMA = """
create table if not exists own_posts (
  id text primary key, kind text, created_at text, text text, url text,
  views integer, likes integer, replies integer, reposts integer, seen_at text
);
"""
SETTLED_H = 6  # younger ones are still collecting views and would look like failures
LEARNED = config.DATA / "prompts" / "learned.md"


def init():
    auto.init_db()
    with db.conn() as c:
        c.executescript(SCHEMA)


def strip_mentions(t):
    return re.sub(r"^(@\w+\s+)+", "", html.unescape(t or "")).strip()


async def fetch_search(handle, days=4):
    """Two searches, last few days. X's search lags hours behind for a small account: only a fallback for the profile read."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    topics = {"own_replies": (f"from:{handle} filter:replies since:{since}", "live"),
              "own_posts": (f"from:{handle} -filter:replies since:{since}", "live")}
    got = await auto.search(list(topics), scrolls=(4, 5), pause=(15, 30), queries=topics)
    return [{**p, "kind": "reply" if p["topic"].startswith("own_replies") else "post"}
            for p in got if p["author"]["handle"].lower() == handle.lower()]


async def fetch_profile(handle, days=4):
    """The profile's posts and replies tabs: everything that is out, minutes after it went out (2026-12-26: the 22:00 and
    00:00 posts and the article were on the profile, not in search)."""
    from . import browser
    sink = {"profile": None, "posts": [], "accounts": {}, "retweets": 0, "responses": []}
    await browser.scrape_profile(handle, sink, max_posts=40, max_days=days, max_replies=80, log=auto.log)
    edge = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    out = {}
    for p in sink["posts"]:
        if p.get("created_at") and p["created_at"] >= edge and not p.get("self_reply"):
            out[p["id"]] = {**p, "kind": "reply" if p.get("type") == "reply" else "post"}
    if not out:
        raise RuntimeError(f"profile read, but no posts of the last {days} days in it: page format changed?")
    return list(out.values())


async def fetch(handle, days=4):
    """Profile first; search adds what the profile scroll did not reach. One failing still leaves the other. → (posts, problems)"""
    got, errs = {}, []
    for name, f in (("search", fetch_search), ("profile", fetch_profile)):  # profile last: its numbers win
        try:
            for p in await f(handle, days):
                got[p["id"]] = p
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {e!r}"[:200])
            auto.log(f"own stats, source failed: {errs[-1]}")
    if errs and not got:
        raise RuntimeError("; ".join(errs))
    return list(got.values()), errs


def save(posts):
    with db.conn() as c:
        c.executemany(
            "insert or replace into own_posts (id, kind, created_at, text, url, views, likes, replies, reposts, seen_at) "
            "values (?,?,?,?,?,?,?,?,?,?)",
            [(p["id"], p.get("kind") or ("reply" if p["topic"].startswith("own_replies") else "post"), p["created_at"], strip_mentions(p["text"]),
              p["url"], p["views"], p["likes"], p["replies"], p["reposts"], p.get("seen_at") or db.now_iso()) for p in posts])


def used_technique(mode, verdict):
    parts, v = [x.strip() for x in (mode or "?").split("/")], (verdict or "").upper()
    return "REWRITTEN BY EDITOR" if v.startswith("REWRITE") else parts[0] if v.startswith("SEND A") else parts[-1]


def joined(now=None):
    """Sent auto replies with the post they answered and their views. → [dict], settled ones only."""
    edge = ((now or datetime.now(timezone.utc)) - timedelta(hours=SETTLED_H)).isoformat()
    with db.conn() as c:
        own = {r["text"].lower(): dict(r) for r in c.execute(
            "select * from own_posts where kind='reply' and views is not null and created_at < ?", (edge,))}
        rows = c.execute("""select a.author, a.mode, a.verdict, a.final_text, a.sent_at, l.topic, l.text ptext, l.media,
                            l.views pviews, l.replies preplies, l.followers from auto_replies a
                            left join scoring_log l on l.run_id=a.run_id and l.post_id=a.post_id where a.status='sent'""").fetchall()
    out = []
    for r in rows:
        o = own.get((r["final_text"] or "").strip().lower())
        if o:
            out.append({**dict(r), "views": o["views"], "likes": o["likes"], "technique": used_technique(r["mode"], r["verdict"]),
                        "crowd": (r["preplies"] or 0) / max(r["pviews"] or 0, 5000) * 1e4 if r["pviews"] else None})
    return out


def _table(rows, key):
    groups = {}
    for r in rows:
        k = key(r)
        if k is not None:
            groups.setdefault(k, []).append(r["views"])
    return sorted(((k, len(v), median(v)) for k, v in groups.items() if len(v) >= 3), key=lambda x: -x[2])


def learned_text(rows, posts, today):
    line = lambda r: f"- {r['views']} views / {r['likes']} likes · under @{r['author']} \"{(r['ptext'] or '')[:90].strip()}\" → {r['final_text']}"
    one = lambda s: re.sub(r"\s+", " ", s)
    out = [f"LEARNED (this account's own numbers, measured {today}; a lean, not a law: small samples, the target post matters most)"]
    if rows:
        by = sorted(rows, key=lambda r: -r["views"])
        out.append(f"Auto replies: {len(rows)}, median {median(r['views'] for r in rows):.0f} views.")
        out.append("By technique (n, median): " + "; ".join(f"{k} ({n}, {m:.0f})" for k, n, m in _table(rows, lambda r: r["technique"])))
        crowd = lambda r: None if r["crowd"] is None else "under 6 replies per 10k views" if r["crowd"] < 6 else "6 and more"
        out.append("By crowd in the thread: " + "; ".join(f"{k} ({n}, {m:.0f})" for k, n, m in _table(rows, crowd)))
        out.append("Best replies:\n" + "\n".join(one(line(r)) for r in by[:10]))
        out.append("Worst replies:\n" + "\n".join(one(line(r)) for r in by[-10:]))
    if posts:
        out.append("Own posts, newest first:\n" + "\n".join(
            f"- {p['created_at'][:10]} · {p['views']} views / {p['likes']} likes · {one(p['text'])[:160]}" for p in posts))
    return "\n".join(out) + "\n"


def write_learned():
    now = datetime.now(timezone.utc)
    edge = (now - timedelta(hours=SETTLED_H)).isoformat()
    with db.conn() as c:
        posts = [dict(r) for r in c.execute("select * from own_posts where kind='post' and created_at < ? order by created_at desc limit 15", (edge,))]
    rows = joined(now)
    LEARNED.write_text(learned_text(rows, posts, f"{now:%Y-%m-%d}"))
    return len(rows), len(posts)


def learned():
    return LEARNED.read_text() if LEARNED.exists() else ""


async def refresh(handle, days=4):
    init()
    posts, errs = await fetch(handle, days)
    save(posts)
    return len(posts), *write_learned(), errs


def job(handle, days):
    """The daily timer (com.xscout.stats, 19:30, before the posts at 20:00): pause, send host and the shared Chrome lock apply."""
    from . import content
    stamp = lambda m: print(f"[{datetime.now():%H:%M:%S}] {m}", flush=True)
    if auto.PAUSED.exists():
        return stamp(f"paused, nothing done: {auto.PAUSED.read_text().strip()}")
    if not auto.is_send_host():
        return stamp("this mac is not the send host, nothing done")
    held = content.lock()
    try:
        *counts, errs = asyncio.run(refresh(handle, days))
        stamp(f"own stats: {counts}")
        auto.sync_data("own stats")
        if errs:  # the other source gave numbers and they are saved, but the run must not look healthy
            raise RuntimeError("; ".join(errs))
    except Exception as e:  # noqa: BLE001
        stamp(f"own stats failed: {e!r}"[:400])
        raise SystemExit(1)
    finally:
        held.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--job", action="store_true", help="the daily timer: respects pause, send host and the Chrome lock")
    ap.add_argument("--days", type=int, default=4)
    a = ap.parse_args()
    init()
    from . import pipeline
    handle = (pipeline.load_settings().get("own_handle") or "sentimentGod").lstrip("@")
    if a.no_fetch:
        print(write_learned())
    elif a.job:
        job(handle, a.days)
    else:
        print(asyncio.run(refresh(handle, a.days)))
