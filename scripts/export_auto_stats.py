"""Export auto reply stats from data/x-scout.db for the stats page: runs, replies, topics. Optional: a JSON list of our own
replies with fresh views/likes (scraped from the scout account), matched to sent replies by text.

    uv run python scripts/export_auto_stats.py [own_replies.json]   → data/auto/stats/{runs,replies,topics}.json
"""
import json
import sqlite3
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "x-scout.db"
OUT = ROOT / "data" / "auto" / "stats"
OUT.mkdir(parents=True, exist_ok=True)
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row

own = {}
if len(sys.argv) > 1:
    for p in json.load(open(sys.argv[1])):
        text = p["text"].split(" ", 1)[1] if p["text"].startswith("@") else p["text"]
        own[text.strip().lower()] = p

runs = []
for r in c.execute("select * from auto_runs order by id"):
    s = json.loads(r["stats"] or "{}")
    sent = c.execute("select count(*) from auto_replies where run_id=? and status='sent'", (r["id"],)).fetchone()[0]
    runs.append({"run": r["id"], "started": r["started_at"], "mode": "live" if sent else r["mode"],
                 "posts": s.get("posts", 0), "passed": s.get("fit", 0), "candidates": s.get("candidates", 0),
                 "drafted": c.execute("select count(*) from auto_replies where run_id=?", (r["id"],)).fetchone()[0],
                 "approved": s.get("approved", 0), "sent": sent, "status": r["status"]})

def iso(t):
    """sqlite datetime('now') is 'YYYY-MM-DD HH:MM:SS' in UTC; the rest are ISO with an offset."""
    if t and " " in t and "+" not in t:
        return t.replace(" ", "T") + "Z"
    return t


replies = []
for r in c.execute("""select a.*, l.views pv, l.age_min page, l.topic, l.followers, r.started_at
                      from auto_replies a join auto_runs r on r.id=a.run_id
                      left join scoring_log l on l.run_id=a.run_id and l.post_id=a.post_id order by r.started_at"""):
    o = own.get((r["final_text"] or "").strip().lower()) if r["status"] == "sent" else None
    v = (r["verdict"] or "").split(":")[0].strip().upper()
    replies.append({"run": r["run_id"], "at": iso(r["sent_at"] or r["started_at"]), "author": "@" + r["author"],
                    "followers": r["followers"], "topic": r["topic"], "post": r["url"], "post_views": r["pv"],
                    "post_age_min": round(r["page"] or 0), "technique": r["mode"], "draft_a": r["draft_a"],
                    "draft_b": r["draft_b"], "verdict": v, "reason": (r["reason"] or "").split(" | send error")[0],
                    "reply": r["final_text"], "status": r["status"],
                    "reply_url": o["url"] if o else None, "reply_views": o["views"] if o else None,
                    "reply_likes": o["likes"] if o else None, "reply_age_min": round(o["age_min"]) if o else None})

topics = []
for r in c.execute("""select case when topic like 'trend:%' then 'trends' else topic end t, count(*) n, sum(fit_ok) fit,
                      sum(candidate) cand, sum(picked) picked, group_concat(projected) proj
                      from scoring_log where scoring_version like 'v2%' group by t order by n desc"""):
    proj = [int(x) for x in (r["proj"] or "").split(",") if x]
    topics.append({"topic": r["t"], "posts": r["n"], "passed": r["fit"], "candidates": r["cand"], "picked": r["picked"],
                   "median_projected": int(median(proj)) if proj else None})

for name, rows in (("runs", runs), ("replies", replies), ("topics", topics)):
    (OUT / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    print(name, len(rows))
