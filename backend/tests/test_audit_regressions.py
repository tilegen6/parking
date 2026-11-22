"""Регрессии аудита 2026-12-23: доступ, оплата, приём событий, списки, конфиг."""

import base64
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
import urllib3
from fastapi import Response
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, make_url, select
from starlette.requests import Request

from src import main as main_module
from src.config import Settings, settings
from src.core import security
from src.database import get_session
from src.integrations.kaspi_autopay import AutoPayResult, KaspiAutoPayClient
from src.models import (
    AccessEntry,
    AccessListType,
    Camera,
    Direction,
    EventFlag,
    Gate,
    ParkingSession,
    Payment,
    PaymentStatus,
    RecognitionEvent,
    SessionStatus,
    Tariff,
    User,
    UserRole,
)
from src.modules import access, auth, kaspi
from src.modules import payment as payment_module
from src.modules import session as svc
from src.modules.auth import create_access_token
from src.modules.camera import mask_url
from src.storage import storage

T0 = datetime(2026, 6, 13, 10, 0, 0, tzinfo=timezone.utc)
EVENT_URL = "/api/v1/hikvision/anpr-event"
EVENT = {"plateNumber": "123ABC02", "direction": "ENTRY", "confidence": 0.95}


@pytest_asyncio.fixture
async def api(sessionmaker_, monkeypatch):
    """Настоящее приложение src.main.app (все роутеры), без пользователя."""

    async def _session():
        async with sessionmaker_() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app = main_module.app
    monkeypatch.setitem(app.dependency_overrides, get_session, _session)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _headers(db, role: str) -> dict[str, str]:
    user = User(username=f"u-{role}", role=role, password_hash="unused")
    db.add(user)
    await db.commit()
    return {"Authorization": "Bearer " + create_access_token(user)}


async def _tariff(db) -> None:
    db.add(Tariff(name="t", free_minutes=0, price_per_hour=100, is_active=True))
    await db.commit()


async def _emit(db, plate, direction, t, **kw):
    event = RecognitionEvent(
        plate_number=plate, direction=direction, event_time=t, confidence=0.95
    )
    db.add(event)
    await db.flush()
    return event, await svc.handle_recognition_event(db, event, **kw)


# ── Доступ ──────────────────────────────────────────────────────────────────


def test_every_route_is_closed_to_anonymous():
    """Новый роут без проверки входа должен ронять тест, а не уходить в прод."""
    public = {"/health", "/api/v1/auth/login"}
    guards = {
        "get_current_user",
        "_dep",
        "require_ingest_source",
        "verify_kaspi_source",
    }

    def calls(dependant):
        yield getattr(dependant.call, "__name__", "")
        for sub in dependant.dependencies:
            yield from calls(sub)

    # Роутеры берём напрямую: так видны и зависимости уровня роутера
    checked = 0
    for module in (
        auth,
        access,
        kaspi,
        payment_module,
        svc,
        *(main_module.camera, main_module.gate, main_module.tariff),
        *(main_module.recognition, main_module.user),
    ):
        for name in ("router", "dashboard_router", "debug_router"):
            for route in getattr(getattr(module, name, None), "routes", []):
                if route.path in public:
                    continue
                checked += 1
                assert guards & set(calls(route.dependant)), route.path
    assert checked > 40


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/cameras"),
        ("DELETE", "/api/v1/cameras/1"),
        ("POST", "/api/v1/gates"),
        ("PUT", "/api/v1/tariffs/1"),
        ("POST", "/api/v1/payments/webhook"),
        ("GET", "/api/v1/dashboard/stats"),
        ("GET", "/api/v1/dashboard/billing"),
        ("GET", "/api/v1/kaspi/info"),
        ("POST", EVENT_URL),
    ],
)
async def test_anonymous_gets_401(api, method, path):
    assert (await api.request(method, path, json={})).status_code == 401


async def test_operator_cannot_change_prices(api, db):
    h = await _headers(db, UserRole.OPERATOR)
    body = {"name": "x", "price_per_hour": 0}
    assert (await api.get("/api/v1/tariffs", headers=h)).status_code == 200
    r = await api.post("/api/v1/tariffs", json=body, headers=h)
    assert r.status_code == 403


async def test_ingest_accepts_token_basic_and_operator(api, db):
    token = settings.ingest_token
    basic = base64.b64encode(f"cam:{token}".encode()).decode()
    good = [
        {"X-Ingest-Token": token},
        {"Authorization": f"Basic {basic}"},
        await _headers(db, UserRole.OPERATOR),
    ]
    for h in good:
        assert (await api.post(EVENT_URL, json=EVENT, headers=h)).status_code == 201
    wrong = {"X-Ingest-Token": token + "x"}
    assert (await api.post(EVENT_URL, json=EVENT, headers=wrong)).status_code == 401
    manager = await _headers(db, UserRole.LIST_MANAGER)
    assert (await api.post(EVENT_URL, json=EVENT, headers=manager)).status_code == 403


