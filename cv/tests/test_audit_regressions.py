"""Регрессии аудита 2026-12-23: доступ к CV, доставка событий, гонка запуска."""

from __future__ import annotations

import threading
import time

import httpx
import pytest

pytest.importorskip("cv2")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import service  # noqa: E402
from recognizer import sink as sink_module  # noqa: E402
from recognizer.config import RecognizerConfig  # noqa: E402
from recognizer.sink import BufferedBackendSink  # noqa: E402

TOKEN = "cv-regression-token"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("INGEST_TOKEN", TOKEN)
    service._roles.clear()
    cfg = RecognizerConfig(engine="template", detector="whole")
    return TestClient(service.create_app(cfg))


def test_only_health_is_public(client):
    assert client.get("/health").status_code == 200
    for path in ("/versions", "/stream/status", "/stream/events", "/stream/preview"):
        assert client.get(path).status_code == 401, path
    assert client.post("/stream/start", json={"url": "demo"}).status_code == 401
    assert client.post("/recognize").status_code == 401
    ok = client.get("/stream/status", headers={"X-Ingest-Token": TOKEN})
    assert ok.status_code == 200


def test_empty_token_does_not_open_service(client, monkeypatch):
    monkeypatch.setenv("INGEST_TOKEN", "")
    r = client.get("/versions", headers={"X-Ingest-Token": ""})
    assert r.status_code == 401


@pytest.mark.parametrize("role,expected", [("operator", 200), ("list_manager", 403)])
def test_user_role_comes_from_backend(client, monkeypatch, role, expected):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        return httpx.Response(200, json={"role": role})

    monkeypatch.setattr(service.httpx, "get", fake_get)
    h = {"Authorization": f"Bearer {role}-token"}
    assert client.get("/versions", headers=h).status_code == 200
    assert client.get("/stream/status", headers=h).status_code == expected
    assert len(calls) == 1  # роль закэширована
    assert calls[0].endswith("/api/v1/auth/me")


def test_backend_down_means_no_access(client, monkeypatch):
    def fail(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(service.httpx, "get", fail)
    r = client.get("/versions", headers={"Authorization": "Bearer x"})
    assert r.status_code == 503


class _Backend:
    def __init__(self, status: int | None) -> None:
        self.status = status  # None — соединения нет
        self.got: list[int] = []
        self.headers: list[dict] = []

    def post(self, url, json, headers, timeout):  # noqa: A002
        request = httpx.Request("POST", url)
        if self.status is None:
            raise httpx.ConnectError("down", request=request)
        if self.status == 201:
            self.got.append(json["n"])
            self.headers.append(headers)
        return httpx.Response(self.status, json={"ok": True}, request=request)


def _wait(cond) -> bool:
    end = time.monotonic() + 5
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.mark.parametrize("outage", [None, 503, 401])
def test_events_are_delivered_in_order_after_outage(monkeypatch, outage):
    monkeypatch.setenv("INGEST_TOKEN", TOKEN)
    backend = _Backend(outage)
    monkeypatch.setattr(sink_module.httpx, "post", backend.post)
    s = BufferedBackendSink("http://backend", retry_seconds=0.02)
    for n in range(3):
        with pytest.raises(RuntimeError, match="в очереди"):
            s.send({"n": n})
    backend.status = 201
    assert _wait(lambda: s.pending == 0)
    assert backend.got == [0, 1, 2]
    assert backend.headers[0] == {"X-Ingest-Token": TOKEN}
    assert _wait(lambda: s._worker is None)
    assert s.send({"n": 3}) == {"ok": True}


def test_rejected_event_is_not_retried(monkeypatch):
    monkeypatch.setattr(sink_module.httpx, "post", _Backend(400).post)
    s = BufferedBackendSink("http://backend", retry_seconds=0.02)
    with pytest.raises(httpx.HTTPStatusError):
        s.send({"n": 1})
    assert s.pending == 0


class _Source:
    def __init__(self) -> None:
        self.stopped = threading.Event()

    def frames(self):
        self.stopped.wait(10)
        return iter(())

    def stop(self) -> None:
        self.stopped.set()


class _SP:
    frames_seen = events_emitted = 0
    last_plate = None

    def flush(self) -> list[dict]:
        return []


def test_concurrent_start_leaves_one_worker(monkeypatch):
    mgr = service.StreamManager(lambda *a: None, 0.5)
    built = []

    def build(req, engine, detector):
        time.sleep(0.05)  # загрузка моделей — окно гонки
        h = service._Handle(req.camera_name, req.url, "entry", "v", _Source(), _SP())
        built.append(h)
        return h

    monkeypatch.setattr(mgr, "_build", build)
    req = service.StreamStartReq(url="rtsp://u:se@cret@cam/1", camera_name="c")
    threads = [
        threading.Thread(target=mgr.start, args=(req, "e", "d")) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    alive = [h for h in built if h.thread is not None and h.thread.is_alive()]
    assert len(built) == 4
    assert alive == [mgr._streams["c"]]
    # пароль камеры не уходит в статус
    assert mgr.status("c")["streams"][0]["url"] == "rtsp://u:•••@cam/1"
    mgr.stop_all()
