"""Гонки оплаты на настоящем PostgreSQL: SQLite блокировок строк не знает.

Запуск: TEST_POSTGRES_URL=postgresql+asyncpg://… (база после alembic upgrade head).
Без переменной тест пропускается; в CI она задана.
"""

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.models import ParkingSession, Payment, RecognitionEvent
from src.modules import kaspi, payment, recognition

URL = os.environ.get("TEST_POSTGRES_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="нужен TEST_POSTGRES_URL")


@pytest_asyncio.fixture
async def run():
    engine = create_async_engine(URL, pool_size=8)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _run(func):
        async with maker() as s:  # как get_session: commit после обработчика
            result = await func(s)
            await s.commit()
            return result

    yield _run
    await engine.dispose()


async def _seed(run) -> tuple[int, str]:
    plate = uuid.uuid4().hex[:10].upper()
    parking = ParkingSession(
        plate_number=plate,
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=90),
    )

    async def add(s):
        s.add(parking)

    await run(add)
    return parking.id, plate


async def _paid(run, session_id: int) -> float:
    query = select(ParkingSession.paid_amount).where(ParkingSession.id == session_id)
    return await run(lambda s: s.scalar(query))


async def test_parallel_kaspi_payments_all_count(run):
    session_id, plate = await _seed(run)
    tag = uuid.uuid4().hex

    def pay(txn):
        return run(lambda s: kaspi._handle_pay(s, txn, plate, "10", "json"))

    await asyncio.gather(*[pay(f"{tag}-{i}") for i in range(6)])
    assert await _paid(run, session_id) == 60  # ни один не затёрт
    replies = await asyncio.gather(*[pay(tag) for _ in range(6)])
    assert await _paid(run, session_id) == 70  # повтор txn_id зачтён один раз
    assert all(b'"result": 0' in r.body for r in replies)


async def test_parallel_confirmations_credit_once(run):
    session_id, _ = await _seed(run)
    pid = uuid.uuid4().hex

    async def add(s):
        s.add(Payment(session_id=session_id, amount=200, provider_payment_id=pid))

    await run(add)
    await asyncio.gather(
        *[run(lambda s: payment.mark_paid_by_provider_id(s, pid)) for _ in range(6)]
    )
    assert await _paid(run, session_id) == 200


async def _entry(run, plate, event_id):
    """Въезд через настоящий обработчик API: своя транзакция на каждый запрос."""
    body = {
        "plateNumber": plate,
        "direction": "ENTRY",
        "confidence": 0.97,
        "dateTime": datetime.now(timezone.utc).isoformat(),
        "eventId": event_id,
    }

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode()}

    scope = {"type": "http", "headers": [(b"content-type", b"application/json")]}
    return await run(
        lambda s: recognition.receive_anpr_event(Request(scope, receive), s)
    )


async def _rows(run, model, plate):
    query = select(func.count()).select_from(model).where(model.plate_number == plate)
    return await run(lambda s: s.scalar(query))


async def test_twenty_parallel_entries_open_one_session(run):
    plate = uuid.uuid4().hex[:10].upper()
    replies = await asyncio.gather(
        *[_entry(run, plate, uuid.uuid4().hex) for _ in range(20)]
    )
    assert await _rows(run, ParkingSession, plate) == 1
    assert await _rows(run, RecognitionEvent, plate) == 20
    assert sum(r["session_action"] == "created" for r in replies) == 1


async def test_parallel_replays_of_one_event_store_one_row(run):
    plate, event_id = uuid.uuid4().hex[:10].upper(), uuid.uuid4().hex
    replies = await asyncio.gather(*[_entry(run, plate, event_id) for _ in range(20)])
    assert await _rows(run, RecognitionEvent, plate) == 1
    assert sorted(r["status"] for r in replies) == ["ok"] + ["replayed"] * 19
    assert len({r["id"] for r in replies}) == 1
