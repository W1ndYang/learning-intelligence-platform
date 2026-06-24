import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


BUSINESS_SCHEMA_VERSION = 1


MIGRATION_V1_SQL = """
CREATE TABLE IF NOT EXISTS people (
    person_id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_type TEXT NOT NULL
        CHECK (person_type IN (
            'student', 'teaching_teacher', 'academic_admin', 'other'
        )),
    organization_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    can_handle_new_groups INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (person_type, organization_id)
);

CREATE INDEX IF NOT EXISTS idx_people_type_status
    ON people(person_type, status);

CREATE TABLE IF NOT EXISTS feishu_identities (
    identity_id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL,
    app_id TEXT NOT NULL,
    open_id TEXT NOT NULL,
    union_id TEXT,
    tenant_key TEXT,
    display_name TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (person_id) REFERENCES people(person_id),
    UNIQUE (app_id, open_id),
    UNIQUE (app_id, union_id)
);

CREATE INDEX IF NOT EXISTS idx_feishu_identity_person
    ON feishu_identities(person_id, status);

CREATE TABLE IF NOT EXISTS roster_import_runs (
    import_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL
        CHECK (status IN ('success', 'failed')),
    inserted_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    errors_json TEXT NOT NULL DEFAULT '[]',
    imported_by TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_onboarding_cases (
    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_type TEXT NOT NULL
        CHECK (case_type IN (
            'new_chat', 'legacy_completion', 'membership_change'
        )),
    chat_id TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN (
            'pending_sync', 'pending_confirmation', 'blocked_roster',
            'blocked_conflict', 'confirmed', 'cancelled', 'failed'
        )),
    trigger_event_id TEXT,
    operator_open_id TEXT,
    assigned_person_id INTEGER,
    assigned_open_id TEXT,
    member_snapshot_json TEXT NOT NULL DEFAULT '[]',
    candidate_json TEXT NOT NULL DEFAULT '{}',
    card_version INTEGER NOT NULL DEFAULT 1,
    last_card_message_id TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY (chat_id) REFERENCES chats(chat_id),
    FOREIGN KEY (assigned_person_id) REFERENCES people(person_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_open_onboarding_case
    ON chat_onboarding_cases(chat_id, case_type)
    WHERE status IN (
        'pending_sync', 'pending_confirmation', 'blocked_roster',
        'blocked_conflict', 'failed'
    );

CREATE INDEX IF NOT EXISTS idx_onboarding_status_time
    ON chat_onboarding_cases(status, updated_at);

CREATE TABLE IF NOT EXISTS student_chat_assignments (
    assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_person_id INTEGER NOT NULL,
    chat_id TEXT NOT NULL,
    assignment_role TEXT NOT NULL DEFAULT 'primary'
        CHECK (assignment_role = 'primary'),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    confirmed_by_person_id INTEGER,
    confirmed_by_open_id TEXT,
    confirmed_by_name TEXT NOT NULL,
    onboarding_case_id INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (student_person_id) REFERENCES people(person_id),
    FOREIGN KEY (chat_id) REFERENCES chats(chat_id),
    FOREIGN KEY (confirmed_by_person_id) REFERENCES people(person_id),
    FOREIGN KEY (onboarding_case_id) REFERENCES chat_onboarding_cases(case_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_student_chat_student
    ON student_chat_assignments(student_person_id)
    WHERE status = 'active';

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_student_chat_chat
    ON student_chat_assignments(chat_id)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS student_teacher_assignments (
    assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_person_id INTEGER NOT NULL,
    teacher_person_id INTEGER NOT NULL,
    chat_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    onboarding_case_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (student_person_id) REFERENCES people(person_id),
    FOREIGN KEY (teacher_person_id) REFERENCES people(person_id),
    FOREIGN KEY (chat_id) REFERENCES chats(chat_id),
    FOREIGN KEY (onboarding_case_id) REFERENCES chat_onboarding_cases(case_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_student_teacher
    ON student_teacher_assignments(student_person_id)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS student_admin_assignments (
    assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_person_id INTEGER NOT NULL,
    admin_person_id INTEGER NOT NULL,
    chat_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    onboarding_case_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (student_person_id) REFERENCES people(person_id),
    FOREIGN KEY (admin_person_id) REFERENCES people(person_id),
    FOREIGN KEY (chat_id) REFERENCES chats(chat_id),
    FOREIGN KEY (onboarding_case_id) REFERENCES chat_onboarding_cases(case_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_student_admin
    ON student_admin_assignments(student_person_id)
    WHERE status = 'active';

CREATE TABLE IF NOT EXISTS card_deliveries (
    delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    card_version INTEGER NOT NULL,
    recipient_person_id INTEGER,
    recipient_open_id TEXT NOT NULL,
    message_id TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'sent', 'failed', 'superseded')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES chat_onboarding_cases(case_id),
    FOREIGN KEY (recipient_person_id) REFERENCES people(person_id)
);

CREATE INDEX IF NOT EXISTS idx_card_delivery_case
    ON card_deliveries(case_id, card_version, status);

CREATE TABLE IF NOT EXISTS business_audit (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    actor_person_id INTEGER,
    actor_open_id TEXT,
    actor_name TEXT,
    before_json TEXT,
    after_json TEXT,
    occurred_at TEXT NOT NULL,
    FOREIGN KEY (actor_person_id) REFERENCES people(person_id)
);

CREATE INDEX IF NOT EXISTS idx_business_audit_entity_time
    ON business_audit(entity_type, entity_id, occurred_at);

CREATE TABLE IF NOT EXISTS message_processing (
    message_id TEXT PRIMARY KEY,
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'processed', 'failed')),
    normalized_text TEXT,
    structured_json TEXT NOT NULL DEFAULT '{}',
    parser_version TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    processed_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (message_id) REFERENCES messages(message_id)
);
"""


