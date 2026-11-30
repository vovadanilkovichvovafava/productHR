"""Чем заканчивается работа с кандидатом: «Отказ» или увольнение.

27.11.2026 (Мария): был на практике или в отделе — только «Мы уволили» /
«Сам уволился», «Отказ» недоступен; иначе — только «Отказ».
30.11.2026 (владелец, после «исчез статус отказа» от Влады): «Отказ» нужен
ВСЕГДА — рекрутёры отказывают и на практике. Осталось одно ограничение:
«Мы уволили» / «Сам уволился» — только тем, кто был на практике или в отделе
(уволить того, кто у нас не работал, нельзя). База и доска «Штат» от этого не
расходятся: доска считает по статусам базы, человек с «Отказом» — во вкладке
«Отказ» и не на доске.

Одно правило для окна смены этапа («Все кандидаты» и воронка) и для сервера:
фронт показывает только разрешённое, сервер не пропускает остальное (прямой
запрос или старая вкладка).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.database import Entity, EntityStatus, StageTransition

# «Практика» и «Перешёл в отдел» — одинаковые ключи у статуса и у этапа заявки.
WORKED_STAGES = (EntityStatus.probation.value, EntityStatus.transferred.value)
# Записи ленты, которые бывают только у работавших (переводы с доски «Штат»).
WORKED_NOTE_STAGES = WORKED_STAGES + (EntityStatus.dismissed.value, EntityStatus.quit.value)
# Дата выхода на практику (поле доски «Штат», лежит в карточке).
PRACTICE_START_KEY = "practice_start_date"
# Сам статус уже говорит, что человек работал у нас.
WORKED_STATUSES = {
    EntityStatus.probation, EntityStatus.transferred, EntityStatus.dismissed, EntityStatus.quit,
}
DEPARTED_TARGETS = {EntityStatus.dismissed.value, EntityStatus.quit.value}

NEED_REJECTION = (
    "Кандидат не был на практике и в отделе — выберите «Отказ»"
)


def _status_value(status) -> str:
    return status.value if hasattr(status, "value") else str(status or "")


async def has_worked(db: AsyncSession, entity: Entity) -> bool:
    """Был ли человек на практике или в отделе — по статусу, истории заявок,
    записям ленты (у кандидата вне воронок перевод живёт в notes) и дате выхода
    на практику. До 27.11.2026 это же правило жило в доске «Штат»
    (_reached_staff) — теперь одно место."""
    if entity.status in WORKED_STATUSES:
        return True
    extra = entity.extra_data if isinstance(entity.extra_data, dict) else {}
    if extra.get(PRACTICE_START_KEY):
        return True
    if any(isinstance(n, dict) and n.get("stage") in WORKED_NOTE_STAGES for n in extra.get("notes") or []):
        return True
    return bool((await db.execute(
        select(exists().where(
            StageTransition.entity_id == entity.id,
            StageTransition.to_stage.in_(WORKED_STAGES),
        ))
    )).scalar())


async def exit_status_problem(db: AsyncSession, entity: Entity, target) -> Optional[str]:
    """Текст отказа, если ``target`` (статус кандидата или этап заявки) нельзя
    поставить этому человеку: «Мы уволили» / «Сам уволился» тому, кто не был
    на практике и в отделе. «Отказ» и остальные этапы — всегда можно."""
    value = _status_value(target)
    if value in DEPARTED_TARGETS:
        return None if await has_worked(db, entity) else NEED_REJECTION
    return None
