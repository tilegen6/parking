"""Session Service — парковочные сессии поверх событий распознавания.

Логика по ТЗ «Smart Parking ANPR» v1.0 (§3.3, §4.2, §6.2):

  * Гейт по confidence: confidence < порога или пустой номер → событие помечается
    low_confidence, сессия НЕ создаётся (на ручную проверку в admin). (§2.4, §6.2)
  * ENTRY: есть активная сессия по номеру → обновить last_seen, новую не создавать
    (дубль/повторный въезд, §6.2); иначе — создать сессию status=active.
  * EXIT: есть активная сессия → считаем стоимость за фактическое время; если
    оплачено < цены — ШЛАГБАУМ ЗАКРЫТ (сессия остаётся активной, нужна доплата),
    иначе выпускаем (exit_time, status=paid). Нет активной — повтор выезда в окне
    дедупа игнорируем, иначе event_without_session и уведомляем admin (§6.2).

Сервис работает с НОРМАЛИЗОВАННЫМ событием (см. cv/contract/), не зная про Hikvision.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.core.timeutil import day_start, next_day_start
from src.database import get_session
from src.integrations.kaspi_autopay import KaspiAutoPayClient
from src.models import (
    AccessEntry,
    AccessListType,
    AccessType,
    AlertKind,
    Camera,
    Direction,
    EventFlag,
    ParkingSession,
    Payment,
    PaymentStatus,
    RecognitionEvent,
    SessionStatus,
    Tariff,
    User,
    UserRole,
)
from src.modules.access import normalize_plate, record_alert, resolve_access
from src.modules.auth import record_audit, require_role
from src.modules.payment import due_amount
from src.modules.tariff import get_active_tariff, price_for_session
from src.schemas import PaginatedSessions, ParkingSessionOut

logger = logging.getLogger(__name__)


@dataclass
class SessionResult:
    """Результат обработки события (для логов/ответа эндпоинта)."""

    action: str  # created | entry_restarted | updated_last_seen | closed | ...
    #              | low_confidence | duplicate_exit | ignored
    session_id: int | None = None
    detail: str = ""


async def find_active_session(
    session: AsyncSession, plate: str
) -> ParkingSession | None:
    """Активная сессия по номеру на любом шлагбауме (для kaspi-автосписания)."""
    result = await session.execute(
        select(ParkingSession)
        .where(
            ParkingSession.plate_number == plate,
            ParkingSession.status == SessionStatus.ACTIVE,
        )
        .order_by(ParkingSession.entry_time.desc())
    )
    return result.scalars().first()


def _gate_cond(gate_id: int | None) -> ColumnElement[bool]:
    """Условие «та же зона»: конкретный шлагбаум или сессии без шлагбаума."""
    if gate_id is None:
        return ParkingSession.gate_id.is_(None)
    return ParkingSession.gate_id == gate_id


async def _resolve_gate_id(
    session: AsyncSession, event: RecognitionEvent
) -> int | None:
    """Шлагбаум события — из камеры (None, если камера не привязана/не найдена)."""
    if event.camera_id is None:
        return None
    result = await session.execute(
        select(Camera.gate_id).where(Camera.id == event.camera_id)
    )
    return result.scalar_one_or_none()


async def _find_active_at_gate(
    session: AsyncSession,
    plate: str,
    gate_id: int | None,
    *,
    lock: bool = False,
) -> ParkingSession | None:
    """Активная сессия по номеру в пределах одного шлагбаума/зоны.

    `lock` — заблокировать строку до конца транзакции: выезд меняет оплату и не
    должен пересечься с параллельным выездом или платежом.
    """
    stmt = (
        select(ParkingSession)
        .where(
            ParkingSession.plate_number == plate,
            ParkingSession.status == SessionStatus.ACTIVE,
            _gate_cond(gate_id),
        )
        .order_by(ParkingSession.entry_time.desc())
    )
    if lock:
        stmt = stmt.with_for_update(key_share=True).execution_options(
            populate_existing=True
        )
    result = await session.execute(stmt)
    return result.scalars().first()


def _as_aware(dt: datetime | None) -> datetime | None:
    """Привести datetime к tz-aware (UTC), если он наивный.

    Защита от смешения наивных/aware дат (разные источники, разные СУБД),
    иначе вычитание datetime бросает TypeError.
    """
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _is_low_confidence(event: RecognitionEvent) -> bool:
    if not event.plate_number or event.flag == EventFlag.LOW_CONFIDENCE:
        return True
    if (
        event.confidence is not None
        and event.confidence < settings.recognition_min_confidence
    ):
        return True
    return False


async def _recently_closed(
    session: AsyncSession, plate: str, when: object, gate_id: int | None
) -> ParkingSession | None:
    """Недавно закрытая сессия на том же шлагбауме (гашение повторного EXIT)."""
    window = timedelta(seconds=settings.session_dedup_window_seconds)
    result = await session.execute(
        select(ParkingSession)
        .where(
            ParkingSession.plate_number == plate,
            ParkingSession.exit_time.is_not(None),
            ParkingSession.exit_time >= when - window,  # type: ignore[operator]
            _gate_cond(gate_id),
        )
        .order_by(ParkingSession.exit_time.desc())
    )
    return result.scalars().first()


def _differs_by_one_char(a: str, b: str) -> bool:
    """Ровно один отличающийся символ при равной длине (ТС-9: O↔0, I↔1 и т.п.)."""
    return len(a) == len(b) and sum(1 for x, y in zip(a, b) if x != y) == 1


async def _find_similar_active(
    session: AsyncSession, plate: str, gate_id: int | None
) -> ParkingSession | None:
    """Активная сессия на том же шлагбауме с номером ±1 символ (ТС-9).

    Возможная ошибка распознавания одного символа: не действуем автоматически,
    только помечаем possible_misread и отдаём на ручную проверку. Активных
    сессий немного (масштаб парковки) — линейный проход по ним допустим.
    """
    result = await session.execute(
        select(ParkingSession).where(
            ParkingSession.status == SessionStatus.ACTIVE,
            _gate_cond(gate_id),
        )
    )
    for s in result.scalars():
        if s.plate_number != plate and _differs_by_one_char(plate, s.plate_number):
            return s
    return None


async def _autopay_enter(session: AsyncSession, parking: ParkingSession) -> None:
    """Best-effort уведомить Kaspi о въезде (регистрация + бесплатное время).

    Не влияет на результат обработки события: любые ошибки только логируются,
    чтобы сбой Kaspi не ломал приём ANPR-событий.
    """
    if not settings.kaspi_autopay_enabled:
        return
    try:
        await KaspiAutoPayClient().enter(
            parking.plate_number,
            parking.id,
            free_time=settings.kaspi_free_time_seconds,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "Kaspi autopay enter упал (не критично) для %s", parking.plate_number
        )


async def _autopay_exit(
    session: AsyncSession, parking: ParkingSession, due: float
) -> float:
    """Автосписание долга через Kaspi при выезде. Возвращает списанную сумму.

    Если итог прошлой попытки неизвестен (таймаут, 5xx), Kaspi мог успеть списать
    деньги. Такая попытка остаётся pending, и следующий выезд повторяет ЕЁ же —
    с тем же requestId и суммой, чтобы Kaspi узнал повтор, а не списал второй раз.
    """
    attempts = (
        (
            await session.execute(
                select(Payment)
                .where(
                    Payment.session_id == parking.id,
                    Payment.provider == "kaspi_autopay",
                )
                .order_by(Payment.id)
            )
        )
        .scalars()
        .all()
    )
    charged = 0.0
    pending = next((p for p in attempts if p.status == PaymentStatus.PENDING), None)
    if pending is not None:
        if not await _autopay_attempt(parking, pending):
            return 0.0
        charged = pending.amount
        due = round(due - charged, 2)
        if due <= 0.009:
            return charged

    # requestId выводим из сессии и номера попытки: он не меняется, даже если
    # процесс упал во время запроса и транзакция откатилась.
    started = _as_aware(parking.series_started_at) or _as_aware(parking.entry_time)
    seed = f"parking:{parking.id}:{parking.plate_number}:{started}:{len(attempts)}"
    payment = Payment(
        session_id=parking.id,
        amount=due,
        currency="KZT",
        status=PaymentStatus.PENDING,
        provider="kaspi_autopay",
        provider_payment_id=uuid.uuid5(uuid.NAMESPACE_OID, seed).hex,
    )
    session.add(payment)
    await session.flush()
    if await _autopay_attempt(parking, payment):
        charged = round(charged + payment.amount, 2)
    return charged


async def _autopay_attempt(parking: ParkingSession, payment: Payment) -> bool:
    """Отправить попытку в Kaspi и записать итог. True — деньги списаны."""
    result = await KaspiAutoPayClient().exit(
        parking.plate_number,
        payment.amount,
        parking.id,
        request_id=payment.provider_payment_id,
    )
    payment.error_code = None if result.is_success else result.error_code
    if result.is_success:
        payment.status = PaymentStatus.PAID
        payment.provider_txn_id = result.transaction_id
        payment.paid_at = datetime.now(timezone.utc)
        parking.paid_amount = round((parking.paid_amount or 0.0) + payment.amount, 2)
        logger.info(
            "Kaspi autopay: сессия #%s (%s) списано %.2f (txn=%s)",
            parking.id,
            parking.plate_number,
            payment.amount,
            result.transaction_id,
        )
        return True
    if not result.is_uncertain:
        payment.status = PaymentStatus.FAILED
    logger.info(
        "Kaspi autopay не прошёл для %s: %s", parking.plate_number, result.error_code
    )
    return False


async def handle_recognition_event(
    session: AsyncSession, event: RecognitionEvent, *, confirmed: bool = False
) -> SessionResult:
    """Точка входа: применить событие к парковочным сессиям.

    `confirmed` — номер сверил оператор: порог уверенности и проверку на похожий
    номер (±1 символ) не применяем, иначе событие навсегда осталось бы в очереди.
    """
    if _is_low_confidence(event) and not (confirmed and event.plate_number):
        event.flag = EventFlag.LOW_CONFIDENCE
        logger.info(
            "low_confidence: номер=%s conf=%s → ручная проверка",
            event.plate_number,
            event.confidence,
        )
        return SessionResult("low_confidence")

    if event.direction == Direction.ENTRY:
        return await _handle_entry(session, event, confirmed=confirmed)
    if event.direction == Direction.EXIT:
        return await _handle_exit(session, event, confirmed=confirmed)

    # ТС-7: направление не определено — сессии не трогаем, событие в ручную
    # проверку; оператор назначит ENTRY/EXIT через админку.
    event.flag = EventFlag.UNKNOWN_DIRECTION
    logger.info("direction=UNKNOWN для %s — на ручную проверку", event.plate_number)
    return SessionResult("ignored", detail="direction=UNKNOWN")


async def _open_session(
    session: AsyncSession,
    event: RecognitionEvent,
    gate_id: int | None = None,
    access: AccessEntry | None = None,
) -> ParkingSession:
    """Создать новую активную сессию по событию въезда.

    `access` — эффективная запись списка (зелёный/жёлтый) → метка сессии для
    расчёта оплаты при выезде.
    """
    access_type = None
    free_until = None
    if access is not None:
        if access.list_type == AccessListType.GREEN:
            access_type = AccessType.GREEN
        elif access.list_type == AccessListType.YELLOW:
            access_type = AccessType.YELLOW
            free_until = access.valid_until
    parking = ParkingSession(
        plate_number=event.plate_number,
        status=SessionStatus.ACTIVE,
        entry_time=event.event_time,
        series_started_at=event.event_time,  # якорь окна сдвига (не двигается)
        last_seen=event.event_time,
        entry_event_id=event.id,
        entry_camera_id=event.camera_id,
        gate_id=gate_id,
        access_type=access_type,
        free_until=free_until,
    )
    session.add(parking)
    await session.flush()
    await _autopay_enter(session, parking)
    return parking


async def _handle_entry(
    session: AsyncSession, event: RecognitionEvent, *, confirmed: bool = False
) -> SessionResult:
    gate_id = await _resolve_gate_id(session, event)

    # Списки доступа (итерация 3): красный — не пускаем + сигнал; зелёный/жёлтый —
    # метим сессию для бесплатного/льготного проезда.
    access = await resolve_access(session, event.plate_number, gate_id)
    if access is not None and access.list_type == AccessListType.RED:
        event.flag = EventFlag.ACCESS_DENIED_RED
        await record_alert(
            session,
            AlertKind.RED_LIST,
            plate=event.plate_number,
            gate_id=gate_id,
            message=f"Красный список: {event.plate_number} на шлагбауме {gate_id}",
        )
        logger.warning(
            "ACCESS DENIED (красный список): %s на шлагбауме %s — шлагбаум закрыт, "
            "сигнал ответственному",
            event.plate_number,
            gate_id,
        )
        return SessionResult("access_denied_red", detail="красный список")

    active = await _find_active_at_gate(session, event.plate_number, gate_id)  # type: ignore[arg-type]
    if active is not None:
        window = timedelta(seconds=settings.entry_restart_window_seconds)
        reentry = timedelta(seconds=settings.reentry_new_session_seconds)
        ev_at = _as_aware(event.event_time)
        last = _as_aware(active.last_seen) or _as_aware(active.entry_time)

        # ТС-3: новый въезд спустя большой промежуток = выезд был пропущен.
        # Старую сессию закрываем как auto_closed (на ручную проверку),
        # для машины открываем новую активную.
        if ev_at is not None and last is not None and (ev_at - last) > reentry:
            # Был отказ на выезде за неуплату → долг известен: фиксируем его как
            # unpaid, а не прячем в auto_closed.
            has_debt = (active.price or 0.0) - (active.paid_amount or 0.0) > 0.009
            if has_debt:
                active.status = SessionStatus.UNPAID
                active.exit_time = active.entry_time + timedelta(
                    seconds=active.duration_seconds or 0
                )
            else:
                active.status = SessionStatus.AUTO_CLOSED
            # Снимаем старую сессию с активного индекса ДО вставки новой, иначе
            # частичный уникальный индекс (uq_active_session_plate_gate) отвергнет
            # INSERT — на миг обе были бы active по одному номеру.
            await session.flush()
            logger.warning(
                "ENTRY при зависшей сессии #%s (%s): старая → %s, "
                "открываем новую (пропущенный выезд?)",
                active.id,
                event.plate_number,
                active.status,
            )
            parking = await _open_session(session, event, gate_id, access)
            return SessionResult(
                "reentry_new_session",
                parking.id,
                detail=f"old={active.id} {active.status}",
            )

        return _apply_duplicate_entry(session, event, active, window)

    # ТС-9: точного совпадения нет, но есть активная сессия с номером,
    # отличающимся на 1 символ — возможная ошибка распознавания (O↔0, I↔1).
    # Автоматически ничего не делаем: событие на ручную проверку.
    near = (
        None
        if confirmed
        else await _find_similar_active(session, event.plate_number, gate_id)  # type: ignore[arg-type]
    )
    if near is not None:
        event.flag = EventFlag.POSSIBLE_MISREAD
        logger.warning(
            "possible_misread: ENTRY %s похож на активную сессию #%s (%s) — "
            "ручная проверка",
            event.plate_number,
            near.id,
            near.plate_number,
        )
        return SessionResult(
            "possible_misread", near.id, detail=f"похож на {near.plate_number}"
        )

    # Гонка: пачка ENTRY-событий одного проезда может пройти проверку «активной
    # нет» одновременно. Уникальный индекс не даст создать второй дубль — ловим
    # IntegrityError и до-обрабатываем как обычный дубль въезда.
    try:
        async with session.begin_nested():
            parking = await _open_session(session, event, gate_id, access)
    except IntegrityError:
        window = timedelta(seconds=settings.entry_restart_window_seconds)
        active = await _find_active_at_gate(session, event.plate_number, gate_id)  # type: ignore[arg-type]
        if active is None:
            raise
        logger.warning(
            "ENTRY гонка: параллельно уже создана сессия #%s (%s) — обработано "
            "как дубль",
            active.id,
            event.plate_number,
        )
        return _apply_duplicate_entry(session, event, active, window)

    logger.info("ENTRY: открыта сессия #%s для %s", parking.id, event.plate_number)
    return SessionResult("created", parking.id)


def _apply_duplicate_entry(
    session: AsyncSession,
    event: RecognitionEvent,
    active: ParkingSession,
    window: timedelta,
) -> SessionResult:
    """ТС-2: повторное ENTRY по уже активной сессии — новую не создаём.

    Машина стоит перед шлагбаумом и камера видит её несколько раз подряд —
    стартом сессии считаем ПОСЛЕДНЕЕ событие серии (решение клиента): водитель
    не платит за ожидание снаружи.

    Окно сдвига считаем от ЯКОРЯ серии (первого события), а не от last_seen:
    иначе машина, которую камера видит раз в <window, сдвигала бы старт
    бесконечно — безлимитная бесплатная парковка. С якорем суммарный сдвиг
    ограничен окном (напр. 10 мин от первого события).

    Не сдвигаем, если по сессии уже есть долг (была попытка выезда с недоплатой):
    иначе повторный подъезд к въездной камере обнулял бы накопленный счёт.
    """
    event.flag = EventFlag.DUPLICATE
    ev_at = _as_aware(event.event_time)
    entry = _as_aware(active.entry_time)
    anchor = _as_aware(active.series_started_at) or entry
    has_debt = active.price is not None and active.price > (active.paid_amount or 0)

    if (
        not has_debt
        and ev_at is not None
        and anchor is not None
        and entry is not None
        and entry <= ev_at
        and (ev_at - anchor) <= window
    ):
        active.entry_time = event.event_time
        active.last_seen = event.event_time
        active.entry_event_id = event.id
        if event.camera_id is not None:
            active.entry_camera_id = event.camera_id
        active.entry_adjusted = True
        logger.info(
            "ENTRY дубль: %s → старт сессии сдвинут на последнее событие",
            event.plate_number,
        )
        return SessionResult("entry_restarted", active.id)

    active.last_seen = event.event_time
    logger.info(
        "ENTRY дубль (вне окна/с долгом): %s → обновлён только last_seen",
        event.plate_number,
    )
    return SessionResult("updated_last_seen", active.id)


async def _handle_exit(
    session: AsyncSession, event: RecognitionEvent, *, confirmed: bool = False
) -> SessionResult:
    gate_id = await _resolve_gate_id(session, event)
    active = await _find_active_at_gate(
        session,
        event.plate_number,  # type: ignore[arg-type]
        gate_id,
        lock=True,
    )

    if active is None:
        # Возможно, это повторный EXIT по уже закрытой сессии — гасим в окне дедупа
        recent = await _recently_closed(
            session,
            event.plate_number,  # type: ignore[arg-type]
            event.event_time,
            gate_id,
        )
        if recent is not None:
            recent.last_seen = event.event_time
            event.flag = EventFlag.DUPLICATE  # ТС-2: дубль события
            logger.info("EXIT дубль: %s → игнор", event.plate_number)
            return SessionResult("duplicate_exit", recent.id)

        # ТС-9: активной сессии с таким номером нет, но есть с номером ±1 символ —
        # возможно, OCR ошибся в символе. Чужую сессию не закрываем, на проверку.
        near = (
            None
            if confirmed
            else await _find_similar_active(session, event.plate_number, gate_id)  # type: ignore[arg-type]
        )
        if near is not None:
            event.flag = EventFlag.POSSIBLE_MISREAD
            logger.warning(
                "possible_misread: EXIT %s похож на активную сессию #%s (%s) — "
                "ручная проверка",
                event.plate_number,
                near.id,
                near.plate_number,
            )
            return SessionResult(
                "possible_misread", near.id, detail=f"похож на {near.plate_number}"
            )

        # Выезд без активной сессии (ТЗ §6.2)
        event.flag = EventFlag.EVENT_WITHOUT_SESSION
        logger.warning(
            "event_without_session: выезд %s без активной сессии — уведомить admin",
            event.plate_number,
        )
        return SessionResult("event_without_session")

    entry = _as_aware(active.entry_time)
    exit_at = _as_aware(event.event_time)
    # Выезд раньше въезда — сбитые часы камеры или подмена. Посчитать стоянку
    # нельзя (вышло бы 0 ₸ и бесплатный выезд) — на ручную проверку.
    if entry is not None and exit_at is not None and exit_at < entry:
        event.flag = EventFlag.TIME_MISMATCH
        logger.warning(
            "time_mismatch: EXIT %s раньше въезда сессии #%s — сессия не закрыта",
            event.plate_number,
            active.id,
        )
        return SessionResult("time_mismatch", active.id, detail="выезд раньше въезда")
    if entry is not None and exit_at is not None:
        active.duration_seconds = int((exit_at - entry).total_seconds())
    tariff = await get_active_tariff(session)

    # Цена — через единую price_for_session (зелёный/жёлтый/обычный + клампинг),
    # ту же, что зовёт amount_due: расчёт при выезде и запрос долга совпадают.
    price = price_for_session(active, tariff, event.event_time)
    if tariff is not None or active.access_type == AccessType.GREEN:
        active.price = price
    due = round(price - active.paid_amount, 2)

    # Автосписание Kaspi: пробуем списать долг с привязанной карты ДО отказа.
    # Успех → списание учтено (due=0), сессию выпускаем; иначе — ручная оплата.
    if due > 0.009 and settings.kaspi_autopay_enabled:
        try:
            due = round(due - await _autopay_exit(session, active, due), 2)
        except Exception:  # noqa: BLE001
            logger.exception(
                "Kaspi autopay exit упал для %s — переходим к ручной оплате",
                event.plate_number,
            )

    if due > 0.009:
        # ШЛАГБАУМ ЗАКРЫТ: недоплата. Сессия остаётся активной — ждём (до)оплату.
        active.last_seen = event.event_time
        logger.info(
            "EXIT ЗАПРЕЩЁН #%s (%s): нужна доплата %.0f (цена %.0f, оплачено %.0f)",
            active.id,
            event.plate_number,
            due,
            price,
            active.paid_amount,
        )
        return SessionResult("exit_denied_unpaid", active.id, detail=f"due={due:.0f}")

    # Оплачено (или бесплатно) — выпускаем, шлагбаум открыт
    active.exit_time = event.event_time
    active.last_seen = event.event_time
    active.exit_event_id = event.id
    active.exit_camera_id = event.camera_id
    active.status = SessionStatus.PAID
    logger.info(
        "EXIT #%s (%s): выпущен (цена %.0f, оплачено %.0f)",
        active.id,
        event.plate_number,
        price,
        active.paid_amount,
    )
    return SessionResult("closed", active.id)


# --------------------------------------------------------------------------- #
# HTTP API (задачи Backend #8–14)
# --------------------------------------------------------------------------- #

router = APIRouter(
    prefix="/api/v1",
    tags=["parking-sessions"],
    dependencies=[Depends(require_role(*UserRole.ALL))],
)

# Разрешённые поля сортировки (whitelist — защита от инъекций в order_by)
_SORT_FIELDS = {
    "entry_time": ParkingSession.entry_time,
    "exit_time": ParkingSession.exit_time,
    "duration_seconds": ParkingSession.duration_seconds,
    "plate_number": ParkingSession.plate_number,
}


def _to_out(row: ParkingSession, tariff: Tariff | None = None) -> ParkingSessionOut:
    """Сериализовать сессию + посчитать время стоянки и долг на сейчас."""
    out = ParkingSessionOut.model_validate(row)
    out.amount_due = due_amount(row, tariff)
    if row.status == SessionStatus.ACTIVE and row.entry_time is not None:
        entry = _as_aware(row.entry_time)
        now = datetime.now(timezone.utc)
        out.parked_seconds = int((now - entry).total_seconds())  # type: ignore[operator]
        # ТС-8: активная дольше порога = «зависла» — выводим в админке,
        # автоматически НЕ закрываем (только вручную)
        out.is_stale = out.parked_seconds >= settings.session_stale_after_hours * 3600
    else:
        out.parked_seconds = row.duration_seconds
    return out


@router.get("/parking-sessions", response_model=PaginatedSessions)
async def list_sessions(
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    plate: str | None = Query(
        None, description="Поиск по номеру (частичное совпадение)"
    ),
    status: str | None = Query(
        None, description="active / unpaid / paid / cancelled / whitelist"
    ),
    gate_id: int | None = Query(None, description="Фильтр по шлагбауму/зоне"),
    date_from: date | None = Query(None, description="Фильтр по дате въезда (с)"),
    date_to: date | None = Query(None, description="Фильтр по дате въезда (по)"),
    stale: bool = Query(
        False, description="ТС-8: только зависшие активные (старше порога)"
    ),
    sort: str = Query("entry_time", description="Поле сортировки"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
) -> PaginatedSessions:
    """Список парковочных сессий с фильтрами, сортировкой и пагинацией."""
    conditions: list[ColumnElement[bool]] = []
    if plate:
        # Ищем по канону: в БД хранится нормализованный номер, а оператор может
        # ввести с пробелами/кириллицей.
        conditions.append(
            ParkingSession.plate_number.ilike(f"%{normalize_plate(plate)}%")
        )
    if status:
        conditions.append(ParkingSession.status == status.lower())
    if gate_id is not None:
        conditions.append(ParkingSession.gate_id == gate_id)
    if date_from:
        conditions.append(ParkingSession.entry_time >= day_start(date_from))
    if date_to:
        conditions.append(ParkingSession.entry_time < next_day_start(date_to))
    if stale:
        # ТС-8: активные дольше порога — «зависшие», на ручной разбор
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=settings.session_stale_after_hours
        )
        conditions.append(ParkingSession.status == SessionStatus.ACTIVE)
        conditions.append(ParkingSession.entry_time <= cutoff)

    base = select(ParkingSession)
    for cond in conditions:
        base = base.where(cond)

    total = (
        await session.execute(select(func.count()).select_from(base.subquery()))
    ).scalar_one()

    sort_field = _SORT_FIELDS.get(sort, ParkingSession.entry_time)
    order_by = sort_field.asc() if order == "asc" else sort_field.desc()

    rows = (
        (
            await session.execute(
                base.order_by(order_by).offset((page - 1) * limit).limit(limit)
            )
        )
        .scalars()
        .all()
    )

    tariff = await get_active_tariff(session)
    pages = (total + limit - 1) // limit if total else 0
    return PaginatedSessions(
        items=[_to_out(r, tariff) for r in rows],
        total=total,
        page=page,
        limit=limit,
        pages=pages,
    )


@router.get("/parking-sessions/active", response_model=list[ParkingSessionOut])
async def list_active_sessions(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ParkingSessionOut]:
    """Активные сессии (машины сейчас на парковке)."""
    rows = (
        (
            await session.execute(
                select(ParkingSession)
                .where(ParkingSession.status == SessionStatus.ACTIVE)
                .order_by(ParkingSession.entry_time.desc())
            )
        )
        .scalars()
        .all()
    )
    tariff = await get_active_tariff(session)
    return [_to_out(r, tariff) for r in rows]


@router.get("/parking-sessions/unpaid", response_model=list[ParkingSessionOut])
async def list_unpaid_sessions(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ParkingSessionOut]:
    """Сессии, выехавшие без оплаты (долги)."""
    rows = (
        (
            await session.execute(
                select(ParkingSession)
                .where(ParkingSession.status == SessionStatus.UNPAID)
                .order_by(ParkingSession.exit_time.desc())
            )
        )
        .scalars()
        .all()
    )
    tariff = await get_active_tariff(session)
    return [_to_out(r, tariff) for r in rows]


@router.get("/parking-sessions/{session_id}", response_model=ParkingSessionOut)
async def get_parking_session(
    session_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ParkingSessionOut:
    """Одна парковочная сессия по id."""
    row = await session.get(ParkingSession, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    return _to_out(row, await get_active_tariff(session))


@router.post("/parking-sessions/{session_id}/cancel", response_model=ParkingSessionOut)
async def cancel_session(
    session_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(require_role(UserRole.OPERATOR))],
) -> ParkingSessionOut:
    """Ручное закрытие сессии оператором/админом с аудитом."""
    row = await session.get(ParkingSession, session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    if row.status != SessionStatus.ACTIVE:
        raise HTTPException(
            status_code=400, detail="Отменить можно только активную сессию"
        )
    row.status = SessionStatus.CANCELLED
    await record_audit(
        session, user, "session.cancel", entity="parking_session", entity_id=row.id
    )
    await session.flush()
    # updated_at генерируется БД (onupdate) — подтягиваем в async-контексте,
    # иначе сериализация упрётся в лениво-экспайрнутый атрибут
    await session.refresh(row)
    logger.info("Сессия #%s (%s) отменена вручную", row.id, row.plate_number)
    return _to_out(row)
