"""Вехи следуют за датой выхода в отдел (Эльвира, 01.12.2026).

«Меняю дату старта на нужную — а 2 недели и 3 мес остаются посчитанными от
сегодняшнего дня, всё пересчитываю руками». На проде «2 недели» оказалась
сохранена как ручная, хотя это был прежний автоматический расчёт. Теперь при
смене старта такие вехи снова считаются сами, а вписанные руками другие
даты остаются.
"""
from datetime import datetime

import pytest

from api.models.database import Entity, EntityStatus, EntityType
from api.services.auth import create_access_token


def _h(u):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': str(u.id)})}"}


async def _person(db, org, creator, extra):
    e = Entity(
        org_id=org.id, name="Стартов Семён", type=EntityType.candidate,
        status=EntityStatus.hired, created_by=creator.id,
        created_at=datetime.utcnow(), extra_data=extra,
    )
    db.add(e)
    await db.commit()
    await db.refresh(e)
    return e


@pytest.mark.asyncio
async def test_stale_milestones_follow_new_start(client, db_session, organization, admin_user, org_owner):
    # Как у Димова: старт 01.12 (автодата), «2 недели» сохранена от него же,
    # «1 мес» вписан руками другой датой.
    e = await _person(db_session, organization, admin_user, {
        "department_transfer_date": "2026-12-01",
        "w2_date": "2026-12-15",
        "m1_date": "2027-01-05",
        "cf:3 мес": "2027-03-01",
    })
    r = await client.patch(f"/api/staff-board/rows/{e.id}",
                           json={"department_start_date": "2026-12-03"}, headers=_h(admin_user))
    assert r.status_code == 200, r.text
    row = r.json()
    assert (row["w2"], row["w2_auto"]) == ("2026-12-17", True)
    assert (row["m1"], row["m1_auto"]) == ("2027-01-05", False)   # своё — не трогаем
    assert (row["m3"], row["m3_auto"]) == ("2027-03-03", True)    # ClickUp-расчёт тоже следует
    assert (row["y1"], row["y1_auto"]) == ("2027-12-03", True)


@pytest.mark.asyncio
async def test_milestone_in_same_request_wins(client, db_session, organization, admin_user, org_owner):
    e = await _person(db_session, organization, admin_user, {
        "department_transfer_date": "2026-12-01", "w2_date": "2026-12-15",
    })
    r = await client.patch(f"/api/staff-board/rows/{e.id}",
                           json={"department_start_date": "2026-12-03", "w2": "2026-12-15"},
                           headers=_h(admin_user))
    assert (r.json()["w2"], r.json()["w2_auto"]) == ("2026-12-15", False)


@pytest.mark.asyncio
async def test_other_fields_do_not_reset_milestones(client, db_session, organization, admin_user, org_owner):
    e = await _person(db_session, organization, admin_user, {
        "department_transfer_date": "2026-12-01", "w2_date": "2026-12-15",
    })
    r = await client.patch(f"/api/staff-board/rows/{e.id}",
                           json={"department_start_date": "2026-12-01"}, headers=_h(admin_user))
    assert (r.json()["w2"], r.json()["w2_auto"]) == ("2026-12-15", False)
