"""Gate Service — шлагбаумы/зоны (итерация 1).

Фундамент под списки доступа и шлагбаум 2-го уровня: камеры и сессии
привязываются к шлагбауму, учёт раздельный по зонам.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.database import get_session
from src.models import AccessEntry, Gate, User, UserRole
from src.modules.auth import record_audit, require_role
from src.schemas import GateCreate, GateOut, GateUpdate

router = APIRouter(
    prefix="/api/v1",
    tags=["gates"],
    dependencies=[Depends(require_role(*UserRole.ALL))],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[User, Depends(require_role(UserRole.ADMIN))]


async def get_default_gate(session: AsyncSession) -> Gate | None:
    """Первый активный шлагбаум (для мест, где зона явно не указана)."""
    result = await session.execute(
        select(Gate).where(Gate.is_active.is_(True)).order_by(Gate.level, Gate.id)
    )
    return result.scalars().first()


@router.get("/gates", response_model=list[GateOut])
async def list_gates(session: SessionDep) -> list[GateOut]:
    """Список шлагбаумов."""
    result = await session.execute(select(Gate).order_by(Gate.level, Gate.id))
    return [GateOut.model_validate(g) for g in result.scalars().all()]


@router.post("/gates", response_model=GateOut, status_code=201)
async def create_gate(
    payload: GateCreate, session: SessionDep, user: AdminDep
) -> GateOut:
    """Создать шлагбаум."""
    gate = Gate(**payload.model_dump())
    session.add(gate)
    await session.flush()
    await record_audit(
        session, user, "gate.create", entity="gate", entity_id=gate.id, detail=gate.name
    )
    await session.refresh(gate)
    return GateOut.model_validate(gate)


@router.get("/gates/{gate_id}", response_model=GateOut)
async def get_gate(gate_id: int, session: SessionDep) -> GateOut:
    """Один шлагбаум по id."""
    gate = await session.get(Gate, gate_id)
    if gate is None:
        raise HTTPException(status_code=404, detail="Шлагбаум не найден")
    return GateOut.model_validate(gate)


@router.put("/gates/{gate_id}", response_model=GateOut)
async def update_gate(
    gate_id: int, payload: GateUpdate, session: SessionDep, user: AdminDep
) -> GateOut:
    """Обновить шлагбаум (частично — только переданные поля)."""
    gate = await session.get(Gate, gate_id)
    if gate is None:
        raise HTTPException(status_code=404, detail="Шлагбаум не найден")
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(gate, field, value)
    await record_audit(
        session,
        user,
        "gate.update",
        entity="gate",
        entity_id=gate.id,
        detail=",".join(sorted(data)),
    )
    await session.flush()
    await session.refresh(gate)
    return GateOut.model_validate(gate)


@router.delete("/gates/{gate_id}", status_code=204)
async def delete_gate(gate_id: int, session: SessionDep, user: AdminDep) -> None:
    """Удалить шлагбаум (камеры/сессии остаются, gate_id → NULL).

    С записями списков не удаляем: каскад молча стёр бы и красный список.
    """
    gate = await session.get(Gate, gate_id)
    if gate is None:
        raise HTTPException(status_code=404, detail="Шлагбаум не найден")
    entries = (
        await session.execute(
            select(func.count())
            .select_from(AccessEntry)
            .where(AccessEntry.gate_id == gate_id)
        )
    ).scalar_one()
    if entries:
        raise HTTPException(
            status_code=409,
            detail=f"На шлагбауме {entries} записей списков доступа — "
            "сначала перенесите или удалите их",
        )
    await record_audit(
        session, user, "gate.delete", entity="gate", entity_id=gate.id, detail=gate.name
    )
    await session.delete(gate)