async def test_empty_ingest_token_does_not_open_ingest(api, monkeypatch):
    monkeypatch.setattr(settings, "ingest_token", "")
    r = await api.post(EVENT_URL, json=EVENT, headers={"X-Ingest-Token": ""})
    assert r.status_code == 401


async def test_camera_url_password_is_never_returned(api, db):
    h = await _headers(db, UserRole.ADMIN)
    url = "rtsp://admin:p@ss/word@10.0.0.5:554/ch1"
    cam = (
        await api.post(
            "/api/v1/cameras", json={"name": "c", "stream_url": url}, headers=h
        )
    ).json()
    assert "ss/word" not in str(cam)
    # Форма вернула замаскированный URL — настоящий не затираем
    r = await api.put(
        f"/api/v1/cameras/{cam['id']}",
        json={"stream_url": cam["stream_url"], "location": "Въезд"},
        headers=h,
    )
    assert r.status_code == 200
    stored = (await db.execute(select(Camera))).scalar_one()
    assert (stored.stream_url, stored.location) == (url, "Въезд")
    r = await api.put(
        f"/api/v1/cameras/{cam['id']}",
        json={"stream_url": cam["stream_url"].replace("10.0.0.5", "10.0.0.6")},
        headers=h,
    )
    assert r.status_code == 400


def test_mask_url_leaves_plain_urls():
    assert mask_url("http://10.0.0.1:4747/video") == "http://10.0.0.1:4747/video"
    assert mask_url(None) is None


async def test_camera_delete_keeps_event_journal(api, db):
    h = await _headers(db, UserRole.ADMIN)
    cam = Camera(name="c")
    db.add(cam)
    await db.flush()
    db.add(RecognitionEvent(plate_number="123ABC02", camera_id=cam.id, event_time=T0))
    await db.commit()
    r = await api.delete(f"/api/v1/cameras/{cam.id}", headers=h)
    assert r.status_code == 204
    left = select(RecognitionEvent.camera_id)
    assert (await db.execute(left)).scalars().all() == [None]


async def test_gate_with_access_entries_is_not_deleted(api, db):
    h = await _headers(db, UserRole.ADMIN)
    gate = Gate(name="g")
    db.add(gate)
    await db.flush()
    db.add(AccessEntry(plate="123ABC02", list_type="red", gate_id=gate.id))
    await db.commit()
    r = await api.delete(f"/api/v1/gates/{gate.id}", headers=h)
    assert r.status_code == 409


# ── Оплата ──────────────────────────────────────────────────────────────────


async def _unpaid(db, **kw) -> ParkingSession:
    sess = ParkingSession(
        plate_number="123ABC02",
        entry_time=T0,
        **{
            "status": SessionStatus.UNPAID,
            "exit_time": T0 + timedelta(hours=2),
            "price": 200.0,
            **kw,
        },
    )
    db.add(sess)
    await db.commit()
    return sess


async def _create_payment(api, sess, h):
    return await api.post(
        "/api/v1/payments/create", json={"session_id": sess.id}, headers=h
    )


async def test_failed_webhook_does_not_pay(api, db):
    h = await _headers(db, UserRole.OPERATOR)
    sess = await _unpaid(db)
    pid = (await _create_payment(api, sess, h)).json()["provider_payment_id"]
    url = "/api/v1/payments/webhook"

    r = await api.post(
        url, json={"provider_payment_id": pid, "status": "failed"}, headers=h
    )
    assert r.json()["status"] == "failed"
    late = await api.post(
        url, json={"provider_payment_id": pid, "status": "paid"}, headers=h
    )
    assert late.status_code == 409
    bad = await api.post(url, json={"provider_payment_id": pid}, headers=h)
    assert bad.status_code == 422  # статус обязателен
    await db.refresh(sess)
    assert (sess.paid_amount, sess.status) == (0, SessionStatus.UNPAID)


async def test_webhook_closed_outside_mock(api, db, monkeypatch):
    monkeypatch.setattr(settings, "payment_provider", "kaspi")
    r = await api.post(
        "/api/v1/payments/webhook",
        json={"provider_payment_id": "x", "status": "paid"},
        headers=await _headers(db, UserRole.OPERATOR),
    )
    assert r.status_code == 404


