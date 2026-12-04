"""Метки в выдаче hh (04.12.2026): «кого мы уже знаем» — по номеру резюме hh.

Расширение держит этот список у себя (chrome.storage) и рисует метку в момент,
когда браузер строит страницу выдачи, — без запроса к серверу на каждое
открытие. Иначе метки «появлялись на глазах» через полсекунды после страницы
(владелец: «HR не должны видеть, что метки у них на глазах появляются»).

Готовую подпись метки собирает СЕРВЕР: расширение само не обновляется (zip),
и правка текста здесь доходит до всех без переустановки.

Сверка — только по номеру резюме hh (`hh:resume:<hash>` из `source_url`): в
выдаче нет контактов, а имя без них — не «точно» (тёзки).
"""
import hashlib
import json
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.database import Entity, User, Vacancy, VacancyApplication

# Этапы, на которых с человеком сейчас НЕ работают: «Сейчас у нас» не пишем.
_OFF_STAGES = {"rejected", "withdrawn", "reserve", "dismissed", "quit"}
_HH_PREFIX = "hh:resume:"
_MONTHS = ("янв.", "февр.", "мар.", "апр.", "мая", "июн.",
           "июл.", "авг.", "сент.", "окт.", "нояб.", "дек.")
_MSK = timedelta(hours=3)


def ru_short_date(iso: Optional[str], today: Optional[datetime] = None) -> str:
    """«12 окт.» в этом году, «12 мар. 2025 г.» — в прошлые (как в окне на
    странице резюме). Время в базе — UTC без пояса, день считаем московский."""
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return ""
    d = d.replace(tzinfo=None) + _MSK
    now = (today or datetime.utcnow()) + _MSK
    text = f"{d.day} {_MONTHS[d.month - 1]}"
    return text if d.year == now.year else f"{text} {d.year} г."


def label_for(*, apps: List[dict], rejection: Optional[dict], status: str,
              archived: bool, today: Optional[datetime] = None) -> Tuple[str, str]:
    """(тон, текст) метки. Сначала — работа сейчас, потом отказ, потом «был».
    Тон: live — ведём сейчас, off — отказ/неявка, was — просто был."""
    live = next((a for a in apps if a["stage_key"] not in _OFF_STAGES), None)
    if live:
        return "live", " · ".join(x for x in ("Сейчас у нас", live["stage"], live["recruiter_name"]) if x)
    if rejection:
        head = "Не пришёл(а)" if rejection.get("kind") == "no_show" else "Был отказ"
        when = ru_short_date(rejection.get("date"), today)
        parts = [f"{head} {when}".strip()]
        if rejection.get("vacancy_title"):
            parts.append(f"«{rejection['vacancy_title']}»")
        if rejection.get("recruiter_name"):
            parts.append(rejection["recruiter_name"])
        return "off", " · ".join(parts)
    # Архив ClickUp: его статус ничего не говорит рекрутёру — без хвоста.
    return "was", "Уже был(а) у нас" if archived or not status else f"Уже был(а) у нас · {status}"


def resume_hash(source_key: Optional[str]) -> Optional[str]:
    if source_key and source_key.startswith(_HH_PREFIX):
        return source_key[len(_HH_PREFIX):]
    return None


async def build_known_index(db: AsyncSession, org_id: int, scope) -> Dict[str, list]:
    """{номер резюме hh: [тон, текст]} по всем кандидатам организации со ссылкой
    на hh. Скоуп человека соблюдается: чужие воронки не видны ни в метке, ни
    самим фактом «был у нас» (человека вне скоупа в списке нет).

    Три запроса на всю организацию (ключи — из кэша матчера дублей, заявки,
    отказы), а не по запросу на кандидата."""
    from .duplicate_matcher import load_candidate_keys
    from .hr_stages import STATUS_LABELS, stage_label
    from .prior_rejection import rejections_by_entity, sort_key
    from .vacancy_scope import application_scope_filter, entity_scope_filter

    by_hash: Dict[str, list] = {}
    for item in await load_candidate_keys(db, org_id):
        h = resume_hash(item.keys.get("source_key"))
        if h:
            by_hash.setdefault(h, []).append(item)
    if not by_hash:
        return {}
    ids = sorted({i.entity_id for items in by_hash.values() for i in items})

    status_of: Dict[int, str] = {}
    visible: set = set()
    for chunk in _chunks(ids):
        q = select(Entity.id, Entity.status).where(Entity.id.in_(chunk))
        if scope is not None:
            q = q.where(entity_scope_filter(scope))
        for eid, status in (await db.execute(q)).all():
            visible.add(eid)
            status_of[eid] = status.value if status else "new"

    apps_of: Dict[int, List[dict]] = {}
    owner = func.coalesce(VacancyApplication.created_by, Vacancy.created_by)
    when = func.coalesce(VacancyApplication.last_stage_change_at, VacancyApplication.applied_at)
    cond = application_scope_filter(scope)
    for chunk in _chunks(sorted(visible)):
        q = (
            select(VacancyApplication.entity_id, VacancyApplication.stage, User.name)
            .join(Vacancy, Vacancy.id == VacancyApplication.vacancy_id)
            .outerjoin(User, User.id == owner)
            .where(VacancyApplication.entity_id.in_(chunk), Vacancy.deleted_at.is_(None))
            .order_by(when.desc())
        )
        if cond is not None:
            q = q.where(cond)
        for eid, stage, recruiter in (await db.execute(q)).all():
            key = stage.value if stage else "applied"
            apps_of.setdefault(eid, []).append(
                {"stage_key": key, "stage": stage_label(key), "recruiter_name": recruiter}
            )

    rej = await rejections_by_entity(db, visible, scope_ids=scope)

    out: Dict[str, list] = {}
    for h, items in by_hash.items():
        items = [i for i in items if i.entity_id in visible]
        if not items:
            continue
        # Живая карточка главнее архивной: по ней видно, что с человеком сейчас.
        main = next((i for i in items if not i.is_archived), items[0])
        apps = [a for i in items for a in apps_of.get(i.entity_id, [])]
        rejections = sorted((r for i in items for r in rej.get(i.entity_id, [])), key=sort_key, reverse=True)
        status = status_of.get(main.entity_id, "new")
        out[h] = list(label_for(
            apps=apps, rejection=rejections[0] if rejections else None,
            status=STATUS_LABELS.get(status, status), archived=main.is_archived,
        ))
    return out


def fingerprint(items: Dict[str, list]) -> str:
    """Отпечаток списка: не поменялся — расширение не качает его заново."""
    raw = json.dumps(items, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.md5(raw).hexdigest()


def _chunks(ids: Iterable[int], size: int = 1000):
    ids = list(ids)
    for i in range(0, len(ids), size):
        yield ids[i:i + size]
