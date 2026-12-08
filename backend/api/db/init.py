"""
Database initialization module.

This module handles all database initialization logic including:
- Running migrations
- Adding enum values
- Creating tables
- Setting up default data
"""

import asyncio
import logging
from pathlib import Path

from sqlalchemy import text

from api.utils.db_url import get_sync_database_url
from api.db.migrations import (
    ENUM_DEFINITIONS,
    CHATTYPE_VALUES,
    ROLE_ENUM_VALUES,
    HR_PIPELINE_STAGES,
    CREATE_CALL_RECORDINGS_SQL,
    CALL_RECORDINGS_INDEXES,
    COLUMN_MIGRATIONS,
    CREATE_ENTITY_AI_CONVERSATIONS_SQL,
    ENTITY_AI_CONVERSATIONS_INDEXES,
    CREATE_ENTITY_ANALYSES_SQL,
    ENTITY_ANALYSES_INDEXES,
    CREATE_ORGANIZATIONS_SQL,
    CREATE_ORG_MEMBERS_SQL,
    ORG_MEMBERS_INDEXES,
    MULTI_TENANCY_COLUMNS,
    SMART_CONTEXT_COLUMNS,
    CREATE_DEPARTMENTS_SQL,
    CREATE_DEPARTMENT_MEMBERS_SQL,
    DEPARTMENT_INDEXES,
    DEPARTMENT_COLUMNS,
    ENTITY_TRANSFERS_COLUMNS,
    ENTITY_TRACKING_COLUMNS,
    CREATE_INVITATIONS_SQL,
    INVITATIONS_INDEXES,
    CREATE_VACANCYSTATUS_ENUM,
    CREATE_APPLICATIONSTAGE_ENUM,
    APPLICATIONSTAGE_VALUES,
    CREATE_VACANCIES_SQL,
    VACANCIES_INDEXES,
    CREATE_VACANCY_APPLICATIONS_SQL,
    VACANCY_APPLICATIONS_INDEXES,
    CREATE_ENTITYFILETYPE_ENUM,
    CREATE_ENTITY_FILES_SQL,
    ENTITY_FILES_INDEXES,
    CREATE_DEPARTMENT_FEATURES_SQL,
    DEPARTMENT_FEATURES_INDEXES,
    ROLE_CONVERSIONS,
    SHARED_ACCESS_COLUMNS,
    SHARED_ACCESS_CALL_ID,
    SHARED_ACCESS_VACANCY_ID,
    ENTITY_FILES_ORG_ID,
    ENTITY_TAG_ARCHIVED_AT,
    ENTITY_TAG_COLOR_WIDTH,
    ENTITY_TAG_KIND,
    ENTITY_TAG_SHOW_AT_NAME,
    CREATE_ORG_UNITS_SQL,
    ORG_UNITS_INDEXES,
    EMPLOYEE_ORG_UNIT_COLUMN,
    EMPLOYEE_MANAGER_COLUMN,
)

logger = logging.getLogger("hr-analyzer")


async def run_migration(engine, sql: str, description: str):
    """Run a single migration in its own transaction."""
    try:
        async with engine.begin() as conn:
            await conn.execute(text(sql))
        logger.info(f"Migration OK: {description}")
        return True
    except Exception as e:
        logger.warning(f"Migration failed ({description}): {e}")
        return False


def add_enum_value_sync(enum_name: str, value: str, description: str):
    """Add a value to an existing enum type using psycopg2 with autocommit.

    PostgreSQL requires ALTER TYPE ADD VALUE to run outside of a transaction block.
    We use synchronous psycopg2 with autocommit=True to ensure no transaction wrapping.
    """
    import psycopg2

    try:
        # Get sync database URL for psycopg2
        db_url = get_sync_database_url()

        # Connect with autocommit enabled
        conn = psycopg2.connect(db_url)
        conn.autocommit = True
        try:
            cur = conn.cursor()
            cur.execute(f"ALTER TYPE {enum_name} ADD VALUE IF NOT EXISTS '{value}'")
            cur.close()
            logger.info(f"Enum value OK: {description}")
            return True
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Enum value failed ({description}): {e}")
        return False


