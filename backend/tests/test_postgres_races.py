"""Гонки оплаты на настоящем PostgreSQL: SQLite блокировок строк не знает.

Запуск: TEST_POSTGRES_URL=postgresql+asyncpg://… (база после alembic upgrade head).
Без переменной тест пропускается; в CI она задана.
"""

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.models import ParkingSession, Payment
from src.modules import kaspi, payment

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