def utc_stamp() -> str:
    return datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")


def backup_legacy_database(path: Path) -> Path | None:
    """Create one online backup before the first versioned migration."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    source = sqlite3.connect(path)
    try:
        has_tables = source.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
        ).fetchone()
        has_migrations = source.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type='table' AND name='schema_migrations'
            """
        ).fetchone()
        if not has_tables or has_migrations:
            return None
        backup_dir = path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        target = backup_dir / f"{path.stem}-pre-migration-v1-{utc_stamp()}.db"
        destination = sqlite3.connect(target)
        try:
            source.backup(destination)
        finally:
            destination.close()
        return target
    finally:
        source.close()


def _app_id_for_chat(connection: sqlite3.Connection, chat_id: str) -> str:
    row = connection.execute(
        """
        SELECT app_id
        FROM events
        WHERE chat_id = ? AND app_id IS NOT NULL AND app_id != ''
        ORDER BY received_at DESC
        LIMIT 1
        """,
        (chat_id,),
    ).fetchone()
    if row and row[0]:
        return str(row[0])
    return os.getenv("FEISHU_APP_ID", "").strip() or "legacy-unknown-app"


def _audit(
    connection: sqlite3.Connection,
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    actor_name: str,
    after: Any,
    occurred_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO business_audit (
            entity_type, entity_id, action, actor_name,
            after_json, occurred_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            entity_type,
            entity_id,
            action,
            actor_name,
            json.dumps(after, ensure_ascii=False, sort_keys=True),
            occurred_at,
        ),
    )


def migrate_legacy_bindings(
    connection: sqlite3.Connection, timestamp: str
) -> None:
    table = connection.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='student_bindings'
        """
    ).fetchone()
    if not table:
        return
    rows = connection.execute(
        """
        SELECT *
        FROM student_bindings
        WHERE status = 'confirmed'
        ORDER BY binding_id
        """
    ).fetchall()
    for binding in rows:
        organization_id = str(binding["student_id"])
        name = str(binding["external_name"] or organization_id)
        connection.execute(
            """
            INSERT INTO people (
                person_type, organization_id, name, status,
                can_handle_new_groups, notes, created_at, updated_at
            )
            VALUES ('student', ?, ?, 'active', 0, ?, ?, ?)
            ON CONFLICT(person_type, organization_id) DO UPDATE SET
                name = COALESCE(NULLIF(people.name, ''), excluded.name),
                updated_at = excluded.updated_at
            """,
            (
                organization_id,
                name,
                "从旧 student_bindings 自动迁移",
                timestamp,
                timestamp,
            ),
        )
        person_id = int(
            connection.execute(
                """
                SELECT person_id FROM people
                WHERE person_type = 'student' AND organization_id = ?
                """,
                (organization_id,),
            ).fetchone()[0]
        )
        app_id = _app_id_for_chat(connection, str(binding["chat_id"]))
        connection.execute(
            """
            INSERT INTO feishu_identities (
                person_id, app_id, open_id, tenant_key, display_name,
                status, first_seen_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
            ON CONFLICT(app_id, open_id) DO NOTHING
            """,
            (
                person_id,
                app_id,
                binding["external_member_id"],
                binding["external_tenant_key"],
                binding["external_name"],
                timestamp,
                timestamp,
            ),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO student_chat_assignments (
                student_person_id, chat_id, status, valid_from,
                confirmed_by_name, notes, created_at, updated_at
            )
            VALUES (?, ?, 'active', ?, ?, ?, ?, ?)
            """,
            (
                person_id,
                binding["chat_id"],
                binding["confirmed_at"] or timestamp,
                binding["confirmed_by"],
                "从旧 student_bindings 自动迁移",
                timestamp,
                timestamp,
            ),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO chat_onboarding_cases (
                case_type, chat_id, status, member_snapshot_json,
                candidate_json, card_version, error_code, error_message,
                created_at, updated_at
            )
            VALUES (
                'legacy_completion', ?, 'blocked_roster', '[]', '{}', 1,
                'roster_required', '需通过名册补全教学老师和负责教务',
                ?, ?
            )
            """,
            (binding["chat_id"], timestamp, timestamp),
        )
        _audit(
            connection,
            entity_type="student",
            entity_id=organization_id,
            action="legacy_binding_migrated",
            actor_name="system",
            after={
                "student_person_id": person_id,
                "chat_id": binding["chat_id"],
                "external_member_id": binding["external_member_id"],
            },
            occurred_at=timestamp,
        )


def apply_business_migrations(
    connection: sqlite3.Connection, timestamp: str
) -> list[int]:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied = {
        int(row[0])
        for row in connection.execute(
            "SELECT version FROM schema_migrations"
        ).fetchall()
    }
    new_versions: list[int] = []
    if 1 not in applied:
        connection.executescript(MIGRATION_V1_SQL)
        migrate_legacy_bindings(connection, timestamp)
        connection.execute(
            """
            INSERT INTO schema_migrations(version, name, applied_at)
            VALUES (1, 'central_database_phase_one', ?)
            """,
            (timestamp,),
        )
        new_versions.append(1)
    return new_versions
