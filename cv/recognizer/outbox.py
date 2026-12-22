"""Надёжная исходящая очередь событий CV -> backend (PoC, ADR-001).

Событие сначала фиксируется в SQLite на диске и только потом отправляется.
Падение backend, потеря ответа и перезапуск самого CV-сервиса его не теряют.
Каждому событию один раз присваивается `eventId`; повторная отправка несёт тот же
ключ, и backend узнаёт в ней уже учтённое событие.

Очередь ОДНА на все камеры сервиса: у раздельных очередей после сбоя выезд может
прийти раньше въезда и оставить «призрачную» активную сессию.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid

import httpx

from .sink import BackendSink, BufferedBackendSink

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
)
"""


class OutboxSink(BackendSink):
    """Отправка по порядку, минимум один раз; событие удаляется после ответа 2xx."""

    def __init__(self, url: str, path: str, retry_seconds: float = 5.0) -> None:
        super().__init__(url)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._retry_seconds = retry_seconds
        # _db_lock держим только на время запроса к SQLite, _send_lock — на время
        # HTTP: приём новых событий не ждёт медленного backend.
        self._db_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        # Событие может отправить и чужой поток (фоновый или другой камеры). Итог он
        # кладёт сюда, иначе камера не узнает решение по шлагбауму.
        self._results: dict[str, dict | Exception | None] = {}
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")  # запись переживает и сбой питания
        self._db.execute(_SCHEMA)
        # Есть недосланное после сбоя: новые события ждут фоновый поток
        self._behind = self.pending > 0
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def _query(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._db_lock:
            return self._db.execute(sql, args).fetchall()

    def _count(self, state: str) -> int:
        return self._query("SELECT count(*) FROM outbox WHERE state = ?", (state,))[0][
            0
        ]

    @property
    def pending(self) -> int:
        return self._count("pending")

    @property
    def rejected(self) -> int:
        """Отвергнутые backend'ом события: не повторяем, но храним для разбора."""
        return self._count("rejected")

    def send(self, backend_json: dict) -> dict:
        event = {"eventId": uuid.uuid4().hex, **backend_json}
        event_id = event["eventId"]
        self._results[event_id] = None
        try:
            self._query(
                "INSERT INTO outbox (event_id, payload) VALUES (?, ?)",
                (event_id, json.dumps(event, ensure_ascii=False)),
            )
            # Отсюда событие уже не потеряется. Без отставания отправляем сразу:
            # шлагбаум ждёт ответа. Иначе дошлёт фоновый поток, а кадры не ждут.
            if not self._behind:
                self._drain(lock_timeout=2)
            result = self._results[event_id]
        finally:
            del self._results[event_id]
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise RuntimeError(f"backend недоступен, событий в очереди: {self.pending}")
        return result

    def _drain(self, lock_timeout: float = -1) -> None:
        """Отправить всё, что ждёт, по порядку."""
        if not self._send_lock.acquire(timeout=lock_timeout):
            return
        try:
            while not self._stop.is_set():
                rows = self._query(
                    "SELECT seq, event_id, payload FROM outbox "
                    "WHERE state = 'pending' ORDER BY seq LIMIT 1"
                )
                if not rows:
                    self._behind = False
                    break
                seq, event_id, payload = rows[0]
                try:
                    result: dict | Exception = super().send(json.loads(payload))
                except Exception as exc:  # noqa: BLE001 — событие остаётся в очереди
                    rejected = BufferedBackendSink._is_rejected(exc)
                    self._query(
                        "UPDATE outbox SET attempts = attempts + 1, last_error = ?, "
                        "state = ? WHERE seq = ?",
                        (str(exc)[:500], "rejected" if rejected else "pending", seq),
                    )
                    if not rejected:
                        self._behind = True
                        break
                    logger.error("backend отверг событие %s: %s", event_id, exc)
                    result = exc
                else:
                    self._query("DELETE FROM outbox WHERE seq = ?", (seq,))
                if event_id in self._results:
                    self._results[event_id] = result
        finally:
            self._send_lock.release()

    def _run(self) -> None:
        # Первый проход сразу: досылаем то, что осталось от прошлого запуска
        while True:
            try:
                self._drain()
            except (sqlite3.Error, httpx.HTTPError):
                logger.exception("outbox: проход не удался, повторим")
            if self._stop.wait(self._retry_seconds):
                return

    def close(self) -> None:
        self._stop.set()
        self._worker.join(timeout=20)
        if not self._worker.is_alive():
            with self._db_lock:
                self._db.close()
