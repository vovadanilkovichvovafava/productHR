"""Разовое выравнивание статуса за переводами в ЗАКРЫТЫХ воронках (08.12.2026).

Эльвира: «кандидатов на этапе интервью смотрела… висит кандидат с отказом»
(Max Krupenko, воронка «Growth Manager»). Карточка показывает закрытую воронку
как обычную, с «Сменить этап подбора», а общий статус кандидата считался только
по открытым — перевод в закрытой менял заявку и не менял статус. Новые переводы
исправлены в `recompute_entity_status` (ветка `moved_app_ids`); здесь — уже
накопленные.

Трогаем кандидата, только если всё сразу:
- открытых (не закрытых и не удалённых) воронок у него нет;
- в закрытой воронке есть запись истории о переводе на её текущий этап, и
  этот перевод ПОЗЖЕ, чем кандидат получил свой текущий статус (иначе статус
  мог уйти дальше переводом вне воронок — его не откатываем);
- этап закрытой заявки даёт другой статус;
- не уволен / не ушёл сам / не «Перешёл в отдел» (итоги, которые ставит HR).
Сам перевод — тем же `recompute_entity_status`, что и в живом коде. Запись в
историю не пишем: перевод уже записан. Одноразово (data_migration_marks),
каждый — строкой CLOSED_FUNNEL_SYNC в логе. Коммитит.
"""
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.database import (
    DataMigrationMark,
    Entity,
    EntityStatus,
    EntityType,
    StageTransition,
    Vacancy,
    VacancyApplication,
    VacancyStatus,
)

logger = logging.getLogger("hr-analyzer.closed_funnel_sync")

SYNC_MARK = "closed_funnel_status_2026_12_08"
_SKIP = {EntityStatus.dismissed, EntityStatus.quit, EntityStatus.transferred}


def _naive(value) -> Optional[datetime]:
    from .status_dates import _naive_utc
    return _naive_utc(value)


async def sync_closed_funnel_status_once(db: AsyncSession) -> list[int]:
    from ..routes.vacancies.common import STAGE_SYNC_MAP, pick_primary_application, recompute_entity_status
    from .status_dates import status_changed_at_map

    if await db.get(DataMigrationMark, SYNC_MARK) is not None:
        return []

    has_open = (
        select(VacancyApplication.id)
        .join(Vacancy, Vacancy.id == VacancyApplication.vacancy_id)
        .where(
            VacancyApplication.entity_id == Entity.id,
            Vacancy.status != VacancyStatus.closed,
            Vacancy.deleted_at.is_(None),
        )
        .exists()
    )
    has_closed = (
        select(VacancyApplication.id)
        .join(Vacancy, Vacancy.id == VacancyApplication.vacancy_id)
        .where(
            VacancyApplication.entity_id == Entity.id,
            Vacancy.status == VacancyStatus.closed,
            Vacancy.deleted_at.is_(None),
        )
        .exists()
    )
    people = (await db.execute(
        select(Entity).where(
            Entity.type == EntityType.candidate,
            Entity.is_archived.is_not(True),
            Entity.status.notin_(list(_SKIP)),
            has_closed,
            ~has_open,
        )
    )).scalars().all()
    status_at = await status_changed_at_map(db, people)

    fixed: list[tuple[int, str, str, int]] = []
    for entity in people:
        apps = (await db.execute(
            select(VacancyApplication)
            .join(Vacancy, Vacancy.id == VacancyApplication.vacancy_id)
            .where(
                VacancyApplication.entity_id == entity.id,
                Vacancy.status == VacancyStatus.closed,
                Vacancy.deleted_at.is_(None),
            )
        )).scalars().all()
        primary = pick_primary_application(list(apps))
        if primary is None or primary.stage not in STAGE_SYNC_MAP:
            continue
        if STAGE_SYNC_MAP[primary.stage] == entity.status:
            continue
        moved_at = _naive((await db.execute(
            select(func.max(StageTransition.created_at)).where(
                StageTransition.application_id == primary.id,
                StageTransition.to_stage == primary.stage.value,
            )
        )).scalar())
        since = status_at.get(entity.id) or _naive(entity.created_at)
        if moved_at is None or since is None or moved_at <= since:
            continue
        before = entity.status.value
        await recompute_entity_status(db, entity.id, moved_app_ids=[primary.id])
        if entity.status.value != before:
            fixed.append((entity.id, before, entity.status.value, primary.id))

    db.add(DataMigrationMark(key=SYNC_MARK))
    await db.commit()
    for entity_id, before, after, app_id in fixed:
        logger.info(
            "CLOSED_FUNNEL_SYNC: entity=%s %s -> %s (заявка %s в закрытой воронке)",
            entity_id, before, after, app_id,
        )
    logger.info("CLOSED_FUNNEL_SYNC: выровнено %s", len(fixed))
    return [e for e, *_ in fixed]
