import os
import asyncio
import threading
import webbrowser

import uvicorn
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import db, pipeline, post_analysis, profile_store
from .typer import typer
from .config import PORT, PROFILE_MD, ROOT

STATIC = ROOT / "x_scout" / "static"
app = FastAPI(title="x-scout")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def always_revalidate(request, call_next):
    """Local app with no build step: the browser must never keep an old app.js or style.css after an update."""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache"
    return response


_tasks = set()


def _spawn(coro):
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


def _busy():
    if pipeline.state["running"]:
        raise HTTPException(409, "busy: a run is in progress")


@app.on_event("startup")
async def startup():
    db.init()
    db.mark_stale_runs()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/state")
def get_state():
    return pipeline.state


@app.get("/api/settings")
def get_settings():
    return {**pipeline.load_settings(), "max_topics": pipeline.MAX_TOPICS}


@app.post("/api/settings")
def set_settings(s: dict = Body(...)):
    s.pop("max_topics", None)
    return pipeline.save_settings(s)


@app.get("/api/profile")
def get_profile():
    return {"text": pipeline.load_profile(), "custom": PROFILE_MD.exists()}


@app.post("/api/profile")
def set_profile(body: dict = Body(...)):
    PROFILE_MD.write_text(body.get("text", ""))
    return {"ok": True}


@app.post("/api/run")
async def start_run():
    _busy()
    _spawn(pipeline.run_session(pipeline.load_settings()))
    return {"ok": True}


@app.post("/api/run/finish")
def finish_run():
    if not pipeline.finish_session():
        raise HTTPException(409, "no session is running")
    return {"ok": True}


@app.get("/api/hints")
def hints():
    """What to scroll by hand: search links and big accounts."""
    return pipeline.search_hints(pipeline.load_settings())


@app.post("/api/feed")
def feed_in(body: dict = Body(...)):
    """x-viral-radar sends fresh posts he scrolls past in his own Chrome."""
    return {"ok": True, "kept": pipeline.feed_add(body.get("posts"))}


@app.get("/api/feed")
def feed_state():
    return {"kept": len(pipeline.FEED), "fit": len(pipeline.feed_cands()) if pipeline.FEED else 0}


@app.post("/api/stop")
async def stop_run():
    if not pipeline.stop():
        raise HTTPException(409, "nothing is running")
    return {"ok": True}


@app.post("/api/runs/{run_id}/reanalyze")
async def reanalyze(run_id: int):
    _busy()
    r = db.get_run(run_id)
    if r and r.get("kind") == "day":
        _spawn(pipeline.reanalyze_day(run_id, pipeline.load_settings()))
        return {"ok": True}
    if not r or not r.get("candidates"):
        raise HTTPException(404, "run has no stored candidates")
    _spawn(pipeline.reanalyze(run_id, pipeline.load_settings()))
    return {"ok": True}


@app.post("/api/type")
def type_reply(body: dict = Body(...)):
    """Queue a reply draft for the extension; the page then opens the post in a new tab of the owner's Chrome."""
    item = {k: body.get(k) for k in ("run_id", "id", "url", "key", "stage", "author", "draft", "auto", "open")}
    if not item["id"] or not (item["draft"] or "").strip():
        raise HTTPException(400, "id and draft are required")
    item["draft"] = item["draft"].strip()
    item["url"] = item["url"] or f"https://x.com/i/status/{item['id']}"
    item["own_handle"] = (pipeline.load_settings().get("own_handle") or "").lstrip("@")
    typer.queue(item)
    return {"ok": True, "url": item["url"]}


OWN_URLS = {"schedule": "https://x.com/compose/post/schedule", "list": "https://x.com/compose/post/schedule",
            "article": "https://x.com/compose/articles"}


@app.post("/api/own")
def own_job(body: dict = Body(...)):
    """Queue an own-post job for the extension (content.py). Fields: id, job, draft, when {day, time, chip}, title, html, cover,
    media [{name, b64}], publish (article: press Publish)."""
    if body.get("job") not in OWN_URLS or not str(body.get("id") or "").startswith("own-"):
        raise HTTPException(400, "id own-… and a known job are required")
    if body["job"] == "schedule" and not ((body.get("draft") or "").strip() and body.get("when")):
        raise HTTPException(400, "a scheduled post needs draft and when")
    item = {k: body.get(k) for k in ("id", "job", "draft", "when", "title", "html", "cover", "media", "publish")}
    item.update(url=OWN_URLS[body["job"]], open=True, auto=True,
                own_handle=(pipeline.load_settings().get("own_handle") or "").lstrip("@"))
    typer.queue(item)
    return {"ok": True}


EXT_MANIFESTS = {"typer": ROOT / "extension" / "manifest.json",
                 "radar": ROOT.parent / "x-viral-radar" / "manifest.json"}
EXT_SEEN = {}  # name → {"version", "at"}: what actually runs in Chrome, reported by the extensions


def _disk_version(name):
    import json
    try:
        return json.loads(EXT_MANIFESTS[name].read_text())["version"]
    except Exception:  # noqa: BLE001
        return None


@app.get("/api/ext/{name}")
def ext_check(name: str, v: str = ""):
    """Extensions call this every minute with their version; a different version on disk (after git pull) → they reload."""
    if name not in EXT_MANIFESTS:
        raise HTTPException(404)
    import time
    if v:
        EXT_SEEN[name] = {"version": v, "at": time.time()}
    return {"disk": _disk_version(name)}


