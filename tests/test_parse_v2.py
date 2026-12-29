import json

from x_scout import parse_v2

TWEET = {
    "__typename": "Tweet", "rest_id": "100",
    "core": {"user_results": {"result": {"core": {"screen_name": "demo_dev", "name": "Demo"},
                                         "relationship_counts": {"followers": 1200, "following": 300},
                                         "verification": {"is_blue_verified": True}}}},
    "details": {"full_text": "shipping a game in a weekend", "created_at_ms": 1_700_000_000_000},
    "counts": {"favorite_count": 50, "reply_count": 4, "retweet_count": 3, "quote_count": 1, "bookmark_count": 2},
    "views": {"count": "9000"}, "legacy": {"lang": "en"},
    "media_entities2": [{"type": "video", "media_url_https": "https://pbs.twimg.com/thumb.jpg",
                         "video_info": {"duration_millis": 12000, "variants": [
                             {"content_type": "video/mp4", "bitrate": 900, "url": "hi.mp4"},
                             {"content_type": "video/mp4", "bitrate": 300, "url": "lo.mp4"}]}}],
}
PAYLOAD = {"data": {"search_by_raw_query": {"search_timeline": {"timeline": {"instructions": [
    {"__typename": "TimelineAddEntries", "entries": [{"entry_id": "t-100", "content": {"content": {"tweet_results": {"result": TWEET}}}}]}
]}}}}}


def test_posts_new_format():
    [p] = parse_v2.posts(PAYLOAD)
    assert p["id"] == "100" and p["author"] == {"handle": "demo_dev", "name": "Demo", "followers": 1200, "following": 300, "verified": True}
    assert (p["views"], p["likes"], p["replies"], p["bookmarks"]) == (9000, 50, 4, 2)
    assert p["media"][0]["mp4"] == "lo.mp4" and p["media"][0]["duration_s"] == 12.0
    assert p["url"] == "https://x.com/demo_dev/status/100"


def test_ssr_payload_from_html():
    js = json.dumps(json.dumps(PAYLOAD))[1:-1]  # JSON text as the body of a JS string literal
    html = f'<script>($R=>$R[29].next($R[30]={{kind:1}},result:$R[31]={{kind:0,value:"{js}"}}))</script>'
    [pl] = parse_v2.ssr_payloads(html)
    assert parse_v2.posts(pl)[0]["id"] == "100"


def test_posts_item_content_key():
    """2026-12-15: X renamed the entry key content → itemContent."""
    payload = {"data": {"search_by_raw_query": {"search_timeline": {"timeline": {"instructions": [
        {"entries": [
            {"entry_id": "t-100", "content": {"itemContent": {"tweet_results": {"result": TWEET}}}},
            {"entry_id": "m-1", "content": {"items": [{"item": {"itemContent": {"tweet_results": {"result": {**TWEET, "rest_id": "101"}}}}}]}},
        ]}
    ]}}}}}
    assert [p["id"] for p in parse_v2.posts(payload)] == ["100", "101"]


def test_ssr_payload_plain_json():
    """2026-12-29: X embeds the result as a JSON object instead of a JS string."""
    html = '<script>{"result":' + json.dumps(
        {"kind": 0, "value": PAYLOAD}, separators=(",", ":")) + ',"other":{"kind":0,"value":{"data":{}}}}</script>'
    [pl] = parse_v2.ssr_payloads(html)
    assert parse_v2.posts(pl)[0]["id"] == "100"
