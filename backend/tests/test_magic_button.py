"""Расширение «Magic Button»: проверка дублей и добавление кандидата (22.10.2026).

Нашлось при проверке расширения на проде: подписи этапов в «Уже в базе» шли из
старого словаря попапа («Практика» вместо «Интервью с HR»), комментарий из
попапа ложился в ленту отдельной строкой без воронки, в удалённую воронку можно
было добавить, а у кандидата без зарплаты стояла валюта «тенге».
"""
from datetime import datetime

import pytest
from sqlalchemy import select

from api.models.database import (
    ApplicationStage, Entity, EntityStatus, EntityType, StageTransition,
    Vacancy, VacancyApplication, VacancyStatus,
)
from api.routes import magic_button
from api.services.auth import create_access_token


def _h(u):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': str(u.id)})}"}


@pytest.fixture(autouse=True)
def no_background(monkeypatch):
    # Фон после ответа (фото с hh, оригинал резюме) открывает свои соединения
    # и ходит в сеть — в тестах не нужен.
    async def noop(*a, **k):
        return None
    monkeypatch.setattr(magic_button, "_download_candidate_photo_eager", noop)
    monkeypatch.setattr(magic_button, "_attach_original_resume_pdf", noop)
    monkeypatch.setattr(magic_button, "_attach_resume_screenshot", noop)


@pytest.fixture
async def funnel(db_session, organization, department, admin_user, org_owner):
    now = datetime.utcnow()
    v = Vacancy(org_id=organization.id, department_id=department.id, created_by=admin_user.id,
                title="Трафик", status=VacancyStatus.open, salary_currency="RUB",
                extra_data={"accepted_by": [admin_user.id]}, created_at=now, updated_at=now)
    db_session.add(v)
    await db_session.commit()
    return v.id


def _payload(**kw):
    data = {"full_name": "Смирнова Анна", "source_url": "https://hh.ru/resume/abc123", "source": "hh.ru"}
    data.update(kw)
    return data


async def test_check_duplicate_sends_russian_labels(client, db_session, organization, admin_user, funnel):
    H = _h(admin_user)
    now = datetime.utcnow()
    e = Entity(org_id=organization.id, name="Смирнова Анна", type=EntityType.candidate,
               status=EntityStatus.practice, email="anna@mail.test", created_by=admin_user.id)
    gone = Vacancy(org_id=organization.id, created_by=admin_user.id, title="Удалённая",
                   status=VacancyStatus.open, salary_currency="RUB", deleted_at=now,
                   created_at=now, updated_at=now)
    db_session.add_all([e, gone])
    await db_session.commit()
    db_session.add_all([
        VacancyApplication(vacancy_id=funnel, entity_id=e.id, stage=ApplicationStage.phone_screen,
                           stage_order=1, applied_at=now, updated_at=now),
        VacancyApplication(vacancy_id=gone.id, entity_id=e.id, stage=ApplicationStage.assessment,
                           stage_order=1, applied_at=now, updated_at=now),
    ])
    await db_session.commit()

    r = await client.post("/api/magic-button/check-duplicate", headers=H,
                          json={"full_name": "Анна Смирнова", "email": "anna@mail.test"})
    assert r.status_code == 200, r.text
    dup = r.json()["duplicates"][0]
    # Значение — сама подпись: попап прошлых версий покажет его как есть.
    assert dup["status"] == "Интервью с HR" and dup["status_key"] == "practice"
    assert [(a["vacancy_title"], a["stage"], a["stage_key"]) for a in dup["applications"]] == [
        ("Трафик", "Интервью с HR", "phone_screen"),
    ]


async def test_comment_goes_into_first_history_row(client, db_session, admin_user, funnel):
    r = await client.post("/api/magic-button/parse", headers=_h(admin_user),
                          json=_payload(vacancy_id=funnel, comment="  Сильный кандидат  "))
    assert r.status_code == 200, r.text
    eid = r.json()["entity_id"]
    e = await db_session.get(Entity, eid)
    await db_session.refresh(e)
    assert not (e.extra_data or {}).get("notes")  # не отдельной заметкой
    rows = (await db_session.execute(
        select(StageTransition).where(StageTransition.entity_id == eid)
    )).scalars().all()
    assert [(t.to_stage, t.comment) for t in rows] == [("applied", "Сильный кандидат")]
    assert e.expected_salary_currency == "RUB"


