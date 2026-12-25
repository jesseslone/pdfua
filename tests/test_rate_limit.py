"""Paid endpoints answer 429 when calls come too fast: wait as asked, and do not fail the page."""
import email.message
import io
import urllib.error

import pytest

from pdfua import run_vlm

OK = {"choices": [{"message": {"content": "ok"}}]}


def _err(code, after=None, body=b"{}"):
    h = email.message.Message()
    if after:
        h["Retry-After"] = after
    return urllib.error.HTTPError("http://x", code, "no", h, io.BytesIO(body))


def _set(monkeypatch, answers):
    waits = []

    def post(body):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(run_vlm, "_BASE", "http://x/v1")
    monkeypatch.setattr(run_vlm, "MODEL", "m")
    monkeypatch.setattr(run_vlm, "_post", post)
    monkeypatch.setattr(run_vlm.time, "sleep", waits.append)
    return waits


def test_waits_as_long_as_asked_and_longer_than_the_usual_retries(monkeypatch):
    waits = _set(monkeypatch, [_err(429, "7") for _ in range(6)] + [OK])
    assert run_vlm._call("x")[0] == "ok"
    assert len(waits) == 6 and all(7 <= w <= 8.75 for w in waits)


def test_backs_off_when_no_time_is_given(monkeypatch):
    waits = _set(monkeypatch, [_err(429), _err(429), _err(503), OK])
    assert run_vlm._call("x")[0] == "ok"
    assert 5 <= waits[0] <= 6.25 and 10 <= waits[1] <= 12.5 and 5 <= waits[2] <= 6.25


def test_does_not_wait_for_what_waiting_cannot_fix(monkeypatch):
    assert _set(monkeypatch, [_err(429, "86400")]) == []
    with pytest.raises(urllib.error.HTTPError):
        run_vlm._call("x")
    _set(monkeypatch, [_err(429, body=b'{"error":{"code":"insufficient_quota"}}')])
    with pytest.raises(RuntimeError, match="credit"):
        run_vlm._call("x")
    _set(monkeypatch, [_err(401)])
    with pytest.raises(urllib.error.HTTPError):
        run_vlm._call("x")
