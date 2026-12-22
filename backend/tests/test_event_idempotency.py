"""Повтор события с тем же eventId и решение по шлагбауму (T-04, T-05, T-06)."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from src.models import ParkingSession, RecognitionEvent

URL = "/api/v1/hikvision/anpr-event"


def _event(event_id=None, *, plate="123ABC01", direction="ENTRY", ago=0, **extra):
    at = datetime.now(timezone.utc) - timedelta(seconds=ago)
    body = {
        "plateNumber": plate,
        "direction": direction,
        "confidence": 0.97,
        "dateTime": at.isoformat(),
        **extra,
    }
    return body if event_id is None else {**body, "eventId": event_id}


async def _count(db, model):
    return await db.scalar(select(func.count()).select_from(model))


async def test_replay_returns_first_result_and_changes_nothing(client, db):
    body = _event("evt-1")
    first = (await client.post(URL, json=body)).json()
    again = (await client.post(URL, json=body)).json()
    assert (first["status"], first["barrier"]) == ("ok", "open")
    assert (again["status"], again["barrier"]) == ("replayed", "none")
    for key in ("id", "session_action", "session_id"):
        assert again[key] == first[key]
    assert await _count(db, RecognitionEvent) == 1
    assert await _count(db, ParkingSession) == 1


async def test_replayed_entry_after_exit_opens_no_phantom_session(client, db):
    entry = _event("in", ago=20)
    await client.post(URL, json=entry)
    out = await client.post(URL, json=_event("out", direction="EXIT"))
    assert out.json()["session_action"] == "closed"  # тарифа нет — цена 0
    await client.post(URL, json=entry)
    assert await _count(db, ParkingSession) == 1


async def test_late_event_is_recorded_but_never_opens_barrier(client, db):
    reply = (await client.post(URL, json=_event("late", ago=300))).json()
    assert reply["session_action"] == "created"
    assert reply["barrier"] == "none"
    row = await db.scalar(select(RecognitionEvent))
    assert (row.session_action, row.barrier) == ("created", "none")


async def test_different_events_and_events_without_id_are_all_stored(client, db):
    for body in (_event("a"), _event("b"), _event(), _event()):
        assert (await client.post(URL, json=body)).json()["status"] == "ok"
    assert await _count(db, RecognitionEvent) == 4


@pytest.mark.parametrize("bad", ["", "x" * 65, 7])
async def test_invalid_event_id_is_rejected_before_storage(client, db, bad):
    assert (await client.post(URL, json=_event(bad))).status_code == 400
    assert await _count(db, RecognitionEvent) == 0


async def test_operator_sees_decision_reason(client, operator_headers):
    await client.post(URL, json=_event("why"))
    page = await client.get("/api/v1/recognition/events", headers=operator_headers)
    item = page.json()["items"][0]
    assert (item["session_action"], item["barrier"]) == ("created", "open")
