"""Надёжная очередь событий: порядок, перезапуск, отказ (AT-15)."""

import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from recognizer import sink as sink_module
from recognizer.outbox import OutboxSink


class _Backend:
    def __init__(self) -> None:
        self.status = 503
        self.got: list[dict] = []

    def post(self, url, json, headers, timeout):  # noqa: ANN001
        status = 400 if json.get("bad") else self.status
        if status < 300:
            self.got.append(json)
        request = httpx.Request("POST", url)
        return httpx.Response(status, json={"ok": True}, request=request)


@pytest.fixture
def backend(monkeypatch):
    b = _Backend()
    monkeypatch.setattr(sink_module.httpx, "post", b.post)
    return b


@pytest.fixture
def make(tmp_path):
    opened = []

    def _make(retry=0.02):
        s = OutboxSink("http://backend", str(tmp_path / "q" / "outbox.db"), retry)
        opened.append(s)
        return s

    yield _make
    for s in opened:
        s.close()


def _wait(check) -> bool:
    end = time.monotonic() + 5
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_events_survive_restart_in_order_with_same_id(backend, make):
    first = make(retry=60)
    for n in range(5):
        with pytest.raises(RuntimeError, match="в очереди"):
            first.send({"n": n})
    ids = [r[0] for r in first._query("SELECT event_id FROM outbox ORDER BY seq")]
    first.close()

    backend.status = 201
    second = make()
    assert _wait(lambda: second.pending == 0)
    assert [e["n"] for e in backend.got] == [0, 1, 2, 3, 4]
    assert [e["eventId"] for e in backend.got] == ids


def test_answer_is_returned_when_backend_is_up(backend, make):
    backend.status = 201
    s = make()
    assert s.send({"n": 1}) == {"ok": True}
    assert s.pending == 0


def test_rejected_event_is_kept_aside_and_does_not_block(backend, make):
    backend.status = 201
    s = make()
    with pytest.raises(httpx.HTTPStatusError):
        s.send({"bad": True})
    s.send({"n": 2})
    assert (s.pending, s.rejected) == (0, 1)
    assert [e["n"] for e in backend.got] == [2]


def _another_thread_first(s, monkeypatch) -> None:
    """Чужой поток успевает отправить событие между его записью и своей отправкой."""
    original = s._drain

    def drain(*args, **kwargs):  # noqa: ANN002, ANN003
        original()
        return original(*args, **kwargs)

    monkeypatch.setattr(s, "_drain", drain)


def test_answer_is_returned_when_another_thread_sends_first(backend, make, monkeypatch):
    backend.status = 201
    s = make(retry=60)
    _another_thread_first(s, monkeypatch)
    assert s.send({"n": 1}) == {"ok": True}
    assert [e["n"] for e in backend.got] == [1]


def test_rejection_is_raised_when_another_thread_sends_first(
    backend, make, monkeypatch
):
    backend.status = 201
    s = make(retry=60)
    _another_thread_first(s, monkeypatch)
    with pytest.raises(httpx.HTTPStatusError):
        s.send({"bad": True})
    assert (s.pending, s.rejected) == (0, 1)


def test_two_cameras_at_once_both_get_answers(backend, make, monkeypatch):
    backend.status = 201
    fast_post = backend.post

    def slow_post(*args, **kwargs):  # noqa: ANN002, ANN003
        time.sleep(0.05)
        return fast_post(*args, **kwargs)

    monkeypatch.setattr(sink_module.httpx, "post", slow_post)
    s = make(retry=60)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda n: s.send({"n": n}), range(8)))
    assert answers == [{"ok": True}] * 8
    assert sorted(e["n"] for e in backend.got) == list(range(8))