async def test_without_funnel_comment_is_a_stage_note(client, db_session, admin_user, org_owner):
    r = await client.post("/api/magic-button/parse", headers=_h(admin_user),
                          json=_payload(comment="Позвонить в пятницу",
                                        source_url="https://rabota.by/resume/x1", source="hh.ru"))
    assert r.status_code == 200, r.text
    e = await db_session.get(Entity, r.json()["entity_id"])
    await db_session.refresh(e)
    notes = e.extra_data["notes"]
    assert [(n["text"], n["stage_label"]) for n in notes] == [("Позвонить в пятницу", "Новый")]
    assert e.expected_salary_currency == "BYN"  # rabota.by


async def test_deleted_funnel_is_refused_and_nothing_is_created(client, db_session, organization, admin_user, funnel):
    v = await db_session.get(Vacancy, funnel)
    v.deleted_at = datetime.utcnow()
    await db_session.commit()
    before = (await db_session.execute(select(Entity.id))).scalars().all()

    r = await client.post("/api/magic-button/parse", headers=_h(admin_user), json=_payload(vacancy_id=funnel))
    assert r.status_code == 404
    after = (await db_session.execute(select(Entity.id))).scalars().all()
    assert after == before


async def test_duplicate_found_by_phone_in_other_format(client, db_session, organization, admin_user, org_owner):
    e = Entity(org_id=organization.id, name="Петров Пётр", type=EntityType.candidate,
               status=EntityStatus.new, phone="8 (029) 111-22-33", created_by=admin_user.id)
    db_session.add(e)
    await db_session.commit()
    eid = e.id
    r = await client.post("/api/magic-button/parse", headers=_h(admin_user),
                          json=_payload(full_name="Кандидат", phone="+375 29 111 22 33"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_duplicate"] is True and body["duplicate_info"]["entity_id"] == eid


@pytest.mark.parametrize("text,expected", [
    ("150 000 ₽", (150000, 150000, "RUB")),
    ("от 2 000 Br", (2000, None, "BYN")),
    ("до 3 000 $", (None, 3000, "USD")),
    (None, (None, None, "RUB")),
])
def test_parse_salary(text, expected):
    assert magic_button._parse_salary(text, "https://hh.ru/resume/1") == expected


async def test_extension_version(client, admin_user):
    r = await client.get("/api/extension/version", headers=_h(admin_user))
    assert r.status_code == 200
    assert r.json()["version"].count(".") == 2


JPEG = b"\xff\xd8\xff\xe0" + b"0" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


@pytest.mark.asyncio
@pytest.mark.parametrize("pdf, shot, expected", [
    (b"%PDF-1.4 hh resume", JPEG, "original"),   # PDF с сайта главнее скриншота
    (None, JPEG, "screenshot"),                  # LinkedIn/Хабр — скриншот страницы
    (b"<html>login</html>", PNG, "screenshot"),  # hh вернул страницу входа — скриншот
    (None, b"<html>", None),                     # не картинка — ничего
    (None, None, None),                          # старое расширение — ничего, ИИ не зовём
])
async def test_resume_original_or_screenshot_never_ai(
    client, admin_user, org_owner, monkeypatch, pdf, shot, expected,
):
    """Мария, 16.11 и 30.11.2026: резюме из расширения — оригинал с сайта
    («да, скриншот»), ИИ-резюме не делаем вовсе («оно кривое»)."""
    import base64
    calls = []

    async def original(entity_id, org_id, user_id, pdf_bytes, source):
        calls.append(("original", pdf_bytes, source))

    async def screenshot(entity_id, org_id, user_id, image_bytes, source):
        calls.append(("screenshot", image_bytes, source))

    monkeypatch.setattr(magic_button, "_attach_original_resume_pdf", original)
    monkeypatch.setattr(magic_button, "_attach_resume_screenshot", screenshot)
    assert not hasattr(magic_button, "_generate_resume_files")
    body = _payload(full_name="Оригинал Резюме")
    if pdf is not None:
        body["resume_pdf_base64"] = base64.b64encode(pdf).decode()
    if shot is not None:
        body["resume_screenshot_base64"] = "data:image/jpeg;base64," + base64.b64encode(shot).decode()
    r = await client.post("/api/magic-button/parse", headers=_h(admin_user), json=body)
    assert r.status_code == 200, r.text
    if expected == "original":
        assert calls == [("original", pdf, "hh.ru")]
    elif expected == "screenshot":
        assert calls == [("screenshot", shot, "hh.ru")]
    else:
        assert calls == []


async def test_linkedin_profile_pdf_is_original_not_screenshot(
    client, admin_user, org_owner, monkeypatch, caplog,
):
    """Эльвира, 17.12.2026: с LinkedIn в карточку уходил скриншот страницы, а
    не документ. Расширение 2.6.0 присылает PDF «Сохранить в формате PDF» —
    он кладётся оригиналом, скриншот при этом не нужен. Не взяли — причина
    из расширения в логе MAGIC_RESUME."""
    import base64
    import logging
    calls = []

    async def original(entity_id, org_id, user_id, pdf_bytes, source):
        calls.append(("original", source))

    async def screenshot(entity_id, org_id, user_id, image_bytes, source):
        calls.append(("screenshot", source))

    monkeypatch.setattr(magic_button, "_attach_original_resume_pdf", original)
    monkeypatch.setattr(magic_button, "_attach_resume_screenshot", screenshot)
    pdf = b"%PDF-1.4 linkedin profile"
    body = _payload(full_name="Профиль Линкедин", source="linkedin.com",
                    source_url="https://www.linkedin.com/in/test-profile/")
    body["resume_pdf_base64"] = base64.b64encode(pdf).decode()
    body["resume_screenshot_base64"] = base64.b64encode(b"\xff\xd8\xff shot").decode()
    r = await client.post("/api/magic-button/parse", headers=_h(admin_user), json=body)
    assert r.status_code == 200, r.text
    assert calls == [("original", "linkedin.com")]

    calls.clear()
    body = _payload(full_name="Профиль Без Пдф", source="linkedin.com",
                    source_url="https://www.linkedin.com/in/test-profile-2/")
    body["resume_pdf_note"] = "no-download"
    body["resume_screenshot_base64"] = base64.b64encode(b"\xff\xd8\xff shot").decode()
    with caplog.at_level(logging.INFO):
        r = await client.post("/api/magic-button/parse", headers=_h(admin_user), json=body)
    assert r.status_code == 200, r.text
    assert calls == [("screenshot", "linkedin.com")]
    assert any("no site pdf: no-download" in m for m in caplog.messages)


# ── Окно «Уже был у нас» на странице резюме (04.12.2026) ─────────────────────

async def test_known_candidate_shows_what_happened(client, db_session, organization, admin_user, funnel):
    """Совпало ≥2 признака — окно есть: воронка с этапом и рекрутёром, отказ,
    причины совпадения. И в журнал действий запрос не пишется (это просмотр)."""
    from api.services.audit import should_audit
    now = datetime.utcnow()
    e = Entity(org_id=organization.id, name="Смирнова Анна", type=EntityType.candidate,
               status=EntityStatus.rejected, email="anna@mail.test", created_by=admin_user.id)
    db_session.add(e)
    await db_session.commit()
    db_session.add(VacancyApplication(
        vacancy_id=funnel, entity_id=e.id, stage=ApplicationStage.rejected, stage_order=1,
        applied_at=now, last_stage_change_at=now, updated_at=now, created_by=admin_user.id,
        rejection_reason="Не вышла на связь",
    ))
    await db_session.commit()

    r = await client.post("/api/magic-button/known-candidate", headers=_h(admin_user),
                          json={"full_name": "Анна Смирнова", "email": "anna@mail.test"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["known"] is True
    c = body["candidate"]
    assert c["entity_id"] == e.id and c["archived"] is False
    assert set(c["reasons"]) == {"ФИО", "почта"}
    assert c["added_by"] == admin_user.name
    assert [(a["vacancy_title"], a["stage"], a["recruiter_name"]) for a in c["applications"]] == [
        ("Трафик", "Отказ", admin_user.name),
    ]
    assert c["prior_rejection"]["reason"] == "Не вышла на связь"
    assert should_audit("POST", "/api/magic-button/known-candidate") is False


async def test_known_candidate_needs_sure_match(client, db_session, organization, admin_user, funnel):
    """Один признак (только почта, только ФИО) — тёзки и общие ящики бывают:
    окно само всплывает, поэтому ложной тревоги быть не должно."""
    e = Entity(org_id=organization.id, name="Смирнова Анна", type=EntityType.candidate,
               status=EntityStatus.new, email="anna@mail.test", created_by=admin_user.id)
    db_session.add(e)
    await db_session.commit()
    H = _h(admin_user)
    for payload in ({"full_name": "Петров Пётр", "email": "anna@mail.test"},
                    {"full_name": "Смирнова Анна"}):
        r = await client.post("/api/magic-button/known-candidate", headers=H, json=payload)
        assert r.status_code == 200, r.text
        assert r.json() == {"known": False}, payload


async def test_known_candidate_same_resume_link_is_enough(client, db_session, organization, admin_user, funnel):
    """Та же ссылка на резюме — это та же страница, ошибиться нельзя: окно есть
    даже при скрытых контактах и другом написании имени."""
    e = Entity(org_id=organization.id, name="Anna Smirnova", type=EntityType.candidate,
               status=EntityStatus.new, created_by=admin_user.id,
               extra_data={"source_url": "https://hh.ru/resume/abc123"})
    db_session.add(e)
    await db_session.commit()
    r = await client.post("/api/magic-button/known-candidate", headers=_h(admin_user),
                          json={"full_name": "Кандидат hh.ru/abc123",
                                "source_url": "https://hh.ru/resume/abc123?hhtmFrom=resume_search"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["known"] is True and "ссылка на резюме" in body["candidate"]["reasons"]
    assert body["candidate"]["applications"] == []


async def test_known_candidate_namesake_with_same_mailbox_name(client, db_session, organization, admin_user, funnel):
    """Тёзки с ящиком из ФИО на разных почтовиках: матчер дублей считает это
    «ФИО + почта» (сверяет и имя ящика до «@»), а окно — нет: для него почта
    совпадает только целиком. Плашка в попапе (check-duplicate) не меняется."""
    e = Entity(org_id=organization.id, name="Смирнова Анна", type=EntityType.candidate,
               status=EntityStatus.new, email="smirnova.anna@gmail.com", created_by=admin_user.id)
    db_session.add(e)
    await db_session.commit()
    H = _h(admin_user)
    payload = {"full_name": "Анна Смирнова", "email": "smirnova.anna@mail.ru"}
    r = await client.post("/api/magic-button/known-candidate", headers=H, json=payload)
    assert r.status_code == 200, r.text
    assert r.json() == {"known": False}
    r = await client.post("/api/magic-button/check-duplicate", headers=H, json=payload)
    assert r.json()["is_duplicate"] is True


async def test_known_index_labels_resumes_by_hh_number(client, db_session, organization, admin_user, funnel):
    """Метки в выдаче hh: список «кого знаем» по номеру резюме (ссылка с любого
    поддомена и с параметрами), готовая подпись от сервера, отпечаток, GET — не
    в журнале."""
    from api.services.audit import should_audit
    now = datetime.utcnow()
    rej = Entity(org_id=organization.id, name="Смирнова Анна", type=EntityType.candidate,
                 status=EntityStatus.rejected, created_by=admin_user.id,
                 extra_data={"source_url": "https://almetyevsk.hh.ru/resume/278EF80E00051f52b80039ed1f446c4f45616d?hhtmFrom=chat"})
    live = Entity(org_id=organization.id, name="Петров Пётр", type=EntityType.candidate,
                  status=EntityStatus.practice, created_by=admin_user.id,
                  extra_data={"source_url": "https://hh.ru/resume/f04036e700050b310d0039ed1f494255715735"})
    nohh = Entity(org_id=organization.id, name="Иванов Иван", type=EntityType.candidate,
                  status=EntityStatus.new, created_by=admin_user.id,
                  extra_data={"source_url": "https://career.habr.com/ivanov"})
    db_session.add_all([rej, live, nohh])
    await db_session.commit()
    for e, stage in ((rej, ApplicationStage.rejected), (live, ApplicationStage.phone_screen)):
        db_session.add(VacancyApplication(
            vacancy_id=funnel, entity_id=e.id, stage=stage, stage_order=1,
            applied_at=now, last_stage_change_at=now, updated_at=now, created_by=admin_user.id,
        ))
    await db_session.commit()

    r = await client.get("/api/magic-button/known-index", headers=_h(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    items = body["items"]
    assert set(items) == {"278ef80e00051f52b80039ed1f446c4f45616d", "f04036e700050b310d0039ed1f494255715735"}
    tone, text = items["278ef80e00051f52b80039ed1f446c4f45616d"]
    assert tone == "off" and text.startswith("Был отказ ") and "«Трафик»" in text
    tone, text = items["f04036e700050b310d0039ed1f494255715735"]
    assert tone == "live" and text.startswith("Сейчас у нас · ")

    # Большой список уходит сжатым (httpx разжимает сам, как и fetch расширения).
    async def many(db, org_id, scope):
        return {f"{i:020x}": ["was", "Уже был(а) у нас · Отказ"] for i in range(200)}
    import api.services.known_index as ki
    orig = ki.build_known_index
    ki.build_known_index = many
    try:
        big = await client.get("/api/magic-button/known-index", headers={**_h(admin_user), "Accept-Encoding": "gzip"})
    finally:
        ki.build_known_index = orig
    assert big.headers.get("content-encoding") == "gzip" and len(big.json()["items"]) == 200

    # Список не менялся — заново его не отдаём.
    again = (await client.get(f"/api/magic-button/known-index?fp={body['fp']}", headers=_h(admin_user))).json()
    assert again == {"fp": body["fp"], "same": True}
    assert should_audit("GET", "/api/magic-button/known-index") is False


async def test_known_index_respects_hr_segment_and_scope(client, db_session, organization, admin_user,
                                                         funnel, second_user, org_member, regular_user, org_admin):
    """Сотрудник без HR-раздела не получает ничего; человек со скоупом по воронке
    не видит кандидата из чужой воронки (ни метки, ни факта «был у нас»)."""
    now = datetime.utcnow()
    other = Vacancy(org_id=organization.id, created_by=admin_user.id, title="Продажи",
                    status=VacancyStatus.open, created_at=now, updated_at=now)
    db_session.add(other)
    await db_session.commit()
    mine = Entity(org_id=organization.id, name="А", type=EntityType.candidate, status=EntityStatus.new,
                  created_by=admin_user.id, extra_data={"source_url": "https://hh.ru/resume/aaaaaaaaaaaaaaaaaaaa"})
    alien = Entity(org_id=organization.id, name="Б", type=EntityType.candidate, status=EntityStatus.new,
                   created_by=admin_user.id, extra_data={"source_url": "https://hh.ru/resume/bbbbbbbbbbbbbbbbbbbb"})
    db_session.add_all([mine, alien])
    await db_session.commit()
    for e, v in ((mine, funnel), (alien, other.id)):
        db_session.add(VacancyApplication(
            vacancy_id=v, entity_id=e.id, stage=ApplicationStage.applied, stage_order=1,
            applied_at=now, last_stage_change_at=now, updated_at=now, created_by=admin_user.id,
        ))
    org_admin.scope_vacancy_ids = [funnel]
    await db_session.commit()

    r = await client.get("/api/magic-button/known-index", headers=_h(second_user))
    assert r.status_code == 200 and r.json()["items"] == {}

    items = (await client.get("/api/magic-button/known-index", headers=_h(regular_user))).json()["items"]
    assert set(items) == {"aaaaaaaaaaaaaaaaaaaa"}
    assert items["aaaaaaaaaaaaaaaaaaaa"][0] == "live"

    # То же правило у окна на странице резюме.
    for user, url, known in ((regular_user, "https://hh.ru/resume/bbbbbbbbbbbbbbbbbbbb", False),
                             (regular_user, "https://hh.ru/resume/aaaaaaaaaaaaaaaaaaaa", True),
                             (second_user, "https://hh.ru/resume/aaaaaaaaaaaaaaaaaaaa", False)):
        r = await client.post("/api/magic-button/known-candidate", headers=_h(user),
                              json={"full_name": "", "source_url": url})
        assert r.status_code == 200 and r.json()["known"] is known, (user.id, url, r.text)


def test_known_index_label_texts():
    from api.services.known_index import label_for, ru_short_date
    today = datetime(2026, 12, 4)
    assert ru_short_date("2026-10-12T08:41:00", today) == "12 окт."
    assert ru_short_date("2025-03-12T22:30:00", today) == "13 мар. 2025 г."  # МСК — уже 13-е
    assert label_for(apps=[], rejection={"kind": "no_show", "date": "2025-03-12T10:00:00",
                                         "vacancy_title": "Таргетолог", "recruiter_name": "Настя"},
                     status="Отказ", archived=False, today=today) == (
        "off", "Не пришёл(а) 12 мар. 2025 г. · «Таргетолог» · Настя")
    assert label_for(apps=[{"stage_key": "rejected", "stage": "Отказ", "recruiter_name": "Мария"}],
                     rejection=None, status="Резерв", archived=False) == ("was", "Уже был(а) у нас · Резерв")
    assert label_for(apps=[], rejection=None, status="Новый", archived=True) == ("was", "Уже был(а) у нас")

