import re
from datetime import datetime

from x_scout import auto, content, visual


def test_numbers_match_across_formats():
    src = "медианы 484k и 1,7k; 27 → ~60; 1 837 показов; 19%"
    assert content.unknown_numbers("484,000 and 1,700 and 27 and 1,837 and 19%", src) == []
    assert content.unknown_numbers("It took 48 hours", src) == ["48"]
    assert content.unknown_numbers("3 small apps", src) == []


def test_lint(monkeypatch):
    monkeypatch.setattr(content, "PRIVATE", re.compile("acme corp", re.I))
    assert content.lint("My game has 0 ratings.") is None
    for bad in ("", "x" * 701, "see https://a.b", "hi @bob", "a — b", "привет", "at Acme Corp we", "took [уточнить] days"):
        assert content.lint(bad), bad


def test_slots_and_labels(monkeypatch):
    monkeypatch.setattr(content, "rows", lambda *a: [{"slot": "2026-12-23T16:00:00"}])
    s = content.free_slots(datetime(2026, 12, 23, 20, 0))
    assert [f"{x:%d %H}" for x in s] == ["23 22", "24 11", "24 14", "24 16", "24 18", "24 20"]
    assert len({x.hour for x in s}) == 6
    assert content.when(datetime(2026, 12, 24, 0)) == {"day": "Thursday, December 24, 2026", "time": "12:00 AM", "chip": "Thu, Dec 24, 2026 at 12:00 AM"}
    assert content.when(datetime(2026, 12, 24, 12))["time"] == "12:00 PM" and content.when(s[0])["time"] == "10:00 PM"


def test_html_and_edits():
    h = content.to_html("One **b** <x>\n\n## Head\n- a\n- c\n\n```\ngit pull\n```\n[[IMG1]]")
    assert h == "<p>One <b>b</b> &lt;x&gt;</p><h2>Head</h2><ul><li>a</li><li>c</li></ul><pre><code>git pull</code></pre><p>[[IMG1]]</p>"
    assert content.apply_edits("aa b b c", [{"find": "aa", "replace": "x"}, {"find": "b", "replace": "y"}]) == ("x b b c", 1)


def test_critic_verdicts_decide_what_is_sent(monkeypatch, tmp_path):
    cands = [{"text": "post 7", "author": {"handle": "a", "followers": 1, "verified": False}, "age_min": 5, "views": 10, "likes": 0,
              "replies": 0, "topic": "t", "media": []}] * 4
    picks = [{"n": i, "a": f"a{'x' * i}", "b": "b"} for i in (1, 2, 3, 4)]
    v = {i: {"verdict": "SEND A", "reason": ""} for i in (1, 2, 3)} | {4: {"verdict": "SKIP: no", "reason": ""}}
    monkeypatch.setattr(auto, "recent_lines", lambda: "")
    monkeypatch.setattr(auto, "learned_block", lambda: "")
    monkeypatch.setattr(auto, "claude", lambda *a, **k: "1 | KEEP | ok\n2 | EDIT: better line 7 | soft\n")
    out = auto.critic(cands, picks, v, tmp_path)
    assert [auto.final_text(k, out[k["n"]]) for k in picks] == ["ax", "better line 7", None, None]  # 3: no answer = not sent
    assert auto.bad_reply("won 9 times", cands[0]) and auto.bad_reply("a — b", cands[0])


def test_visual_specs():
    assert visual.js({"type": "bars", "title": "t", "rows": [{"label": "a", "value": 1}, {"label": "b", "value": 0}]})
    assert visual.js({"type": "cover", "line1": "x" * 40}) is None and visual.js({"type": "photo"}) is None and visual.js(None) is None


def test_dates_and_code_are_not_false_alarms():
    assert content.unknown_numbers("On October 27 and December 21", "27.10 добавлено, хук 21.12") == []
    art = "Text.\n\n```\ngrep '@x' # comment https://a\n```\n"
    assert content.lint(art, 9000) is None and content.lint("see @x", 9000)