@app.get("/api/ext")
def ext_status():
    return {n: {"disk": _disk_version(n), **EXT_SEEN.get(n, {})} for n in EXT_MANIFESTS}


@app.get("/api/type")
def type_state():
    return typer.state


@app.get("/api/type/open")
def type_open():
    """The extension's background asks which post to open (in its own Chrome profile). → {"url": ... or null}"""
    return {"url": typer.next_open()}


@app.get("/api/type/next/{post_id}")
def type_next(post_id: str):
    it = typer.take(post_id)
    if not it:
        raise HTTPException(404, "nothing queued for this post")
    return {"id": it["id"], "draft": it["draft"], "own_handle": it["own_handle"], "auto": bool(it.get("auto")),
            **{k: it[k] for k in ("job", "when", "title", "html", "cover", "media", "publish") if it.get(k)}}


@app.post("/api/type/status")
def type_status(body: dict = Body(...)):
    typer.report(str(body.get("id") or ""), body.get("status"), body.get("typed"), body.get("error"), bool(body.get("alarm")),
                 body.get("result"))
    return {"ok": True}


@app.post("/api/type/sent")
def type_sent(body: dict = Body(...)):
    return {"ok": typer.sent(str(body.get("id") or ""), body.get("text") or "")}


@app.get("/api/sent")
def sent():
    return sorted(db.sent_ids())


@app.get("/api/runs")
def runs():
    return db.list_runs()


@app.get("/api/runs/{run_id}")
def run(run_id: int):
    r = db.get_run(run_id)
    if not r:
        raise HTTPException(404)
    r["has_candidates"] = bool(r.pop("candidates", None)) or r.get("kind") == "day"
    for v in (r.get("stages") or {}).values():  # stored candidates are for Re-analyze, not for the page
        if isinstance(v, dict):
            v.pop("cands", None)
    return r


@app.post("/api/runs/{run_id}/checks")
def set_check(run_id: int, body: dict = Body(...)):
    key = str(body.get("key") or "")[:200]
    if not key:
        raise HTTPException(400, "key is required")
    checks = db.set_check(run_id, key, bool(body.get("done")))
    if checks is None:
        raise HTTPException(404)
    return checks


@app.get("/api/own")
def own_profile():
    """Last analysis of the own account (settings.own_handle), for the weekly checklist item."""
    handle = (pipeline.load_settings().get("own_handle") or "").lstrip("@")
    for h in profile_store.history():
        if h["handle"].lower() == handle.lower():
            return {"handle": h["handle"], "last": h["analyses"][0]["created_at"]}
    return {"handle": handle, "last": None}


def _handle(raw):
    try:
        return profile_store.clean_handle(raw)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/profiles/analyze")
async def analyze_profile(body: dict = Body(...)):
    _busy()
    handle = _handle(body.get("handle"))
    _spawn(pipeline.analyze_profile(handle, pipeline.load_settings()))
    return {"ok": True, "handle": handle}


@app.get("/api/profiles")
def profiles():
    return profile_store.history()


@app.get("/api/profiles/{handle}/analyses/{analysis_id}")
def profile_analysis(handle: str, analysis_id: str):
    handle = _handle(handle)
    try:
        return {**profile_store.load_analysis(handle, analysis_id), "snapshots": profile_store.snapshots(handle)}
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "no such analysis")


@app.get("/api/profiles/{handle}/analyses/{analysis_id}/replies")
def profile_replies(handle: str, analysis_id: str):
    handle = _handle(handle)
    try:
        return pipeline.reply_report_for(handle, profile_store.load_analysis(handle, analysis_id))
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "no such analysis")


@app.post("/api/profiles/{handle}/analytics")
def profile_analytics(handle: str, body: dict = Body(...)):
    """One X Analytics CSV as text (the page reads the file): {name, text}."""
    handle = _handle(handle)
    text = str(body.get("text") or "")
    if len(text) > 5_000_000:
        raise HTTPException(413, "file too large")
    from .reply_report import parse_analytics
    try:
        kind, data = parse_analytics(text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"name": profile_store.save_analytics(handle, body.get("name"), text), "kind": kind, "rows": len(data)}


@app.post("/api/profiles/{handle}/analyses/{analysis_id}/reanalyze")
async def profile_reanalyze(handle: str, analysis_id: str):
    _busy()
    handle = _handle(handle)
    try:
        profile_store.load_analysis(handle, analysis_id)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "no such analysis")
    _spawn(pipeline.reanalyze_profile(handle, analysis_id, pipeline.load_settings()))
    return {"ok": True}


@app.post("/api/posts/analyze")
async def analyze_post(body: dict = Body(...)):
    _busy()
    try:
        ref = post_analysis.parse_ref(body.get("input"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    _spawn(pipeline.analyze_post(ref, pipeline.load_settings()))
    return {"ok": True, "key": ref["key"]}


@app.get("/api/posts")
def posts():
    return post_analysis.history()


@app.get("/api/posts/{key}")
def post_record(key: str):
    try:
        return post_analysis.load(key)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "no such post")


@app.post("/api/posts/{key}/reanalyze")
async def post_reanalyze(key: str):
    _busy()
    try:
        post_analysis.load(key)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "no such post")
    _spawn(pipeline.reanalyze_post(key, pipeline.load_settings()))
    return {"ok": True}


def main():
    url = f"http://127.0.0.1:{PORT}"
    if not os.getenv("X_SCOUT_NO_BROWSER"):  # launchd keeps the server up without opening a tab on every start
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"x-scout on {url}  (Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
