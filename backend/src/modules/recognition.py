"""API распознавания: приём событий Hikvision + список событий для админки."""

import asyncio
import json
import logging
import uuid
from datetime import date, datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src import hikvision
from src.config import settings
from src.core.timeutil import day_start, next_day_start
from src.database import get_session
from src.models import (
    Camera,
    CameraStatus,
    Direction,
    EventFlag,
    RecognitionEvent,
    User,
    UserRole,
)
from src.modules import session as session_service
from src.modules.access import normalize_plate
from src.modules.auth import record_audit, require_ingest_source, require_role
from src.schemas import (
    DirectionAssign,
    EventConfirm,
    PaginatedEvents,
    RecognitionEventOut,
)
from src.storage import storage

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["recognition"])


async def _resolve_camera_id(
    session: AsyncSession, camera_name: str | None
) -> int | None:
    """Сопоставить событие с зарегистрированной камерой по имени/IP."""
    if not camera_name:
        return None
    result = await session.execute(
        select(Camera.id).where(
            (Camera.name == camera_name) | (Camera.ip_address == camera_name)
        )
    )
    row = result.first()
    return row[0] if row else None


async def _mark_camera_alive(session: AsyncSession, camera_id: int) -> None:
    """Отметить камеру живой: статус online + время последнего сигнала."""
    camera = await session.get(Camera, camera_id)
    if camera is None:
        return
    camera.status = CameraStatus.ONLINE
    camera.last_seen_at = datetime.now(timezone.utc)


_OPEN = {"created", "entry_restarted", "reentry_new_session", "closed"}
_DENY = {"access_denied_red", "exit_denied_unpaid"}


def _record_decision(
    event: RecognitionEvent, result: session_service.SessionResult
) -> None:
    """Сохранить в событии действие и решение по шлагбауму (open / deny / none).

    Открываем только по свежему событию: досланное после сбоя меняет учёт, но машины
    у шлагбаума уже нет, и открывать его некому.
    """
    event.session_action = result.action
    event.session_id = result.session_id
    at = event.event_time
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    age = abs((datetime.now(timezone.utc) - at).total_seconds())
    if result.action in _DENY:
        event.barrier = "deny"
    elif result.action in _OPEN and age <= settings.barrier_max_event_age_seconds:
        event.barrier = "open"
    else:
        event.barrier = "none"


async def _find_replayed(session: AsyncSession, event_id: str) -> dict[str, object]:
    """Ответ на повтор уже учтённого события; пустой словарь — ключ новый."""
    row = (
        await session.execute(
            select(RecognitionEvent).where(RecognitionEvent.event_id == event_id)
        )
    ).scalar_one_or_none()
    if row is None:
        return {}
    logger.info("Повтор события %s → запись #%s, без действий", event_id, row.id)
    return {
        "status": "replayed",
        "id": row.id,
        "plate_number": row.plate_number,
        "session_action": row.session_action,
        "session_id": row.session_id,
        "barrier": "none",  # повтор никогда не открывает шлагбаум
    }


async def _read_event(request: Request) -> hikvision.ParsedEvent:
    """Разобрать тело запроса от камеры независимо от формата."""
    content_type = request.headers.get("content-type", "")

    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        event = None
        photos: dict[str, tuple[bytes, str]] = {}
        for key, value in form.multi_items():
            # Текстовые части (XML/JSON)
            if isinstance(value, str):
                if value.lstrip().startswith(("<", "{")):
                    if event is not None:
                        raise ValueError("Multiple event parts")
                    event = (
                        hikvision.parse_xml(value)
                        if value.lstrip().startswith("<")
                        else hikvision.parse_json(json.loads(value))
                    )
                continue
            # Файловые части (UploadFile)
            data = await value.read()
            filename = value.filename or key
            if filename.lower().endswith((".xml",)) or data.lstrip().startswith(b"<"):
                if event is not None:
                    raise ValueError("Multiple event parts")
                event = hikvision.parse_xml(data)
            elif (
                filename.lower().endswith(".json")
                or value.content_type == "application/json"
            ):
                if event is not None:
                    raise ValueError("Multiple event parts")
                event = hikvision.parse_json(json.loads(data))
            elif value.content_type and value.content_type.startswith("image/"):
                kind = hikvision.classify_photo(filename)
                photos[kind] = (data, value.content_type)
        if event is None:
            raise ValueError("Missing event part")
        event.photos = photos
        return event

    body = await request.body()
    if content_type.startswith("application/json"):
        return hikvision.parse_json(json.loads(body))

    # По умолчанию пробуем XML
    return hikvision.parse_xml(body)


