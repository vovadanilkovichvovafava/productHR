"""Разовое выравнивание статуса за переводами в закрытых воронках
(services/closed_funnel_sync.py, 08.12.2026 — Max Krupenko у Эльвиры)."""
from datetime import datetime, timedelta

from api.models.database import (
    ApplicationStage, DataMigrationMark, Entity, EntityStatus, EntityType,
    StageTransition, Vacancy, VacancyApplication, VacancyStatus,
)
from api.services.closed_funnel_sync import SYNC_MARK, sync_closed_funnel_status_once

T0 = datetime(2026, 11, 3, 10, 0)          # получил «Интервью с HR»
T1 = datetime(2026, 12, 5, 12, 0)          # отказ в закрытой воронке


async def _person(db, org, user, *, status=EntityStatus.practice, notes=None):
    e = Entity(org_id=org.id, name="Max", type=EntityType.candidate, status=status,
               created_by=user.id, created_at=T0 - timedelta(days=30),
               extra_data={"notes": notes or []})
    db.add(e)
    await db.commit()
    return e


async def _app(db, org, user, e, stage, vstatus, *, moved_at=T1, transition=True):
    v = Vacancy(org_id=org.id, created_by=user.id, title="Growth Manager", status=vstatus,
                salary_currency="RUB", created_at=T0, updated_at=T0)
    db.add(v)
    await db.commit()
    a = VacancyApplication(vacancy_id=v.id, entity_id=e.id, stage=stage, stage_order=1,
                           created_by=user.id, applied_at=T0, last_stage_change_at=moved_at,
                           updated_at=moved_at)
    db.add(a)
    await db.commit()
    db.add(StageTransition(application_id=a.id, entity_id=e.id, from_stage="phone_screen",
                           to_stage="phone_screen", changed_by=user.id, created_at=T0))
    if transition:
        db.add(StageTransition(application_id=a.id, entity_id=e.id, from_stage="phone_screen",
                               to_stage=stage.value, changed_by=user.id, created_at=moved_at))
    await db.commit()
    return a


async def test_rejection_in_closed_funnel_moves_status(db_session, organization, admin_user):
    max_ = await _person(db_session, organization, admin_user)
    await _app(db_session, organization, admin_user, max_, ApplicationStage.rejected, VacancyStatus.closed)

    # Статус поменяли ПОСЛЕ отказа переводом вне воронок — не откатываем.
    later = await _person(db_session, organization, admin_user, notes=[
        {"stage": "practice", "from_status": "rejected", "date": (T1 + timedelta(days=1)).isoformat()},
    ])
    await _app(db_session, organization, admin_user, later, ApplicationStage.rejected, VacancyStatus.closed)

    # Открытая воронка есть — статус по ней.
    with_open = await _person(db_session, organization, admin_user)
    await _app(db_session, organization, admin_user, with_open, ApplicationStage.rejected, VacancyStatus.closed)
    await _app(db_session, organization, admin_user, with_open, ApplicationStage.phone_screen, VacancyStatus.open)

    # Записи о переводе в закрытой нет — не знаем, когда он был.
    silent = await _person(db_session, organization, admin_user)
    await _app(db_session, organization, admin_user, silent, ApplicationStage.rejected, VacancyStatus.closed,
               transition=False)

    # Уволенного не трогаем.
    gone = await _person(db_session, organization, admin_user, status=EntityStatus.dismissed)
    await _app(db_session, organization, admin_user, gone, ApplicationStage.phone_screen, VacancyStatus.closed)

    fixed = await sync_closed_funnel_status_once(db_session)
    assert fixed == [max_.id]
    for e in (max_, later, with_open, silent, gone):
        await db_session.refresh(e)
    assert max_.status == EntityStatus.rejected
    assert later.status == with_open.status == silent.status == EntityStatus.practice
    assert gone.status == EntityStatus.dismissed
    assert await db_session.get(DataMigrationMark, SYNC_MARK) is not None


async def test_runs_once(db_session, organization, admin_user):
    await sync_closed_funnel_status_once(db_session)
    e = await _person(db_session, organization, admin_user)
    await _app(db_session, organization, admin_user, e, ApplicationStage.rejected, VacancyStatus.closed)
    assert await sync_closed_funnel_status_once(db_session) == []
    await db_session.refresh(e)
    assert e.status == EntityStatus.practice
