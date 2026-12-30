"""A run always sends its number of replies: one more round, then the last versions the critics refused, never an unsafe one."""
from x_scout import auto


def cand(i):
    return {"id": str(i), "text": "post", "url": f"u{i}", "author": {"handle": f"a{i}"}}


def pick(n):
    return {"n": n, "mode": "M", "attached": "", "a": f"joke {'abcdefgh'[n]}", "b": "other"}


def test_last_versions_fill_the_run(monkeypatch, tmp_path):
    monkeypatch.setattr(auto, "agent1", lambda *a, **k: [])
    picks = [pick(1), pick(2), pick(3)]
    verdicts = {1: {"verdict": "SEND A", "reason": ""}, 2: {"verdict": "SKIP: critic KILL: politics", "reason": ""}, 3: {"verdict": "SKIP: weak", "reason": "flat"}}
    picks, verdicts, filled = auto.last_version([cand(i) for i in range(5)], 3, picks, verdicts, tmp_path)
    sent = [k["n"] for k in picks if auto.final_text(k, verdicts[k["n"]])]
    assert sent == [1, 3] and filled == 1 and verdicts[3]["reason"].startswith("добран")


def test_spares_stay_unsent(monkeypatch):
    auto.init_db()
    monkeypatch.setattr(auto, "PAUSED", type("P", (), {"exists": staticmethod(lambda: False)}))
    monkeypatch.setattr(auto, "sent_today", lambda: 0)
    monkeypatch.setattr(auto.time, "sleep", lambda s: None)
    monkeypatch.setattr(auto, "send_one", lambda row: {"status": "sent"})
    rows = [{"post_id": f"t{i}", "url": "u", "text": "x"} for i in range(7)]
    assert auto.send_all("test-run", rows, 20, 5) == 5