async def add_enum_value(engine, enum_name: str, value: str, description: str):
    """Async wrapper for add_enum_value_sync - runs in executor to not block event loop."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, add_enum_value_sync, enum_name, value, description)


async def init_database():
    """Initialize database with separate transactions for each migration."""
    from api.database import engine, AsyncSessionLocal
    from api.models.database import Base
    from api.services.auth import create_superadmin_if_not_exists

    logger.info("=== DATABASE INITIALIZATION START ===")

    # Step 1: Create enum types (each in separate transaction)
    for enum_name, values in ENUM_DEFINITIONS:
        values_str = ', '.join([f"'{v}'" for v in values])
        await run_migration(engine, f"CREATE TYPE {enum_name} AS ENUM ({values_str})", f"Create {enum_name} enum")

    # Step 2: Add enum values to chattype (each in separate transaction)
    for value in CHATTYPE_VALUES:
        await run_migration(engine, f"ALTER TYPE chattype ADD VALUE IF NOT EXISTS '{value}'", f"Add {value} to chattype")

    # Step 2.1: Add sub_admin to role enums (critical for sandbox - moved here to ensure it runs early)
    await run_migration(engine, "ALTER TYPE deptrole ADD VALUE IF NOT EXISTS 'sub_admin'", "Add sub_admin to deptrole enum")
    await run_migration(engine, "ALTER TYPE userrole ADD VALUE IF NOT EXISTS 'sub_admin'", "Add sub_admin to userrole enum")

    # Step 2.2: Add lowercase role values to userrole enum (for migration)
    for role_val in ROLE_ENUM_VALUES:
        await run_migration(engine, f"ALTER TYPE userrole ADD VALUE IF NOT EXISTS '{role_val}'", f"Add {role_val} to userrole enum")

    # Step 2.3: Add HR pipeline stages to entitystatus enum (for Entity.status sync)
    for status_val in HR_PIPELINE_STAGES:
        await run_migration(engine, f"ALTER TYPE entitystatus ADD VALUE IF NOT EXISTS '{status_val}'", f"Add {status_val} to entitystatus enum")

    # Step 2.4: Add archival/terminal statuses present in EntityStatus model but
    # missing from the original PG enum (withdrawn = candidate withdrew, reserve =
    # imported/archived candidates e.g. ClickUp backlog). Without this the enum
    # drifts from the model and INSERTs crash with "invalid input value for enum".
    for status_val in ('withdrawn', 'reserve'):
        await run_migration(engine, f"ALTER TYPE entitystatus ADD VALUE IF NOT EXISTS '{status_val}'", f"Add {status_val} to entitystatus enum")

    # Step 3: Create all tables
    # Таблицы onboarding_* живут в своём модуле — импорт регистрирует их в Base.metadata
    import api.onboarding.models  # noqa: F401
    logger.info("Creating tables with create_all...")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("Tables created successfully")
    except Exception as e:
        logger.error(f"Error creating tables: {e}")
        return

    # Step 3.-1: недостающие колонки — по моделям, сразу после create_all,
    # чтобы разовые шаги ниже уже работали с полными таблицами.
    await add_missing_model_columns(engine)

    # Step 3.-0.5: разовый SQL из переменной BOOTSTRAP_SQL_GZ_B64 (перенос
    # данных в новую базу, когда прямого доступа к ней нет).
    await run_bootstrap_sql_once(engine)

    # Step 3.0: КОЛОНКИ, БЕЗ КОТОРЫХ ПАДАЕТ ВЕСЬ HR-РАЗДЕЛ.
    # create_all выше заводит только недостающие ТАБЛИЦЫ, колонки в уже
    # существующих он не добавляет. 28.09.2026 из-за этого лёг прод: код с
    # vacancy_applications.pinned_entry_key уехал, а колонки не было — SELECT по
    # заявкам валился с UndefinedColumnError, и карточка кандидата, смена этапа
    # и лента перестали работать у всех. ALTER-ы были в start.sh, но в самом
    # конце общего блока: любая ошибка выше — и до них дело не доходило.
    # Здесь каждый идёт своей транзакцией (run_migration), поэтому сосед по
    # списку упасть им не мешает.
    for sql, description in (
        ("ALTER TABLE stage_transitions ADD COLUMN IF NOT EXISTS edited_at TIMESTAMP",
         "stage_transitions.edited_at"),
        ("ALTER TABLE stage_transitions ADD COLUMN IF NOT EXISTS edited_by INTEGER "
         "REFERENCES users(id) ON DELETE SET NULL",
         "stage_transitions.edited_by"),
        ("ALTER TABLE vacancy_applications ADD COLUMN IF NOT EXISTS pinned_entry_key VARCHAR(64)",
         "vacancy_applications.pinned_entry_key"),
        # Скоуп наблюдателя по воронкам (01.10.2026): пусто = ограничения нет,
        # поэтому для всех существующих участников поведение не меняется.
        ("ALTER TABLE org_members ADD COLUMN IF NOT EXISTS scope_vacancy_ids JSON",
         "org_members.scope_vacancy_ids"),
        # Скоуп по этапам (09.11.2026): пусто = ограничения нет.
        ("ALTER TABLE org_members ADD COLUMN IF NOT EXISTS scope_statuses JSON",
         "org_members.scope_statuses"),
        # Задачи из чата (25.09.2026, соседняя ветка работ). Их ALTER-ы лежали
        # в том же хвосте start.sh и на прод не доехали: 28.09 проверка
        # SCHEMA_DRIFT показала, что колонок нет, хотя модель их требует —
        # значит, запросы к задачам падали так же, как вчера падали заявки.
        # Сами таблицы спаслись через create_all, колонки в существующих — нет.
        ("ALTER TABLE project_tasks ADD COLUMN IF NOT EXISTS created_by_bot BOOLEAN DEFAULT false",
         "project_tasks.created_by_bot"),
        ("CREATE INDEX IF NOT EXISTS ix_project_tasks_created_by_bot ON project_tasks (created_by_bot)",
         "индекс project_tasks.created_by_bot"),
        ("ALTER TABLE project_tasks ADD COLUMN IF NOT EXISTS source_chat_id BIGINT",
         "project_tasks.source_chat_id"),
        ("ALTER TABLE project_tasks ADD COLUMN IF NOT EXISTS source_message TEXT",
         "project_tasks.source_message"),
        # Проект чата по умолчанию (12.11.2026, /chatproject): пусто — как было,
        # проект берётся только из текста сообщения.
        ("ALTER TABLE chats ADD COLUMN IF NOT EXISTS project_id INTEGER "
         "REFERENCES projects(id) ON DELETE SET NULL",
         "chats.project_id"),
        ("CREATE INDEX IF NOT EXISTS ix_chats_project_id ON chats (project_id)",
         "индекс chats.project_id"),
        # Иерархия и видимость отделов доски (30.09.2026): песочницы —
        # родительские, команды — дочерние; юниты видны не всем.
        ("ALTER TABLE staff_board_departments ADD COLUMN IF NOT EXISTS kind VARCHAR(10) DEFAULT 'team'",
         "staff_board_departments.kind"),
        ("ALTER TABLE staff_board_departments ADD COLUMN IF NOT EXISTS parent_id INTEGER "
         "REFERENCES staff_board_departments(id) ON DELETE SET NULL",
         "staff_board_departments.parent_id"),
        ("ALTER TABLE staff_board_departments ADD COLUMN IF NOT EXISTS visibility VARCHAR(10) DEFAULT 'all'",
         "staff_board_departments.visibility"),
        ("ALTER TABLE staff_board_departments ADD COLUMN IF NOT EXISTS visible_to JSON DEFAULT '[]'",
         "staff_board_departments.visible_to"),
        # Чат отдела у карточки бота (мит 19.11.2026)
        ("ALTER TABLE onboarding_cases ADD COLUMN IF NOT EXISTS dept_chat_id BIGINT",
         "onboarding_cases.dept_chat_id"),
        # Лиды отдела из оргструктуры вместо /lead (23.11.2026)
        ("ALTER TABLE staff_board_departments ADD COLUMN IF NOT EXISTS org_department_id INTEGER "
         "REFERENCES departments(id) ON DELETE SET NULL",
         "staff_board_departments.org_department_id"),
        ("ALTER TABLE onboarding_cases ADD COLUMN IF NOT EXISTS lead_tg_ids JSON",
         "onboarding_cases.lead_tg_ids"),
        # Передача HR-аккаунтам (api/onboarding/handoff.py): события практика/перевод/стоп,
        # 03.11.2026. Таблица могла появиться в предыдущей версии без этих колонок.
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS practice_date DATE",
         "onboarding_handoffs.practice_date"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS baseline_status VARCHAR(32)",
         "onboarding_handoffs.baseline_status"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS practice_sent_at TIMESTAMP",
         "onboarding_handoffs.practice_sent_at"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS transfer_sent_at TIMESTAMP",
         "onboarding_handoffs.transfer_sent_at"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS stop_sent_at TIMESTAMP",
         "onboarding_handoffs.stop_sent_at"),
        # Сообщение HR «допишите»: удаляется, когда данные появились (06.11.2026)
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS notice_chat_id BIGINT",
         "onboarding_handoffs.notice_chat_id"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS notice_message_id INTEGER",
         "onboarding_handoffs.notice_message_id"),
        # Напоминания HR в первый рабочий день и на 6-й день в отделе (06.11.2026)
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS hr_day1_done BOOLEAN NOT NULL DEFAULT FALSE",
         "onboarding_handoffs.hr_day1_done"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS hr_week_done BOOLEAN NOT NULL DEFAULT FALSE",
         "onboarding_handoffs.hr_week_done"),
        # Аккаунты по этапам (10.11.2026): онбординг-аккаунты, получившие переход, + что доставлено
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS onboarding_account_ids VARCHAR(255)",
         "onboarding_handoffs.onboarding_account_ids"),
        ("ALTER TABLE onboarding_handoffs ADD COLUMN IF NOT EXISTS delivered VARCHAR(255)",
         "onboarding_handoffs.delivered"),
        # Назначения: человек в отделе. Строка доски = назначение, поэтому без
        # таблицы доска не открывается вообще — заводим её здесь, не надеясь
        # на create_all.
        ("""CREATE TABLE IF NOT EXISTS staff_board_placements (
                id SERIAL PRIMARY KEY,
                org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
                entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
                department_id INTEGER NOT NULL REFERENCES staff_board_departments(id) ON DELETE CASCADE,
                extra JSON DEFAULT '{}',
                created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at TIMESTAMP DEFAULT NOW(),
                CONSTRAINT uq_placement_entity_dept UNIQUE (entity_id, department_id)
            )""", "Create staff_board_placements table"),
        ("CREATE INDEX IF NOT EXISTS ix_staff_board_placements_org_id ON staff_board_placements (org_id)",
         "индекс staff_board_placements.org_id"),
        ("CREATE INDEX IF NOT EXISTS ix_staff_board_placements_entity_id ON staff_board_placements (entity_id)",
         "индекс staff_board_placements.entity_id"),
        ("CREATE INDEX IF NOT EXISTS ix_staff_board_placements_department_id ON staff_board_placements (department_id)",
         "индекс staff_board_placements.department_id"),
        # Личные наборы секций доски (07.10.2026): у каждого свой и для каждой
        # вкладки свой. Нет записи — показываем все секции.
        ("""CREATE TABLE IF NOT EXISTS staff_board_status_views (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                scope_key VARCHAR(32) NOT NULL,
                org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
                statuses JSON DEFAULT '[]',
                updated_at TIMESTAMP DEFAULT NOW(),
                PRIMARY KEY (user_id, scope_key)
            )""", "Create staff_board_status_views table"),
        ("CREATE INDEX IF NOT EXISTS ix_staff_board_status_views_org_id ON staff_board_status_views (org_id)",
         "индекс staff_board_status_views.org_id"),
        # Личный набор КОЛОНОК (08.10.2026) — рядом с набором секций.
        ("ALTER TABLE staff_board_status_views ADD COLUMN IF NOT EXISTS column_keys JSON DEFAULT '[]'",
         "staff_board_status_views.column_keys"),
        # Вопросы анкеты на момент ответа (20.10.2026): правка шаблона больше не
        # переписывает подписи в старых ответах и не прячет ответы на удалённые
        # вопросы. Пусто у старых ответов — для них берутся поля шаблона.
        ("ALTER TABLE form_submissions ADD COLUMN IF NOT EXISTS fields_snapshot JSON",
         "form_submissions.fields_snapshot"),
        # Корзина и для «Удалить с воронки» (21.10.2026): что удалено, из какой
        # воронки, чей был кандидат и на каком этапе.
        ("ALTER TABLE deleted_entities ADD COLUMN IF NOT EXISTS kind VARCHAR(20) DEFAULT 'entity'",
         "deleted_entities.kind"),
        ("ALTER TABLE deleted_entities ADD COLUMN IF NOT EXISTS vacancy_id INTEGER",
         "deleted_entities.vacancy_id"),
        ("ALTER TABLE deleted_entities ADD COLUMN IF NOT EXISTS vacancy_title VARCHAR(500)",
         "deleted_entities.vacancy_title"),
        ("ALTER TABLE deleted_entities ADD COLUMN IF NOT EXISTS owner_name VARCHAR(255)",
         "deleted_entities.owner_name"),
        ("ALTER TABLE deleted_entities ADD COLUMN IF NOT EXISTS stage VARCHAR(50)",
         "deleted_entities.stage"),
    ):
        await run_migration(engine, sql, description)

    # Step 3.1: Convert existing uppercase role values to lowercase (critical fix)
    for sql, description in ROLE_CONVERSIONS:
        await run_migration(engine, sql, description)

    # Step 3.2: Add 'vacancy' to resourcetype enum (needed for vacancy sharing)
    await add_enum_value(engine, "resourcetype", "vacancy", "Add vacancy to resourcetype enum")

    # Step 3.3: Add foreign key columns to shared_access for proper cascade delete (critical for sandbox)
    for sql, description in SHARED_ACCESS_COLUMNS:
        await run_migration(engine, sql, description)

    # Step 3.4: Add vacancy_id to shared_access EARLY (critical for vacancy sharing/deletion)
    # This runs early because vacancies table already exists in production
    await run_migration(engine, SHARED_ACCESS_VACANCY_ID[0], SHARED_ACCESS_VACANCY_ID[1])

    # Step 4: Create call_recordings table if not exists (preserves existing data)
    logger.info("=== SETTING UP call_recordings TABLE ===")
    await run_migration(engine, CREATE_CALL_RECORDINGS_SQL, "Create call_recordings table")

    # Create indexes
    for sql, description in CALL_RECORDINGS_INDEXES:
        await run_migration(engine, sql, description)

    logger.info("=== call_recordings TABLE READY ===")

    # Step 4.1: Now add call_id to shared_access (requires call_recordings to exist)
    await run_migration(engine, SHARED_ACCESS_CALL_ID[0], SHARED_ACCESS_CALL_ID[1])

    # Step 5: Other column migrations
    for sql, description in COLUMN_MIGRATIONS:
        await run_migration(engine, sql, description)

    # Entity AI tables
    await run_migration(engine, CREATE_ENTITY_AI_CONVERSATIONS_SQL, "Create entity_ai_conversations table")
    for sql, description in ENTITY_AI_CONVERSATIONS_INDEXES:
        await run_migration(engine, sql, description)

    await run_migration(engine, CREATE_ENTITY_ANALYSES_SQL, "Create entity_analyses table")
    for sql, description in ENTITY_ANALYSES_INDEXES:
        await run_migration(engine, sql, description)

    # Step 6: Multi-tenancy - Organizations
    logger.info("=== SETTING UP MULTI-TENANCY ===")

    # Create enums for organizations
    await run_migration(engine, "CREATE TYPE orgrole AS ENUM ('owner', 'admin', 'member')", "Create orgrole enum")
    await run_migration(engine, "CREATE TYPE subscriptionplan AS ENUM ('free', 'pro', 'enterprise')", "Create subscriptionplan enum")

    # Create organizations table
    await run_migration(engine, CREATE_ORGANIZATIONS_SQL, "Create organizations table")
    await run_migration(engine, "CREATE INDEX IF NOT EXISTS ix_organizations_slug ON organizations(slug)", "Index organizations.slug")

    # Create org_members table
    await run_migration(engine, CREATE_ORG_MEMBERS_SQL, "Create org_members table")
    for sql, description in ORG_MEMBERS_INDEXES:
        await run_migration(engine, sql, description)

    # Add org_id to existing tables
    for sql, description in MULTI_TENANCY_COLUMNS:
        await run_migration(engine, sql, description)

    # Smart context fields for AI analysis
    for sql, description in SMART_CONTEXT_COLUMNS:
        await run_migration(engine, sql, description)

    logger.info("=== MULTI-TENANCY TABLES READY ===")

    # Step 8: Departments
    logger.info("=== SETTING UP DEPARTMENTS ===")

    # Create deptrole enum
    await run_migration(engine, "CREATE TYPE deptrole AS ENUM ('lead', 'member')", "Create deptrole enum")

    # Create departments table
    await run_migration(engine, CREATE_DEPARTMENTS_SQL, "Create departments table")
    await run_migration(engine, CREATE_DEPARTMENT_MEMBERS_SQL, "Create department_members table")
    for sql, description in DEPARTMENT_INDEXES:
        await run_migration(engine, sql, description)

    # Department additional columns
    for sql, description in DEPARTMENT_COLUMNS:
        await run_migration(engine, sql, description)

    # Entity transfers columns
    for sql, description in ENTITY_TRANSFERS_COLUMNS:
        await run_migration(engine, sql, description)

    logger.info("=== DEPARTMENTS TABLES READY ===")

    # Entity transfer tracking columns
    for sql, description in ENTITY_TRACKING_COLUMNS:
        await run_migration(engine, sql, description)

    # Step 8.5: Org units (HR org chart) — изолированная HR-структура
    logger.info("=== SETTING UP ORG UNITS ===")
    await run_migration(engine, CREATE_ORG_UNITS_SQL, "Create org_units table")
    for sql, description in ORG_UNITS_INDEXES:
        await run_migration(engine, sql, description)
    for sql, description in EMPLOYEE_ORG_UNIT_COLUMN:
        await run_migration(engine, sql, description)
    for sql, description in EMPLOYEE_MANAGER_COLUMN:
        await run_migration(engine, sql, description)
    logger.info("=== ORG UNITS READY ===")

    # Step 8: Invitations table
    logger.info("=== SETTING UP INVITATIONS ===")
    await run_migration(engine, CREATE_INVITATIONS_SQL, "Create invitations table")
    for sql, description in INVITATIONS_INDEXES:
        await run_migration(engine, sql, description)

    logger.info("=== INVITATIONS TABLE READY ===")

    # Step 9: Vacancies and Kanban pipeline
    logger.info("=== SETTING UP VACANCIES ===")

    # Create vacancy status enum
    await run_migration(engine, CREATE_VACANCYSTATUS_ENUM, "Create vacancystatus enum")

    # Create application stage enum
    await run_migration(engine, CREATE_APPLICATIONSTAGE_ENUM, "Create applicationstage enum")

    # Add HR Pipeline stages to applicationstage enum (MUST use autocommit - no transaction)
    for value in APPLICATIONSTAGE_VALUES:
        await add_enum_value(engine, "applicationstage", value, f"Add {value} to applicationstage enum")

    # Create vacancies table
    await run_migration(engine, CREATE_VACANCIES_SQL, "Create vacancies table")
    for sql, description in VACANCIES_INDEXES:
        await run_migration(engine, sql, description)

    # Create vacancy_applications table
    await run_migration(engine, CREATE_VACANCY_APPLICATIONS_SQL, "Create vacancy_applications table")
    for sql, description in VACANCY_APPLICATIONS_INDEXES:
        await run_migration(engine, sql, description)

    # Add vacancy_id to shared_access (requires vacancies table to exist)
    await run_migration(engine, SHARED_ACCESS_VACANCY_ID[0], SHARED_ACCESS_VACANCY_ID[1])

    logger.info("=== VACANCIES TABLES READY ===")

    # Step 10: Entity files for document attachments
    logger.info("=== SETTING UP ENTITY FILES ===")

    # Create entity file type enum
    await run_migration(engine, CREATE_ENTITYFILETYPE_ENUM, "Create entityfiletype enum")

    # Create entity_files table
    await run_migration(engine, CREATE_ENTITY_FILES_SQL, "Create entity_files table")
    for sql, description in ENTITY_FILES_INDEXES:
        await run_migration(engine, sql, description)

    # Add org_id column if table exists but column doesn't (for existing deployments)
    await run_migration(engine, ENTITY_FILES_ORG_ID[0], ENTITY_FILES_ORG_ID[1])
    await run_migration(engine, ENTITY_TAG_ARCHIVED_AT[0], ENTITY_TAG_ARCHIVED_AT[1])
    await run_migration(engine, ENTITY_TAG_COLOR_WIDTH[0], ENTITY_TAG_COLOR_WIDTH[1])
    await run_migration(engine, ENTITY_TAG_KIND[0], ENTITY_TAG_KIND[1])
    await run_migration(engine, ENTITY_TAG_SHOW_AT_NAME[0], ENTITY_TAG_SHOW_AT_NAME[1])

    logger.info("=== ENTITY FILES TABLE READY ===")

    # Step 11: Department Features for feature access control
    logger.info("=== SETTING UP DEPARTMENT FEATURES ===")

    # Create department_features table
    await run_migration(engine, CREATE_DEPARTMENT_FEATURES_SQL, "Create department_features table")
    for sql, description in DEPARTMENT_FEATURES_INDEXES:
        await run_migration(engine, sql, description)

    logger.info("=== DEPARTMENT FEATURES TABLE READY ===")

    # Step 11.1: Enable vacancies feature org-wide by default for all organizations
    logger.info("=== ENABLING VACANCIES FEATURE ===")
    try:
        async with engine.begin() as conn:
            # Get all organization IDs
            orgs_result = await conn.execute(text("SELECT id FROM organizations"))
            org_ids = [row[0] for row in orgs_result.fetchall()]

            for org_id in org_ids:
                # Check if vacancies feature already exists for this org (org-wide setting)
                check_result = await conn.execute(
                    text("""
                        SELECT id FROM department_features
                        WHERE org_id = :org_id
                        AND feature_name = 'vacancies'
                        AND department_id IS NULL
                    """),
                    {"org_id": org_id}
                )
                existing = check_result.fetchone()

                if not existing:
                    # Enable vacancies org-wide
                    await conn.execute(
                        text("""
                            INSERT INTO department_features (org_id, department_id, feature_name, enabled, created_at, updated_at)
                            VALUES (:org_id, NULL, 'vacancies', TRUE, NOW(), NOW())
                        """),
                        {"org_id": org_id}
                    )
                    logger.info(f"Enabled vacancies feature for org_id={org_id}")

        logger.info("=== VACANCIES FEATURE ENABLED ===")
    except Exception as e:
        logger.warning(f"Enable vacancies feature: {e}")

    # Step 12: Create superadmin and default organization
    try:
        async with AsyncSessionLocal() as db:
            await create_superadmin_if_not_exists(db)
    except Exception as e:
        logger.warning(f"Superadmin creation: {e}")

    # Step 12: Fix chats with NULL org_id - assign them to the default organization
    logger.info("=== FIXING CHATS WITH NULL ORG_ID ===")
    try:
        async with engine.begin() as conn:
            # Get the first organization (default org)
            result = await conn.execute(text("SELECT id FROM organizations ORDER BY id LIMIT 1"))
            org_row = result.fetchone()
            if org_row:
                default_org_id = org_row[0]
                # Update all chats with NULL org_id
                update_result = await conn.execute(
                    text("UPDATE chats SET org_id = :org_id WHERE org_id IS NULL"),
                    {"org_id": default_org_id}
                )
                logger.info(f"Updated {update_result.rowcount} chats with NULL org_id to org_id={default_org_id}")

                # Also update entities and call_recordings with NULL org_id
                await conn.execute(
                    text("UPDATE entities SET org_id = :org_id WHERE org_id IS NULL"),
                    {"org_id": default_org_id}
                )
                await conn.execute(
                    text("UPDATE call_recordings SET org_id = :org_id WHERE org_id IS NULL"),
                    {"org_id": default_org_id}
                )
    except Exception as e:
        logger.warning(f"Fix NULL org_id: {e}")

    # Теги у ФИО отделены от меток, метки — только сорсеры (21.09.2026), см.
    # services/tags_split.py. Прежний бэкафилл extra_data.headline_tags →
    # метки снят: на проде он давно отработал (всё уже в связях show_at_name,
    # которые этот шаг и переносит), а на каждом старте он возвращал к имени
    # теги, которые рекрутёр оттуда убрал, и воскрешал бы удалённые метки-слова.
    # Некритичен: упасть из-за него старт не должен.
    try:
        from ..services.tags_split import split_tags_and_labels
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await split_tags_and_labels(session)
    except Exception as e:
        logger.warning(f"Tags/labels split failed (non-critical): {e}")

    # Решения «разные люди» из extra_data.dismissed_duplicate_ids → таблица
    # duplicate_pair_decisions (22.09.2026, services/duplicate_decisions.py).
    # Одноразово (отметка в data_migration_marks); сбой старт не роняет —
    # старые списки ещё читаются как запасной источник.
    try:
        from ..services.duplicate_decisions import import_legacy_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await import_legacy_once(session)
    except Exception as e:
        logger.warning(f"Duplicate decisions legacy import failed (non-critical): {e}")

    # support@rabota.by и прочие служебные ящики — не почта кандидата (22.09.2026,
    # services/service_email_cleanup.py). Одноразово, с пересчётом плашек дублей.
    try:
        from ..services.service_email_cleanup import remove_service_emails_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await remove_service_emails_once(session)
    except Exception as e:
        logger.warning(f"Service email cleanup failed (non-critical): {e}")

    # Пометки дубля на удалённые (влитые) карточки — разово снять (22.10.2026,
    # services/duplicate_flags.py); при открытии карточки дубль найдётся заново.
    try:
        from ..services.duplicate_flags import clear_dangling_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await clear_dangling_once(session)
    except Exception as e:
        logger.warning(f"Dangling duplicate flags cleanup failed (non-critical): {e}")

    # hh_b2b и прочие каналы порталов в telegram_usernames — одноразово (22.09.2026).
    try:
        from ..services.service_email_cleanup import remove_junk_telegram_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await remove_junk_telegram_once(session)
    except Exception as e:
        logger.warning(f"Junk telegram cleanup failed (non-critical): {e}")

    # Отдел из карточки → назначения на доске «Статусы» (30.09.2026,
    # services/board_placements.py). Одноразово: строки доски теперь строятся
    # по назначениям, и без переноса у всех, кто уже стоял в отделе, отдел
    # пропал бы из таблицы. Старые ключи в extra_data остаются на месте.
    try:
        from ..services.board_placements import migrate_board_departments_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await migrate_board_departments_once(session)
    except Exception as e:
        logger.warning(f"Board placements migration failed (non-critical): {e}")

    # Журнал действий: строки старше года — удалить (services/audit.py).
    try:
        from ..services.audit import purge_old
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            removed = await purge_old(session)
            await session.commit()
            if removed:
                logger.info(f"AUDIT purge: удалено старых строк журнала: {removed}")
    except Exception as e:
        logger.warning(f"Audit purge failed (non-critical): {e}")

    # Лимиты больничных/семейных: старое умолчание записи 10/3 → 7/2, как
    # показывал кабинет (27.10.2026, services/leave_limits.py). Одноразово.
    try:
        from ..services.leave_limits import align_leave_limits_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await align_leave_limits_once(session)
    except Exception as e:
        logger.warning(f"Leave limits align failed (non-critical): {e}")

    # Заявки людей, которых доска «Штат» перевела в отдел, не сдвинув заявку
    # с «Практики» (20.10.2026, services/board_stage_sync.py). Одноразово.
    try:
        from ..services.board_stage_sync import sync_transferred_applications_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await sync_transferred_applications_once(session)
    except Exception as e:
        logger.warning(f"Board stage sync failed (non-critical): {e}")

    # Статус кандидата за переводом в ЗАКРЫТОЙ воронке, когда открытых нет
    # (08.12.2026, services/closed_funnel_sync.py). Одноразово.
    try:
        from ..services.closed_funnel_sync import sync_closed_funnel_status_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await sync_closed_funnel_status_once(session)
    except Exception as e:
        logger.warning(f"Closed funnel status sync failed (non-critical): {e}")

    # Ментор практики — только тег у ФИО: старый выбор на доске и перенос
    # ClickUp переезжают в теги (16.11.2026, services/practice_mentor.py).
    try:
        from ..services.practice_mentor import migrate_board_mentors_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await migrate_board_mentors_once(session)
    except Exception as e:
        logger.warning(f"Board mentor migration failed (non-critical): {e}")

    # Расхождения «HR на доске ≠ HR в воронке» на проде (16.11.2026,
    # services/hr_conflicts_fix.py). Одноразово.
    try:
        from ..services.hr_conflicts_fix import fix_hr_conflicts_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await fix_hr_conflicts_once(session)
    except Exception as e:
        logger.warning(f"HR conflicts fix failed (non-critical): {e}")

    # Нулевой символ в extra_data карточки роняет поиск у всех (17.11.2026,
    # services/nul_chars.py). На каждом старте: дёшево, а такие строки могли
    # прийти из старого кода или прямой записи в базу.
    try:
        from ..services.nul_chars import clean_entities_nul
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await clean_entities_nul(session)
    except Exception as e:
        logger.warning(f"NUL cleanup failed (non-critical): {e}")

    # Строки «Сменился HR» из лент карточек — смена HR больше не пишется в
    # ленту (Маша, 17.11.2026; services/hr_feed_cleanup.py). Одноразово.
    try:
        from ..services.hr_feed_cleanup import remove_hr_change_rows_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await remove_hr_change_rows_once(session)
    except Exception as e:
        logger.warning(f"HR feed cleanup failed (non-critical): {e}")

    # Задвоенные «Мы уволили» в лентах — до 18.11.2026 увольнение из карточки
    # писало и перевод заявки, и запись-комментарий
    # (services/departure_note_dedup.py). Одноразово.
    try:
        from ..services.departure_note_dedup import dedup_departure_notes_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await dedup_departure_notes_once(session)
    except Exception as e:
        logger.warning(f"Departure note dedup failed (non-critical): {e}")

    # Живые заявки у тех, кого уволили до 20.10.2026: увольнение тогда не
    # закрывало воронки (11.11.2026, services/departed_apps_sync.py). Одноразово.
    try:
        from ..services.departed_apps_sync import close_departed_applications_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await close_departed_applications_once(session)
    except Exception as e:
        logger.warning(f"Departed apps sync failed (non-critical): {e}")

    # «Отказ» после практики/отдела → «Мы уволили» / «Сам уволился» по ленте
    # каждого (27.11.2026, services/departed_rejected_sync.py). Одноразово.
    try:
        from ..services.departed_rejected_sync import relabel_departed_rejected_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await relabel_departed_rejected_once(session)
    except Exception as e:
        logger.warning(f"Departed rejected sync failed (non-critical): {e}")

    # Заявки уволенных в ЗАКРЫТЫХ вакансиях: до 27.11.2026 увольнение их не
    # закрывало (services/departed_closed_vacancy_sync.py). Одноразово.
    try:
        from ..services.departed_closed_vacancy_sync import close_departed_closed_vacancy_apps_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await close_departed_closed_vacancy_apps_once(session)
    except Exception as e:
        logger.warning(f"Departed closed-vacancy sync failed (non-critical): {e}")

    # Случайное «закрыл — открыл» вакансии сделало всех её кандидатов
    # «предыдущей серией» (12.11.2026, services/vacancy_series.py). Одноразово.
    try:
        from ..services.vacancy_series import undo_quick_reopens_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await undo_quick_reopens_once(session)
    except Exception as e:
        logger.warning(f"Vacancy quick reopen undo failed (non-critical): {e}")

    # Объединённые карточки, оставшиеся в «Новых» при закрытых заявках влитой:
    # слияние не пересчитывало статус (11.11.2026, services/merged_status_sync.py).
    try:
        from ..services.merged_status_sync import resettle_merged_new_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await resettle_merged_new_once(session)
    except Exception as e:
        logger.warning(f"Merged status sync failed (non-critical): {e}")

    # Даты отдела собрать в одном месте — у рабочего назначения (13.10.2026,
    # services/board_placements.py). Одноразово: до этого они лежали у каждого
    # назначения своими, и на вкладках у человека выходили разные даты.
    try:
        from ..services.board_placements import merge_team_dates_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await merge_team_dates_once(session)
    except Exception as e:
        logger.warning(f"Board team dates merge failed (non-critical): {e}")

    # Секция «Уволился» отделилась от «Уволен» (10.11.2026): в личных наборах
    # секций, где был «Уволен», дописать её. Одноразово.
    try:
        from ..services.board_placements import split_quit_section_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await split_quit_section_once(session)
    except Exception as e:
        logger.warning(f"Board quit section split failed (non-critical): {e}")

    # Колонка «Причина отказа» на доске (10.11.2026): дописать её в личные
    # наборы колонок, где колонки выбраны явно. Одноразово.
    try:
        from ..services.board_placements import add_rejection_column_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await add_rejection_column_once(session)
    except Exception as e:
        logger.warning(f"Board rejection column failed (non-critical): {e}")

    # Отделы доски — к списку владельца (09.11.2026, services/board_catalog.py):
    # похожие переименовать, недостающие создать. Одноразово.
    try:
        from ..services.board_catalog import canonize_board_departments_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await canonize_board_departments_once(session)
    except Exception as e:
        logger.warning(f"Board departments canon failed (non-critical): {e}")

    # Метка «HR: Имя» в карточке для уже назначенных на доске (20.10.2026,
    # services/board_placements.py). Одноразово: PATCH доски пишет её сам, но у
    # тех, кому HR поставили раньше, в карточке её нет.
    try:
        from ..services.board_placements import backfill_board_hr_tags_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await backfill_board_hr_tags_once(session)
    except Exception as e:
        logger.warning(f"Board HR tags backfill failed (non-critical): {e}")

    # Контакты из шапки уже сохранённых резюме (22.09.2026) — одноразово.
    try:
        from ..services.resume_contacts import backfill_resume_contacts_once
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await backfill_resume_contacts_once(session)
    except Exception as e:
        logger.warning(f"Resume contacts backfill failed (non-critical): {e}")

    # JSON карточек, записанный кодами «з», — в буквы, иначе поиск по
    # комментариям его не видит (05.11.2026, services/json_unescape.py).
    try:
        from ..services.json_unescape import unescape_entity_json
        from ..database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            await unescape_entity_json(session)
    except Exception as e:
        logger.warning(f"JSON unescape failed (non-critical): {e}")

    # Последним шагом сверяем модели с базой: если какая-то колонка так и не
    # доехала, это видно в логе деплоя сразу, а не по жалобам рекрутёров.
    await check_schema_drift(engine)

    logger.info("=== DATABASE INITIALIZATION COMPLETE ===")


async def add_missing_model_columns(engine) -> list[str]:
    """Добавить в существующие таблицы колонки моделей, которых нет в базе.

    27.10.2026: база productHR в Saturn поднялась старой цепочкой alembic —
    users, entities и др. создались в старом виде, а create_all колонки в уже
    созданные таблицы не добавляет. SCHEMA_DRIFT насчитал 5 таблиц, вход падал
    на users.telegram_bind_token. Теперь недостающее дописывается само.

    Только ADD COLUMN IF NOT EXISTS: ничего не удаляем, не переименовываем и не
    меняем тип существующих колонок. Каждая колонка — своей транзакцией
    (run_migration), упавшая не мешает соседям. NOT NULL без значения по
    умолчанию на непустой таблице не встанет — тогда колонка добавляется без
    NOT NULL (модель всё равно пишет значение сама). Маркер SCHEMA_HEAL.
    """
    from sqlalchemy.schema import CreateColumn
    from api.models.database import Base

    added: list[str] = []
    try:
        async with engine.begin() as conn:
            rows = await conn.execute(text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public'"
            ))
            actual: dict[str, set[str]] = {}
            for table_name, column_name in rows:
                actual.setdefault(table_name, set()).add(column_name)
    except Exception as e:
        logger.warning(f"SCHEMA_HEAL: не удалось прочитать колонки базы: {e}")
        return added

    for table in Base.metadata.sorted_tables:
        have = actual.get(table.name)
        if not have:
            continue
        for column in table.columns:
            if column.name in have:
                continue
            column_sql = str(CreateColumn(column).compile(dialect=engine.dialect))
            references = ""
            for fk in column.foreign_keys:
                target = fk.column
                references = f' REFERENCES "{target.table.name}" ("{target.name}")'
                if fk.ondelete:
                    references += f" ON DELETE {fk.ondelete}"
            base_sql = f'ALTER TABLE "{table.name}" ADD COLUMN IF NOT EXISTS {column_sql}{references}'
            description = f"SCHEMA_HEAL {table.name}.{column.name}"
            ok = await run_migration(engine, base_sql, description)
            if not ok and " NOT NULL" in column_sql:
                ok = await run_migration(
                    engine, base_sql.replace(" NOT NULL", "", 1),
                    f"{description} (без NOT NULL)",
                )
            if not ok:
                continue
            added.append(f"{table.name}.{column.name}")
            if column.index:
                await run_migration(
                    engine,
                    f'CREATE INDEX IF NOT EXISTS "ix_{table.name}_{column.name}" '
                    f'ON "{table.name}" ("{column.name}")',
                    f"{description} index",
                )

    if added:
        logger.warning("SCHEMA_HEAL: добавлены колонки — %s", ", ".join(added))
    return added


async def run_bootstrap_sql_once(engine) -> bool:
    """Выполнить один раз SQL из переменной окружения BOOTSTRAP_SQL_GZ_B64.

    27.10.2026: в базу productHR в Saturn нужно было перенести HR-команду из
    Энцеладуса, а прямого доступа к базе у роли нет — Reset, Upload и терминал
    Saturn молча отказывают. Доступ есть у самого бэкенда, поэтому SQL
    (gzip + base64) кладётся в переменную, бэкенд выполняет его при старте.

    Защиты:
    - одна транзакция: упал любой оператор — не применилось ничего;
    - отметка в data_migration_marks по хешу SQL: тот же SQL второй раз не
      выполняется, переменную после переноса удаляют;
    - отказ, если в базе уже есть кандидаты (entities): это не первичное
      наполнение, и затирать живые данные такой SQL не должен.
    Маркер BOOTSTRAP_SQL.
    """
    import base64
    import gzip
    import hashlib
    import os

    raw = os.environ.get("BOOTSTRAP_SQL_GZ_B64", "").strip()
    if not raw:
        return False
    try:
        sql = gzip.decompress(base64.b64decode(raw)).decode("utf-8")
    except Exception as e:
        logger.error(f"BOOTSTRAP_SQL: не удалось раскодировать переменную: {e}")
        return False

    key = "bootstrap_sql:" + hashlib.sha256(sql.encode("utf-8")).hexdigest()[:16]
    try:
        async with engine.begin() as conn:
            done = await conn.execute(
                text("SELECT 1 FROM data_migration_marks WHERE key = :key"), {"key": key}
            )
            if done.first():
                logger.info("BOOTSTRAP_SQL: %s уже выполнен, переменную можно удалить", key)
                return False
            candidates = (await conn.execute(text("SELECT count(*) FROM entities"))).scalar()
            if candidates:
                logger.error(
                    "BOOTSTRAP_SQL: отказ — в базе уже %s кандидатов, разовый SQL "
                    "только для пустой базы", candidates,
                )
                return False
            raw_conn = await conn.get_raw_connection()
            await raw_conn.driver_connection.execute(sql)
            await conn.execute(
                text("INSERT INTO data_migration_marks (key, applied_at) VALUES (:key, now())"),
                {"key": key},
            )
    except Exception as e:
        logger.error(f"BOOTSTRAP_SQL: не выполнен, ничего не изменилось: {e}")
        return False

    logger.warning("BOOTSTRAP_SQL: %s выполнен, переменную BOOTSTRAP_SQL_GZ_B64 можно удалить", key)
    return True


async def check_schema_drift(engine) -> list[str]:
    """Сверить колонки моделей с тем, что реально есть в базе.

    28.09.2026: код с новой колонкой уехал на прод, а колонки в базе не
    оказалось — SQLAlchemy перечисляет ВСЕ поля модели в каждом SELECT, поэтому
    любой запрос к заявкам падал целиком, и у рекрутёров перестали открываться
    карточки и двигаться кандидаты. В логе деплоя при этом было тихо.

    Теперь при старте пишем явное «в таблице X нет колонок: …» с маркером
    SCHEMA_DRIFT. Ничего не чиним и не роняем приложение: задача — чтобы такая
    рассинхронизация была видна в логе деплоя, а не в чате с рекрутёрами.
    """
    from api.models.database import Base

    missing: list[str] = []
    try:
        async with engine.begin() as conn:
            rows = await conn.execute(text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public'"
            ))
            actual: dict[str, set[str]] = {}
            for table_name, column_name in rows:
                actual.setdefault(table_name, set()).add(column_name)

        for table in Base.metadata.sorted_tables:
            have = actual.get(table.name)
            # Таблицы вообще нет — это другой случай (её заводит create_all),
            # и отдельная строка в логе тут только зашумит.
            if not have:
                continue
            gone = [c.name for c in table.columns if c.name not in have]
            if gone:
                missing.append(f"{table.name}: {', '.join(sorted(gone))}")

        if missing:
            for row in missing:
                logger.error("SCHEMA_DRIFT: в базе нет колонок — %s", row)
            logger.error(
                "SCHEMA_DRIFT: таблиц с расхождением — %s. Запросы к ним будут "
                "падать целиком (UndefinedColumnError), пока колонки не заведут.",
                len(missing),
            )
        else:
            logger.info("SCHEMA_DRIFT: расхождений нет, все колонки моделей есть в базе")
    except Exception as e:
        logger.warning(f"SCHEMA_DRIFT: проверку выполнить не удалось: {e}")
    return missing


def run_alembic_migrations_sync():
    """Run Alembic migrations synchronously on startup."""
    import subprocess

    backend_dir = Path(__file__).parent.parent.parent

    try:
        # First try 'head' (single head expected)
        result = subprocess.run(
            ["alembic", "upgrade", "head"],
            cwd=backend_dir,
            capture_output=True,
            text=True,
            timeout=60
        )

        if result.returncode == 0:
            logger.info("Alembic migrations applied successfully")
            if result.stdout:
                for line in result.stdout.strip().split('\n'):
                    if line:
                        logger.info(f"  {line}")
        elif "Multiple head" in result.stderr:
            # Fallback: if multiple heads, try 'heads' to apply all
            logger.warning("Multiple Alembic heads detected, trying 'heads'...")
            result = subprocess.run(
                ["alembic", "upgrade", "heads"],
                cwd=backend_dir,
                capture_output=True,
                text=True,
                timeout=60
            )
            if result.returncode == 0:
                logger.info("Alembic migrations applied (multiple heads)")
            else:
                logger.error(f"Alembic: {result.stderr or 'unknown error'}")
        else:
            logger.warning(f"Alembic: {result.stderr or 'unknown error'}")
    except FileNotFoundError:
        logger.warning("Alembic not found in PATH, skipping migrations")
    except subprocess.TimeoutExpired:
        logger.error("Alembic migration timed out")
    except Exception as e:
        logger.warning(f"Alembic migration skipped: {e}")

    # Safety net: ensure critical columns exist even if migration failed
    _ensure_critical_columns()


def _ensure_critical_columns():
    """Ensure critical columns exist in the database, even if alembic migration failed."""
    import psycopg2
    try:
        db_url = get_sync_database_url()
        conn = psycopg2.connect(db_url)
        conn.autocommit = True
        cur = conn.cursor()
        for table, column, col_type in [
            ("vacancies", "custom_stages", "JSONB"),
            ("vacancies", "kanban_card_fields", "JSONB"),
            ("vacancy_applications", "interview_summary", "TEXT"),
            ("vacancy_applications", "compatibility_score", "JSONB"),
            ("vacancy_applications", "created_by", "INTEGER"),
            ("vacancy_applications", "stage_order", "INTEGER DEFAULT 0"),
        ]:
            cur.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name=%s AND column_name=%s",
                (table, column)
            )
            if not cur.fetchone():
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
                logger.info(f"Safety net: added {column} column to {table}")
        cur.close()
        conn.close()
    except Exception as e:
        logger.warning(f"Safety net column check failed: {e}")