async def test_partial_payment_keeps_debt(db):
    sess = await _unpaid(db)
    await payment_module.credit_session(db, sess.id, 50)
    assert sess.status == SessionStatus.UNPAID
    assert await payment_module.amount_due(db, sess) == 150
    await payment_module.credit_session(db, sess.id, 150)
    assert sess.status == SessionStatus.PAID


async def test_no_payment_for_cancelled_session(api, db):
    h = await _headers(db, UserRole.OPERATOR)
    await _tariff(db)
    sess = await _unpaid(db, status=SessionStatus.CANCELLED, exit_time=None, price=None)
    assert (await _create_payment(api, sess, h)).status_code == 400


async def test_session_due_respects_green_list(api, db):
    h = await _headers(db, UserRole.OPERATOR)
    await _tariff(db)
    now = datetime.now(timezone.utc)
    for plate, kind in (("111AAA01", "green"), ("222BBB02", None)):
        db.add(
            ParkingSession(
                plate_number=plate,
                entry_time=now - timedelta(minutes=90),
                access_type=kind,
            )
        )
    await db.commit()
    rows = (await api.get("/api/v1/parking-sessions/active", headers=h)).json()
    due = {r["plate_number"]: r["amount_due"] for r in rows}
    assert due == {"111AAA01": 0, "222BBB02": 200}


@pytest.mark.parametrize("raw", [None, "", "inf", "nan", "-5", "0", "1e999", "abc"])
async def test_kaspi_pay_requires_real_sum(sessionmaker_, db, monkeypatch, raw):
    monkeypatch.setattr(settings, "kaspi_provider_response_format", "json")
    await _tariff(db)
    sess = ParkingSession(
        plate_number="123ABC02",
        entry_time=datetime.now(timezone.utc) - timedelta(minutes=90),
    )
    db.add(sess)
    await db.commit()
    r = await kaspi._handle_pay(db, "tx", "123ABC02", raw, "json")
    assert b'"result": 5' in r.body
    assert await db.scalar(select(func.count()).select_from(Payment)) == 0


def _request(peer: str, *xff: str) -> Request:
    headers = [(b"x-forwarded-for", v.encode()) for v in xff]
    return Request({"type": "http", "headers": headers, "client": (peer, 1)})


def test_forwarded_for_cannot_be_spoofed(monkeypatch):
    kaspi_ip = "194.187.247.152"
    # Прокси не настроен — заголовку не верим
    assert security._client_ip(_request("8.8.8.8", kaspi_ip)) == "8.8.8.8"
    monkeypatch.setattr(settings, "trusted_proxies", "172.16.0.0/12")
    # nginx дописал настоящий адрес в конец, начало прислал клиент
    spoofed = _request("172.18.0.2", f"{kaspi_ip}, 8.8.8.8")
    assert security._client_ip(spoofed) == "8.8.8.8"
    split = _request("172.18.0.2", kaspi_ip, "8.8.8.8")
    assert security._client_ip(split) == "8.8.8.8"
    assert security._client_ip(_request("172.18.0.2", kaspi_ip)) == kaspi_ip


async def test_kaspi_without_any_check_is_closed(monkeypatch):
    monkeypatch.setattr(settings, "kaspi_allowed_ips", "")
    with pytest.raises(Exception, match="403"):
        await security.verify_kaspi_source(_request("8.8.8.8"))


class _Kaspi:
    """Kaspi, который помнит requestId; первые ответы можно «потерять»."""

    def __init__(self, *lost: str) -> None:
        self.lost = list(lost)
        self.charged: dict[str, float] = {}
        self.calls: list[str] = []

    def __call__(self):
        return self

    async def enter(self, *a, **k):
        return AutoPayResult(True, "r")

    async def exit(self, plate, amount, session_id, *, request_id):
        self.calls.append(request_id)
        self.charged.setdefault(request_id, amount)
        if self.lost:
            return AutoPayResult(False, request_id, error_code=self.lost.pop(0))
        return AutoPayResult(True, request_id, "T")


async def test_autopay_timeout_retries_same_request(db, monkeypatch):
    bank = _Kaspi("TIMEOUT")
    monkeypatch.setattr(svc.settings, "kaspi_autopay_enabled", True)
    monkeypatch.setattr(svc, "KaspiAutoPayClient", bank)
    await _tariff(db)
    _, r1 = await _emit(db, "123ABC02", Direction.ENTRY, T0)
    _, r2 = await _emit(db, "123ABC02", Direction.EXIT, T0 + timedelta(hours=2))
    assert r2.action == "exit_denied_unpaid"
    # Час спустя долг вырос до 300: повторяем старые 200 и добираем ровно 100
    _, r3 = await _emit(db, "123ABC02", Direction.EXIT, T0 + timedelta(hours=3))
    assert r3.action == "closed"
    assert bank.calls[0] == bank.calls[1] != bank.calls[2]
    assert sorted(bank.charged.values()) == [100, 200]
    sess = await db.get(ParkingSession, r1.session_id)
    assert sess.paid_amount == 300
    paid = select(func.sum(Payment.amount)).where(Payment.status == PaymentStatus.PAID)
    assert await db.scalar(paid) == 300