def test_lock_waits_for_the_other_chrome_job(tmp_path, monkeypatch):
    import fcntl

    import pytest
    monkeypatch.setattr(content.auto, "AUTO", tmp_path)
    monkeypatch.setattr(content.time, "sleep", lambda s: None)
    other = tmp_path / "other"
    f = open(other, "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    with pytest.raises(SystemExit):
        content.lock(1, [str(other)])
    f.close()
    held = content.lock(1, [str(other), str(tmp_path / "no-such-dir" / "lock")])
    assert len(held) == 2
    held.close()
    content.lock(1, [str(other)]).close()


def test_publish_reaches_the_extension():
    """2026-12-24: type_next dropped the flag and the article stayed a draft."""
    from x_scout import app
    app.own_job({"id": "own-article-test", "job": "article", "title": "t", "html": "h", "publish": True})
    assert app.type_next("own-article-test")["publish"] is True
    app.typer.pending.pop("own-article-test")
    app.typer.to_open.clear()


def test_flat_hooks_do_not_go_out(monkeypatch, tmp_path):
    ans = {"items": [{"id": "a/v0", "stop": 2}, {"id": "a/v1", "stop": 5}, {"id": "b/v0", "stop": 3}], "best": {"a": "a/v1"}}
    monkeypatch.setattr(content, "ask", lambda *a: ans)
    items = [{"key": "a", "text": "x", "versions": ["x", "y"], "data": {}}, {"key": "b", "text": "z", "data": {}}, {"key": "c", "text": "q", "data": {}}]
    kept, dropped = content.judge_hooks(items, tmp_path, "t")
    assert [(i["key"], i["text"]) for i in kept] == [("a", "y")] and [i["key"] for i in dropped] == ["b", "c"]  # no answer = flat


def test_claude_outage_is_waited_out(monkeypatch):
    calls = []

    def claude(*a, **k):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("payment past due")
        return "ok"
    monkeypatch.setattr(content.auto, "claude", claude)
    monkeypatch.setattr(content.time, "sleep", lambda s: None)
    monkeypatch.setattr(content, "DEADLINE", [content.time.time() + 9e3])
    assert content.call("p", "s") == "ok" and len(calls) == 3


def test_critic_low_value_is_killed_in_code(monkeypatch, tmp_path):
    items = [{"key": "a", "text": "A post.", "data": {}}, {"key": "b", "text": "B post.", "data": {}}]
    good = {"hook": 4, "human": 4, "value": 4, "simple": 4, "send": 4, "follow": 4, "true": 5, "fresh": 5}
    monkeypatch.setattr(content, "ask", lambda *a, **k: {"items": [
        {"id": "a", "scores": {**good, "edge": 2}, "verdict": "PASS"},
        {"id": "b", "scores": good, "verdict": "PASS"}], "ranking": ["a", "b"]})
    live, _, killed = content.critic_posts(items, "", tmp_path, "t")
    assert [it["key"] for it in live] == ["b"] and [it["key"] for it in killed] == ["a"]


def test_a_range_shares_its_unit():
    assert content.unknown_numbers("around 1,100 to 1,300", "застыли на 1,1–1,3 тыс. (стартовая порция)") == []
    assert content.unknown_numbers("around 1,500", "застыли на 1,1–1,3 тыс.") == ["1500"]


def test_missing_posts_are_filled_with_checked_last_versions(monkeypatch, tmp_path):
    def it(n, dead, stop):
        return {"key": n, "id": None, "title": n, "text": n, "dead": dead, "data": {"hook": {"stop": stop}, "facts": []}}
    dead = [it("weak", "hook 2 of 5: meh", 2), it("good", "critic: a bit soft", 4), it("lie", "critic: an invented scene", 5), it("bad fact", "numbers not in the notes: ['7']", 5)]
    monkeypatch.setattr(content, "fact_check", lambda items, *a, **k: items)
    passed, left = content.fill_posts(2, [it("ok", None, 5)], dead, None, "", tmp_path)
    assert [p["title"] for p in passed] == ["ok", "good"] and "soft" in passed[1]["data"]["filled"]
    assert [d["title"] for d in left] == ["weak", "lie", "bad fact"]


def test_one_article_a_day(monkeypatch):
    seen = []
    monkeypatch.setattr(content, "rows", lambda *a: seen.append(a) or [{"id": 1}])
    assert content.article_done(datetime(2026, 12, 30).date()) and seen[0][1].startswith("2026-12-30T00:00")
