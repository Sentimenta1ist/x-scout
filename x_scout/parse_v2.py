"""X's 2026-12 search format: the first page of results comes inside the search page's HTML (server rendered,
`result:{kind:0,value:"<json>"}` in a script tag), later pages come as `SearchByRawQuery` GraphQL responses.
Posts there carry `details`, `counts`, `relationship_counts` and `media_entities2` instead of `legacy.*`.
→ flat post dicts in the same shape as parse.tweet_from_result, plus followers and media urls for the auto run.
"""
import json
import re
from datetime import datetime, timezone

_SSR_VALUE = re.compile(r'kind:0,value:"')
_SSR_OBJECT = re.compile(r'"kind":0,"value":(?=\{)')  # since 2026-12-29: plain JSON object, not a JS string


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _get(d, *path):
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _js_string(s, start):
    """Read a double-quoted JS string literal whose body starts at s[start]. → (decoded, end index)."""
    i, n = start, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            break
        i += 1
    raw = s[start:i]
    # JS escapes are a superset of JSON's: \x.. and \' are the ones JSON lacks
    raw = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: "\\u00" + m.group(1), raw).replace("\\'", "'")
    return json.loads('"' + raw + '"'), i


def ssr_payloads(html, needle="search_by_raw_query"):
    """Relay results embedded in a server-rendered X page that contain `needle`. → [dict]"""
    out = []
    for m in _SSR_VALUE.finditer(html):
        head = html[m.end():m.end() + 400]
        if needle not in head:
            continue
        try:
            text, _ = _js_string(html, m.end())
            out.append(json.loads(text))
        except (ValueError, json.JSONDecodeError):
            continue
    for m in _SSR_OBJECT.finditer(html):
        if needle not in html[m.end():m.end() + 400]:
            continue
        try:
            out.append(json.JSONDecoder().raw_decode(html, m.end())[0])
        except ValueError:
            continue
    return out


def _unwrap(r):
    if isinstance(r, dict) and r.get("__typename") == "TweetWithVisibilityResults":
        return r.get("tweet") or {}
    return r or {}


def _user(u):
    u = _unwrap(u)
    return {
        "handle": _get(u, "core", "screen_name") or _get(u, "legacy", "screen_name") or "",
        "name": _get(u, "core", "name") or _get(u, "legacy", "name") or "",
        "followers": _int(_get(u, "relationship_counts", "followers")) or _int(_get(u, "legacy", "followers_count")) or 0,
        "following": _int(_get(u, "relationship_counts", "following")) or _int(_get(u, "legacy", "friends_count")) or 0,
        "verified": bool(_get(u, "verification", "is_blue_verified") or u.get("is_blue_verified")),
    }


def _media(t):
    out = []
    for m in t.get("media_entities2") or _get(t, "legacy", "extended_entities", "media") or []:
        kind = m.get("type")
        item = {"type": kind, "thumb": m.get("media_url_https")}
        if kind in ("video", "animated_gif"):
            mp4 = [v for v in _get(m, "video_info", "variants") or [] if v.get("content_type") == "video/mp4"]
            if mp4:
                item["mp4"] = min(mp4, key=lambda v: v.get("bitrate") or 0)["url"]  # lowest bitrate is enough for frames
            item["duration_s"] = round((_get(m, "video_info", "duration_millis") or 0) / 1000, 1)
        out.append(item)
    return out


def tweet(result, now=None):
    t = _unwrap(result)
    if t.get("__typename") not in (None, "Tweet") or not t.get("rest_id"):
        return None
    if _get(t, "legacy", "retweeted_status_result"):
        return tweet(_get(t, "legacy", "retweeted_status_result", "result"), now)
    details, counts = t.get("details") or {}, t.get("counts") or {}
    legacy = t.get("legacy") or {}
    ms = details.get("created_at_ms")
    created = datetime.fromtimestamp(ms / 1000, timezone.utc) if ms else None
    now = now or datetime.now(timezone.utc)
    user = _user(_get(t, "core", "user_results", "result"))
    text = _get(t, "note_tweet", "note_tweet_results", "result", "text") or details.get("full_text") or legacy.get("full_text") or ""
    q = _unwrap(_get(t, "quoted_tweet_results", "result"))
    quoted = None
    if q.get("rest_id"):
        qu = _user(_get(q, "core", "user_results", "result"))
        qt = _get(q, "note_tweet", "note_tweet_results", "result", "text") or _get(q, "details", "full_text") or ""
        quoted = f"@{qu['handle']}: {qt}"
    tid = t["rest_id"]
    return {
        "id": tid,
        "url": f"https://x.com/{user['handle'] or 'i'}/status/{tid}",
        "text": text,
        "lang": legacy.get("lang"),
        "created_at": created.isoformat() if created else None,
        "age_min": round((now - created).total_seconds() / 60, 1) if created else None,
        "author": user,
        "views": _int(_get(t, "views", "count")),
        "likes": _int(counts.get("favorite_count")) or 0,
        "replies": _int(counts.get("reply_count")) or 0,
        "reposts": _int(counts.get("retweet_count")) or 0,
        "quotes": _int(counts.get("quote_count")) or 0,
        "bookmarks": _int(counts.get("bookmark_count")) or 0,
        "media": _media(t),
        "quoted": quoted,
    }


def posts(payload, now=None):
    """Every post in a search_by_raw_query payload (GraphQL response or SSR result). → [post]"""
    tl = _get(payload, "data", "search_by_raw_query", "search_timeline", "timeline") or {}
    out = []
    for ins in tl.get("instructions") or []:
        entries = list(ins.get("entries") or [])
        if ins.get("entry"):
            entries.append(ins["entry"])
        for e in entries:
            c = e.get("content") or {}
            # X renamed content → itemContent in 2026-12; read both
            items = [c.get("itemContent") or c.get("content")] + [
                _get(i, "item", "itemContent") or _get(i, "item", "content") for i in c.get("items") or []]
            for it in items:
                r = _get(it, "tweet_results", "result")
                if r and (p := tweet(r, now)):
                    out.append(p)
    return out
