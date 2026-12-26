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
    s = content.free_slots(datetime(2026, 12, 23, 11, 50))
    assert [f"{x:%d %H}" for x in s] == ["23 22", "24 16"]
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
        {"id": "a", "scores": {**good, "value": 2}, "verdict": "PASS"},
        {"id": "b", "scores": good, "verdict": "PASS"}], "ranking": ["a", "b"]})
    live, _, killed = content.critic_posts(items, "", tmp_path, "t")
    assert [it["key"] for it in live] == ["b"] and [it["key"] for it in killed] == ["a"]