async def test_autopay_decline_uses_new_request(db, monkeypatch):
    bank = _Kaspi("INSUFFICIENT_FUNDS")
    monkeypatch.setattr(svc.settings, "kaspi_autopay_enabled", True)
    monkeypatch.setattr(svc, "KaspiAutoPayClient", bank)
    await _tariff(db)
    await _emit(db, "123ABC02", Direction.ENTRY, T0)
    await _emit(db, "123ABC02", Direction.EXIT, T0 + timedelta(hours=2))
    _, r = await _emit(db, "123ABC02", Direction.EXIT, T0 + timedelta(hours=2))
    assert r.action == "closed"
    assert bank.calls[0] != bank.calls[1]


@pytest.mark.parametrize(
    "outcome,uncertain",
    [
        (httpx.ReadTimeout("t"), True),
        (httpx.ReadError("r"), True),
        (httpx.Response(502), True),
        (httpx.Response(200, json=[]), True),
        (httpx.ConnectError("c"), False),
        (httpx.ConnectTimeout("c"), False),
        (httpx.Response(401), False),
    ],
)
async def test_autopay_knows_when_money_may_be_gone(outcome, uncertain):
    def handler(request):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client = KaspiAutoPayClient(
        username="u", password="p", transport=httpx.MockTransport(handler)
    )
    res = await client.exit("123ABC02", 200, 1)
    assert not res.is_success
    assert res.is_uncertain is uncertain


# ── Сессии и события ────────────────────────────────────────────────────────


async def test_exit_before_entry_is_not_free_exit(db):
    await _tariff(db)
    _, r1 = await _emit(db, "123ABC02", Direction.ENTRY, T0)
    ev, r = await _emit(db, "123ABC02", Direction.EXIT, T0 - timedelta(hours=1))
    assert (r.action, ev.flag) == ("time_mismatch", EventFlag.TIME_MISMATCH)
    sess = await db.get(ParkingSession, r1.session_id)
    assert sess.status == SessionStatus.ACTIVE


async def test_reentry_keeps_known_debt(db):
    await _tariff(db)
    _, r1 = await _emit(db, "123ABC02", Direction.ENTRY, T0)
    await _emit(db, "123ABC02", Direction.EXIT, T0 + timedelta(hours=2))
    _, r = await _emit(db, "123ABC02", Direction.ENTRY, T0 + timedelta(hours=9))
    assert r.action == "reentry_new_session"
    old = await db.get(ParkingSession, r1.session_id)
    assert old.status == SessionStatus.UNPAID
    # Долг зафиксирован на попытке выезда и больше не растёт
    assert await payment_module.amount_due(db, old) == 200


async def test_operator_confirms_similar_plate(api, db):
    h = await _headers(db, UserRole.OPERATOR)
    await _emit(db, "123ABC02", Direction.ENTRY, T0)
    ev, r = await _emit(db, "123ABC03", Direction.ENTRY, T0 + timedelta(minutes=5))
    await db.commit()
    assert r.action == "possible_misread"
    url = f"/api/v1/recognition/events/{ev.id}/confirm"
    r = await api.post(url, json={"plate_number": "123 abc 03"}, headers=h)
    assert r.json()["session_action"] == "created"
    again = await api.post(url, json={"plate_number": "123ABC03"}, headers=h)
    assert again.status_code == 400  # повторно не применяется
    anon = await api.post(url, json={"plate_number": "123ABC03"})
    assert anon.status_code == 401


async def test_confirm_low_confidence_needs_direction(api, db):
    h = await _headers(db, UserRole.OPERATOR)
    ev = RecognitionEvent(
        plate_number="12ABC0",
        direction=Direction.UNKNOWN,
        event_time=T0,
        confidence=0.3,
        flag=EventFlag.LOW_CONFIDENCE,
    )
    db.add(ev)
    await db.commit()
    url = f"/api/v1/recognition/events/{ev.id}/confirm"
    body = {"plate_number": "123ABC02"}
    assert (await api.post(url, json=body, headers=h)).status_code == 400
    r = await api.post(url, json={**body, "direction": "ENTRY"}, headers=h)
    assert r.json()["session_action"] == "created"


