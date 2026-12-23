from x_scout import auto


def _c(h):
    return {"author": {"handle": h}}


def test_redo_rewrites_rejected_and_keeps_approved(monkeypatch, tmp_path):
    cands = [_c("a"), _c("b"), _c("c")]
    picks = [{"n": 1, "a": "a1", "b": "b1"}, {"n": 2, "a": "a2", "b": "b2"}]
    verdicts = {1: {"verdict": "SEND A", "reason": ""}, 2: {"verdict": "SKIP", "reason": "stock line"}}
    seen = {}

    def fake1(cands_, n, run_dir, feedback="", tag=""):
        seen["feedback"], seen["n"] = feedback, n
        return [{"n": 1, "a": "dup", "b": "dup"}, {"n": 2, "a": "new a", "b": "new b"}]

    monkeypatch.setattr(auto, "agent1", fake1)
    monkeypatch.setattr(auto, "agent2", lambda c, p, d, tag="": ({2: {"verdict": "SEND B", "reason": ""}}, None))
    monkeypatch.setattr(auto, "critic", lambda c, p, v, d, tag="": v)
    monkeypatch.setattr(auto, "log", lambda m: None)
    picks2, v2, redone = auto.redo_rejected(cands, picks, verdicts, tmp_path)
    assert seen["n"] == 1 and "stock line" in seen["feedback"] and "Do not pick #1" in seen["feedback"]
    assert [k["n"] for k in picks2] == [1, 2] and redone == 1
    assert [auto.final_text(k, v2[k["n"]]) for k in picks2] == ["a1", "new b"]


def test_redo_stops_after_rounds(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(auto, "agent1", lambda *a, **k: calls.append(1) or [{"n": 1, "a": "x", "b": "y"}])
    monkeypatch.setattr(auto, "agent2", lambda *a, **k: ({1: {"verdict": "SKIP", "reason": "meh"}}, None))
    monkeypatch.setattr(auto, "critic", lambda c, p, v, d, tag="": v)
    monkeypatch.setattr(auto, "log", lambda m: None)
    picks, v, _ = auto.redo_rejected([_c("a")], [{"n": 1, "a": "x", "b": "y"}], {1: {"verdict": "SKIP"}}, tmp_path)
    assert len(calls) == auto.REDO_ROUNDS and auto.final_text(picks[0], v[1]) is None