@router.post(
    "/hikvision/anpr-event",
    status_code=201,
    dependencies=[Depends(require_ingest_source)],
)
async def receive_anpr_event(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, object]:
    """Принять событие распознавания от камеры Hikvision и сохранить его."""
    try:
        event = await _read_event(request)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, "Некорректное событие ANPR") from exc
    logger.info(
        "ANPR событие: номер=%s направление=%s камера=%s",
        event.plate_number,
        event.direction,
        event.camera_name,
    )

    if event.event_id is not None:
        replayed = await _find_replayed(session, event.event_id)
        if replayed:
            return replayed

    # Загрузка фото в MinIO
    vehicle_url = plate_url = None
    prefix = normalize_plate(event.plate_number) or "unknown"
    for kind, (data, ctype) in event.photos.items():
        ext = "jpg" if "jpeg" in ctype or "jpg" in ctype else ctype.split("/")[-1]
        object_name = f"{prefix}/{uuid.uuid4().hex}_{kind}.{ext}"
        # Клиент MinIO синхронный — в поток, чтобы не вешать весь backend
        url = await asyncio.to_thread(storage.upload, object_name, data, ctype)
        if kind == "plate":
            plate_url = url
        else:
            vehicle_url = url

    camera_id = await _resolve_camera_id(session, event.camera_name)
    if camera_id is not None:
        # Событие = доказательство, что камера жива. Иначе статус online не
        # выставлял никто и на дашборде всегда висело «камер онлайн: 0».
        await _mark_camera_alive(session, camera_id)

    # Канонизируем номер один раз здесь — дальше вся логика (сессии, списки,
    # Kaspi) сравнивает уже нормализованный. Сырой текст храним отдельно.
    raw_plate = event.plate_raw if event.plate_raw is not None else event.plate_number
    norm_plate = normalize_plate(event.plate_number) or None

    record = RecognitionEvent(
        plate_number=norm_plate,
        plate_raw=raw_plate,
        direction=event.direction,
        event_time=event.event_time or datetime.now(timezone.utc),
        confidence=event.confidence,
        camera_id=camera_id,
        camera_name=event.camera_name,
        vehicle_photo_url=vehicle_url,
        plate_photo_url=plate_url,
        raw_payload=event.raw_payload,
        flag=EventFlag.LOW_CONFIDENCE
        if event.normalization_status not in (None, "ok", "corrected")
        else None,
        event_id=event.event_id,
    )
    try:
        async with session.begin_nested():
            session.add(record)
    except IntegrityError:
        # Тот же eventId одновременно записал параллельный запрос: уникальный индекс
        # дождался его фиксации — отвечаем как на обычный повтор.
        if event.event_id is None:
            raise
        replayed = await _find_replayed(session, event.event_id)
        if not replayed:
            raise
        return replayed

    # Применить событие к парковочным сессиям (ENTRY/EXIT/дедуп/аномалии)
    result = await session_service.handle_recognition_event(session, record)
    _record_decision(record, result)

    return {
        "status": "ok",
        "id": record.id,
        "plate_number": record.plate_number,
        "session_action": result.action,
        "session_id": result.session_id,
        "barrier": record.barrier,
    }


