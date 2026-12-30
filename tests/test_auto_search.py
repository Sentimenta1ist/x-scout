import asyncio

import pytest
from playwright.async_api import Error, TimeoutError

from x_scout import auto
from x_scout.browser import needs_check


def run(monkeypatch, results):
    calls = []

    async def search(topics, pause=None):
        calls.append(1)
        r = results[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(auto, "search", search)
    return calls, lambda: asyncio.run(auto.search_patient(["ai"], (0, 0), waits=((0, 0), (0, 0))))


def test_network_error_is_tried_again(monkeypatch):
    calls, go = run(monkeypatch, [TimeoutError("Timeout 30000ms"), Error("net::ERR_INTERNET_DISCONNECTED"), ["post"]])
    assert go() == ["post"] and len(calls) == 3


def test_gives_up_after_three(monkeypatch):
    calls, go = run(monkeypatch, [TimeoutError("t")] * 3)
    with pytest.raises(TimeoutError):
        go()
    assert len(calls) == 3


def test_account_check_is_not_retried(monkeypatch):
    calls, go = run(monkeypatch, [auto.NeedCheck("check")])
    with pytest.raises(auto.NeedCheck):
        go()
    assert len(calls) == 1


def test_needs_check():
    assert needs_check("https://x.com/account/access") and needs_check("https://x.com/home", 403)
    assert not needs_check("https://x.com/home", 200) and not needs_check("https://x.com/search?q=/account/access", 200)