async def test_event_survives_storage_outage(client, db, monkeypatch):
    class _Down:
        def bucket_exists(self, *a):
            raise urllib3.exceptions.MaxRetryError(None, "http://minio")  # type: ignore[arg-type]

    monkeypatch.setattr(storage, "_client", _Down())
    monkeypatch.setattr(storage, "_bucket_ready", False)
    r = await client.post(
        EVENT_URL,
        files={
            "event": (
                "event.json",
                '{"plateNumber":"123ABC02","direction":"ENTRY","confidence":0.95}',
                "application/json",
            ),
            "photo": ("plate.jpg", b"img", "image/jpeg"),
        },
    )
    assert r.status_code == 201
    assert r.json()["session_action"] == "created"


# ── Списки доступа и пользователи ───────────────────────────────────────────


async def test_global_red_beats_local_green(db):
    gate = Gate(name="g")
    db.add(gate)
    await db.flush()
    for kind, gate_id in ((AccessListType.RED, None), (AccessListType.GREEN, gate.id)):
        db.add(AccessEntry(plate="123ABC02", list_type=kind, gate_id=gate_id))
    await db.flush()
    eff = await access.resolve_access(db, "123ABC02", gate.id)
    assert eff is not None and eff.list_type == AccessListType.RED


async def test_access_update_rules(api, db):
    h = await _headers(db, UserRole.LIST_MANAGER)
    base = "/api/v1/access-entries"
    empty = await api.post(base, json={"plate": "---", "list_type": "red"}, headers=h)
    assert empty.status_code == 400
    entry = (
        await api.post(
            base, json={"plate": "123ABC02", "list_type": "green"}, headers=h
        )
    ).json()
    url = f"{base}/{entry['id']}"

    async def put(**body):
        return await api.put(url, json=body, headers=h)

    assert (await put(list_type="yellow")).status_code == 400  # жёлтый без срока
    past = (T0 - timedelta(days=900)).isoformat()
    assert (await put(list_type="yellow", valid_until=past)).status_code == 400
    r = await put(plate="777 авс 02", is_active=None)
    assert (r.json()["plate"], r.json()["is_active"]) == ("777ABC02", True)


async def test_expired_yellow_note_is_editable(api, db):
    h = await _headers(db, UserRole.LIST_MANAGER)
    entry = AccessEntry(plate="123ABC02", list_type="yellow", valid_until=T0)
    db.add(entry)
    await db.commit()
    body = {"list_type": "yellow", "valid_until": T0.isoformat(), "note": "гость"}
    url = f"/api/v1/access-entries/{entry.id}"
    assert (await api.put(url, json=body, headers=h)).status_code == 200


async def test_user_update_ignores_nulls(api, db):
    h = await _headers(db, UserRole.ADMIN)
    other = User(username="other", role=UserRole.OPERATOR, password_hash="keep")
    db.add(other)
    await db.commit()
    r = await api.put(
        f"/api/v1/users/{other.id}",
        json={"password": None, "is_active": None, "role": None, "full_name": "N"},
        headers=h,
    )
    assert r.status_code == 200
    await db.refresh(other)
    assert (other.password_hash, other.is_active) == ("keep", True)


# ── Конфигурация ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("secret", ["", "dev-insecure-change-me"])
def test_weak_jwt_secret_stops_startup(secret):
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(jwt_secret_key=secret)  # type: ignore[call-arg]


def test_db_password_with_special_chars():
    password = "p@ss:w/rd%25#?"
    cfg = Settings(postgres_password=password, postgres_host="db")  # type: ignore[call-arg]
    for url in (cfg.database_url, cfg.database_url_sync):
        parsed = make_url(url)
        assert (parsed.password, parsed.host) == (password, "db")


@pytest.mark.parametrize(
    "env,password,created",
    [
        ("production", "admin", 0),
        ("production", "long-enough", 1),
        ("local", "admin", 1),
    ],
)
async def test_default_admin_password(db, monkeypatch, caplog, env, password, created):
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "default_admin_password", password)
    with caplog.at_level(logging.WARNING):
        await auth.ensure_default_admin(db)
    await db.flush()
    assert await db.scalar(select(func.count()).select_from(User)) == created
    assert password == "admin" or password not in caplog.text


async def test_health_is_503_without_database(monkeypatch):
    class _Dead:
        def connect(self):
            raise OSError("no db")

    monkeypatch.setattr(main_module, "engine", _Dead())
    response = Response()
    body = await main_module.health(response)
    assert (response.status_code, body["database"]) == (503, False)
