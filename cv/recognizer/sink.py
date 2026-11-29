"""Приёмники результата: JSON-лог, размеченные кадры, отправка в backend."""

from __future__ import annotations

import json
import os
import threading
from collections import deque

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]


class JsonSink:
    """Пишет по одной JSON-строке на событие в out_dir/events.jsonl."""

    def __init__(self, out_dir: str) -> None:
        os.makedirs(out_dir, exist_ok=True)
        self.path = os.path.join(out_dir, "events.jsonl")
        self._f = open(self.path, "w", encoding="utf-8")

    def write(self, record: dict) -> None:
        self._f.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._f.flush()

    def close(self) -> None:
        self._f.close()


class AnnotatedImageSink:
    """Сохраняет кадр с нарисованным боксом и распознанным номером."""

    def __init__(self, out_dir: str) -> None:
        self.dir = os.path.join(out_dir, "annotated")
        os.makedirs(self.dir, exist_ok=True)
        self._n = 0

    def write(self, image, plate, box=None) -> None:
        if cv2 is None:
            return
        img = image.copy()
        if box:
            x1, y1, x2, y2 = box
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 200, 0), 2)
        cv2.putText(
            img, plate or "?", (10, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 200, 0), 2
        )
        path = os.path.join(self.dir, f"{self._n:04d}_{plate or 'none'}.png")
        cv2.imwrite(path, img)
        self._n += 1


class BackendSink:
    """POST события в существующий backend-эндпоинт приёма ANPR."""

    def __init__(self, url: str) -> None:
        if httpx is None:
            raise RuntimeError("Нужен httpx для отправки в backend")
        # Общий с backend секрет: без него приём событий ответит 401
        token = os.environ.get("INGEST_TOKEN", "")
        self.headers = {"X-Ingest-Token": token} if token else {}
        self.endpoint = url.rstrip("/") + "/api/v1/hikvision/anpr-event"

    def send(self, backend_json: dict) -> dict:
        r = httpx.post(
            self.endpoint, json=backend_json, headers=self.headers, timeout=15
        )
        r.raise_for_status()
        return r.json()


class BufferedBackendSink(BackendSink):
    """BackendSink для живого потока: недоставленные события ждут в очереди.

    Backend перезапускается или пропала сеть — проезд уже не повторится, поэтому
    событие нельзя просто потерять. Фоновый поток досылает очередь по порядку
    (въезд раньше выезда). Время события своё, а повтор backend гасит как дубль.
    Очередь в памяти: перезапуск самого CV-сервиса её теряет.
    """

    def __init__(self, url: str, retry_seconds: float = 5.0) -> None:
        super().__init__(url)
        self._retry_seconds = retry_seconds
        self._queue: deque[dict] = deque(maxlen=1000)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    @property
    def pending(self) -> int:
        return len(self._queue)

    def send(self, backend_json: dict) -> dict:
        with self._lock:
            waiting = bool(self._queue)
        if not waiting:
            try:
                return super().send(backend_json)
            except httpx.HTTPError as exc:
                if self._is_rejected(exc):
                    raise
        with self._lock:
            self._queue.append(backend_json)
            if self._worker is None:
                self._worker = threading.Thread(target=self._drain, daemon=True)
                self._worker.start()
        raise RuntimeError(f"backend недоступен, событий в очереди: {self.pending}")

    @staticmethod
    def _is_rejected(exc: Exception) -> bool:
        """Backend разобрал и отверг событие — повторять то же самое незачем."""
        return isinstance(exc, httpx.HTTPStatusError) and (
            exc.response.status_code in (400, 413, 422)
        )

    def _drain(self) -> None:
        pause = threading.Event()
        while True:
            pause.wait(self._retry_seconds)
            while True:
                with self._lock:
                    if not self._queue:
                        self._worker = None
                        return
                    item = self._queue[0]
                try:
                    super().send(item)
                except Exception as exc:  # noqa: BLE001 — поток обязан жить дальше
                    if not self._is_rejected(exc):
                        break
                with self._lock:
                    # Очередь могла переполниться и сама вытеснить этот элемент
                    if self._queue and self._queue[0] is item:
                        self._queue.popleft()