@router.get(
    "/recognition/events",
    response_model=PaginatedEvents,
    dependencies=[Depends(require_role(*UserRole.ALL))],
)
async def list_events(
    session: Annotated[AsyncSession, Depends(get_session)],
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    plate: str | None = Query(
        None, description="Поиск по номеру (частичное совпадение)"
    ),
    direction: str | None = Query(None, description="ENTRY / EXIT / UNKNOWN"),
    camera_id: int | None = Query(None),
    flag: str | None = Query(
        None,
        description="Фильтр очереди ручной проверки: any (все с флагом) или "
        "конкретный флаг (low_confidence / duplicate / event_without_session / "
        "unknown_direction / possible_misread)",
    ),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
) -> PaginatedEvents:
    """Список событий распознавания с пагинацией и фильтрами (для таблицы в админке)."""
    conditions: list[ColumnElement[bool]] = []
    if plate:
        # В БД номер канонический — приводим и поисковый запрос
        conditions.append(
            RecognitionEvent.plate_number.ilike(f"%{normalize_plate(plate)}%")
        )
    if direction:
        conditions.append(RecognitionEvent.direction == direction.upper())
    if camera_id is not None:
        conditions.append(RecognitionEvent.camera_id == camera_id)
    if flag:
        if flag == "any":
            conditions.append(RecognitionEvent.flag.is_not(None))
        else:
            conditions.append(RecognitionEvent.flag == flag)
    if date_from:
        conditions.append(RecognitionEvent.event_time >= day_start(date_from))
    if date_to:
        conditions.append(RecognitionEvent.event_time < next_day_start(date_to))

    base = select(RecognitionEvent)
    for cond in conditions:
        base = base.where(cond)

    total_stmt = select(func.count()).select_from(base.subquery())
    total = (await session.execute(total_stmt)).scalar_one()

    stmt = (
        base.order_by(RecognitionEvent.event_time.desc())
        .offset((page - 1) * limit)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).scalars().all()

    pages = (total + limit - 1) // limit if total else 0
    return PaginatedEvents(
        items=[RecognitionEventOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        limit=limit,
        pages=pages,
    )


@router.get(
    "/recognition/events/{event_id}",
    response_model=RecognitionEventOut,
    dependencies=[Depends(require_role(*UserRole.ALL))],
)
async def get_event(
    event_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> RecognitionEvent:
    """Одно событие распознавания по id."""
    event = await session.get(RecognitionEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Событие не найдено")
    return event


@router.post("/recognition/events/{event_id}/direction")
async def assign_event_direction(
    event_id: int,
    body: DirectionAssign,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(require_role(UserRole.OPERATOR))],
) -> dict[str, object]:
    """ТС-7: оператор вручную назначает ENTRY/EXIT событию с UNKNOWN.

    После назначения событие проходит обычную обработку сессий (создание/
    закрытие/шлагбаум) — как если бы направление пришло от камеры сразу.
    """
    event = await session.get(RecognitionEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Событие не найдено")
    if event.direction != Direction.UNKNOWN:
        raise HTTPException(
            status_code=400, detail="Направление уже определено у этого события"
        )

    event.direction = body.direction.upper()
    if event.flag != EventFlag.LOW_CONFIDENCE:
        event.flag = None
    result = await session_service.handle_recognition_event(session, event)
    _record_decision(event, result)
    await record_audit(
        session,
        user,
        "event.direction",
        entity="recognition_event",
        entity_id=event.id,
        detail=event.direction,
    )
    return {
        "id": event.id,
        "direction": event.direction,
        "session_action": result.action,
        "session_id": result.session_id,
    }


@router.post("/recognition/events/{event_id}/confirm")
async def confirm_event_plate(
    event_id: int,
    body: EventConfirm,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(require_role(UserRole.OPERATOR))],
) -> dict[str, object]:
    """Оператор сверил номер по фото: применить спорное событие к сессиям.

    Для low_confidence и possible_misread: без этого машина с номером, похожим на
    уже стоящий, так и осталась бы без сессии. Сырой номер камеры не меняем.
    """
    event = await session.get(RecognitionEvent, event_id, with_for_update=True)
    if event is None:
        raise HTTPException(status_code=404, detail="Событие не найдено")
    if event.flag not in (EventFlag.LOW_CONFIDENCE, EventFlag.POSSIBLE_MISREAD):
        raise HTTPException(
            status_code=400, detail="Это событие не ждёт подтверждения номера"
        )
    plate = normalize_plate(body.plate_number)
    if not plate:
        raise HTTPException(status_code=400, detail="В номере нет ни букв, ни цифр")
    if event.direction == Direction.UNKNOWN:
        if body.direction is None:
            raise HTTPException(status_code=400, detail="Укажите направление")
        event.direction = body.direction

    before = event.plate_number
    event.plate_number = plate
    event.flag = None
    result = await session_service.handle_recognition_event(
        session, event, confirmed=True
    )
    _record_decision(event, result)
    await record_audit(
        session,
        user,
        "event.confirm",
        entity="recognition_event",
        entity_id=event.id,
        detail=f"{before} → {plate} ({event.direction})",
    )
    return {
        "id": event.id,
        "plate_number": event.plate_number,
        "session_action": result.action,
        "session_id": result.session_id,
    }
