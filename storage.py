import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from business_schema import apply_business_migrations, backup_legacy_database


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_DIR / "data" / "feishu.db"
MESSAGE_PARSER_VERSION = "basic-v2"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def parse_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {"raw": value}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def integer_or_none(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def bool_or_none(value: Any) -> int | None:
    if value is None:
        return None
    return 1 if bool(value) else 0


def sender_id(sender: dict[str, Any]) -> tuple[str | None, str | None]:
    direct_id = sender.get("id")
    direct_type = sender.get("id_type")
    if direct_id:
        return str(direct_id), str(direct_type or "") or None
    nested = sender.get("sender_id") or {}
    for id_type in ("open_id", "app_id", "user_id", "union_id"):
        value = nested.get(id_type)
        if value:
            return str(value), id_type
    return None, None


def collect_text_fragments(value: Any) -> list[str]:
    fragments: list[str] = []
    if isinstance(value, str):
        text = value.strip()
        if text:
            fragments.append(text)
    elif isinstance(value, list):
        for item in value:
            fragments.extend(collect_text_fragments(item))
    elif isinstance(value, dict):
        preferred = (
            "text",
            "title",
            "file_name",
            "name",
            "content",
            "href",
        )
        used: set[str] = set()
        for key in preferred:
            if key in value:
                used.add(key)
                fragments.extend(collect_text_fragments(value[key]))
        for key, item in value.items():
            if key not in used and key not in {
                "tag",
                "style",
                "un_escape",
                "language",
                "file_key",
                "image_key",
                "audio_key",
                "video_key",
            }:
                fragments.extend(collect_text_fragments(item))
    return fragments


class Database:
    def __init__(self, path: Path | str = DEFAULT_DB_PATH) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.pre_migration_backup = backup_legacy_database(self.path)
        self.initialize()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def session(self) -> Iterable[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.session() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    event_name TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    tenant_key TEXT,
                    app_id TEXT,
                    chat_id TEXT,
                    message_id TEXT,
                    payload_json TEXT NOT NULL,
                    inserted_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_events_chat_received
                    ON events(chat_id, received_at);
                CREATE INDEX IF NOT EXISTS idx_events_message
                    ON events(message_id);

                CREATE TABLE IF NOT EXISTS chats (
                    chat_id TEXT PRIMARY KEY,
                    name TEXT,
                    external INTEGER,
                    tenant_key TEXT,
                    bot_present INTEGER,
                    active INTEGER NOT NULL DEFAULT 1,
                    raw_json TEXT,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS members (
                    chat_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    member_id_type TEXT,
                    name TEXT,
                    tenant_key TEXT,
                    is_external INTEGER,
                    active INTEGER NOT NULL DEFAULT 1,
                    raw_json TEXT,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (chat_id, member_id),
                    FOREIGN KEY (chat_id) REFERENCES chats(chat_id)
                );

                CREATE INDEX IF NOT EXISTS idx_members_tenant
                    ON members(tenant_key);
                CREATE INDEX IF NOT EXISTS idx_members_external
                    ON members(chat_id, is_external, active);

                CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    chat_id TEXT,
                    msg_type TEXT,
                    create_time_ms INTEGER,
                    update_time_ms INTEGER,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    updated INTEGER NOT NULL DEFAULT 0,
                    recall_time_ms INTEGER,
                    recall_type TEXT,
                    sender_id TEXT,
                    sender_id_type TEXT,
                    sender_type TEXT,
                    sender_tenant_key TEXT,
                    content_json TEXT,
                    raw_json TEXT,
                    source TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (chat_id) REFERENCES chats(chat_id)
                );

                CREATE INDEX IF NOT EXISTS idx_messages_chat_time
                    ON messages(chat_id, create_time_ms);
                CREATE INDEX IF NOT EXISTS idx_messages_sender
                    ON messages(sender_tenant_key, sender_id);
                CREATE INDEX IF NOT EXISTS idx_messages_type
                    ON messages(chat_id, msg_type);

                CREATE TABLE IF NOT EXISTS resources (
                    message_id TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    file_key TEXT NOT NULL,
                    suggested_name TEXT,
                    status TEXT,
                    relative_path TEXT,
                    size INTEGER,
                    error_code INTEGER,
                    error_message TEXT,
                    last_attempt_at TEXT,
                    downloaded_at TEXT,
                    raw_json TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (message_id, resource_type, file_key),
                    FOREIGN KEY (message_id) REFERENCES messages(message_id)
                );

                CREATE INDEX IF NOT EXISTS idx_resources_status
                    ON resources(status);

                CREATE TABLE IF NOT EXISTS sync_state (
                    chat_id TEXT PRIMARY KEY,
                    last_started_at TEXT,
                    last_success_at TEXT,
                    last_start_time INTEGER,
                    last_end_time INTEGER,
                    last_message_count INTEGER,
                    last_error TEXT,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (chat_id) REFERENCES chats(chat_id)
                );

                CREATE TABLE IF NOT EXISTS student_bindings (
                    binding_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    external_member_id TEXT NOT NULL,
                    external_tenant_key TEXT,
                    external_name TEXT,
                    status TEXT NOT NULL DEFAULT 'confirmed'
                        CHECK (status IN ('confirmed', 'inactive')),
                    confirmed_by TEXT NOT NULL,
                    confirmed_at TEXT NOT NULL,
                    notes TEXT,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (chat_id) REFERENCES chats(chat_id),
                    FOREIGN KEY (chat_id, external_member_id)
                        REFERENCES members(chat_id, member_id)
                );

                CREATE UNIQUE INDEX IF NOT EXISTS uq_binding_active_student
                    ON student_bindings(student_id)
                    WHERE status = 'confirmed';
                CREATE UNIQUE INDEX IF NOT EXISTS uq_binding_active_chat
                    ON student_bindings(chat_id)
                    WHERE status = 'confirmed';
                CREATE UNIQUE INDEX IF NOT EXISTS uq_binding_active_external_member
                    ON student_bindings(external_member_id)
                    WHERE status = 'confirmed';

                CREATE TABLE IF NOT EXISTS binding_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    binding_id INTEGER,
                    action TEXT NOT NULL
                        CHECK (action IN ('bind', 'unbind')),
                    student_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    external_member_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT,
                    occurred_at TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    FOREIGN KEY (binding_id) REFERENCES student_bindings(binding_id)
                );

                CREATE INDEX IF NOT EXISTS idx_binding_audit_student_time
                    ON binding_audit(student_id, occurred_at);
                """
            )
            self.applied_migrations = apply_business_migrations(
                connection, now_iso()
            )
            self._backfill_message_processing(connection)

    def _process_message_in_connection(
        self, connection: sqlite3.Connection, message_id: str
    ) -> None:
        timestamp = now_iso()
        try:
            row = connection.execute(
                """
                SELECT message_id, msg_type, content_json, deleted
                FROM messages
                WHERE message_id = ?
                """,
                (message_id,),
            ).fetchone()
            if row is None:
                return
            content = parse_json_object(row["content_json"])
            fragments = collect_text_fragments(content)
            normalized_text = "\n".join(dict.fromkeys(fragments)) or None
            resources = [
                dict(resource)
                for resource in connection.execute(
                    """
                    SELECT resource_type, file_key, suggested_name, status,
                           relative_path, size, error_code, error_message
                    FROM resources
                    WHERE message_id = ?
                    ORDER BY resource_type, file_key
                    """,
                    (message_id,),
                ).fetchall()
            ]
            structured = {
                "message_id": message_id,
                "msg_type": row["msg_type"],
                "deleted": bool(row["deleted"]),
                "content": content,
                "resources": resources,
            }
            connection.execute(
                """
                INSERT INTO message_processing (
                    message_id, status, normalized_text, structured_json,
                    parser_version, attempt_count, last_error,
                    processed_at, updated_at
                )
                VALUES (?, 'processed', ?, ?, ?, 1, NULL, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    status = 'processed',
                    normalized_text = excluded.normalized_text,
                    structured_json = excluded.structured_json,
                    parser_version = excluded.parser_version,
                    attempt_count = message_processing.attempt_count + 1,
                    last_error = NULL,
                    processed_at = excluded.processed_at,
                    updated_at = excluded.updated_at
                """,
                (
                    message_id,
                    normalized_text,
                    json_text(structured),
                    MESSAGE_PARSER_VERSION,
                    timestamp,
                    timestamp,
                ),
            )
        except Exception as error:
            connection.execute(
                """
                INSERT INTO message_processing (
                    message_id, status, structured_json, parser_version,
                    attempt_count, last_error, updated_at
                )
                VALUES (?, 'failed', '{}', ?, 1, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    status = 'failed',
                    attempt_count = message_processing.attempt_count + 1,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    message_id,
                    MESSAGE_PARSER_VERSION,
                    str(error),
                    timestamp,
                ),
            )

    def _backfill_message_processing(
        self, connection: sqlite3.Connection
    ) -> None:
        rows = connection.execute(
            """
            SELECT m.message_id
            FROM messages m
            LEFT JOIN message_processing p ON p.message_id = m.message_id
            WHERE p.message_id IS NULL
               OR p.parser_version != ?
            ORDER BY m.first_seen_at, m.message_id
            """,
            (MESSAGE_PARSER_VERSION,),
        ).fetchall()
        for row in rows:
            self._process_message_in_connection(connection, str(row[0]))

    def retry_failed_message_processing(self, limit: int = 100) -> int:
        if limit <= 0:
            return 0
        with self.session() as connection:
            rows = connection.execute(
                """
                SELECT message_id
                FROM message_processing
                WHERE status = 'failed'
                ORDER BY updated_at
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            for row in rows:
                self._process_message_in_connection(
                    connection, str(row["message_id"])
                )
            return len(rows)

    def ensure_chat(
        self,
        connection: sqlite3.Connection,
        chat_id: str,
        *,
        name: str | None = None,
        external: Any = None,
        tenant_key: str | None = None,
        bot_present: Any = None,
        active: bool = True,
        raw: Any = None,
        updated_at: str | None = None,
    ) -> None:
        timestamp = updated_at or now_iso()
        connection.execute(
            """
            INSERT INTO chats (
                chat_id, name, external, tenant_key, bot_present, active,
                raw_json, first_seen_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                name = COALESCE(excluded.name, chats.name),
                external = COALESCE(excluded.external, chats.external),
                tenant_key = COALESCE(excluded.tenant_key, chats.tenant_key),
                bot_present = COALESCE(excluded.bot_present, chats.bot_present),
                active = excluded.active,
                raw_json = COALESCE(excluded.raw_json, chats.raw_json),
                updated_at = excluded.updated_at
            """,
            (
                chat_id,
                name,
                bool_or_none(external),
                tenant_key,
                bool_or_none(bot_present),
                1 if active else 0,
                json_text(raw) if raw is not None else None,
                timestamp,
                timestamp,
            ),
        )

    def upsert_chat(self, chat: dict[str, Any]) -> None:
        chat_id = str(chat.get("chat_id") or "")
        if not chat_id:
            return
        with self.session() as connection:
            self.ensure_chat(
                connection,
                chat_id,
                name=chat.get("name"),
                external=chat.get("external"),
                tenant_key=chat.get("tenant_key"),
                bot_present=True,
                active=chat.get("chat_status") != "disbanded",
                raw=chat,
                updated_at=chat.get("synced_at") or now_iso(),
            )

    def upsert_member(
        self,
        connection: sqlite3.Connection,
        chat_id: str,
        member: dict[str, Any],
        *,
        active: bool,
        updated_at: str,
    ) -> None:
        member_id = str(
            member.get("member_id")
            or (member.get("user_id") or {}).get("open_id")
            or (member.get("user_id") or {}).get("user_id")
            or ""
        )
        if not member_id:
            return
        member_id_type = (
            member.get("member_id_type")
            or (
                "open_id"
                if (member.get("user_id") or {}).get("open_id")
                else "user_id"
            )
        )
        connection.execute(
            """
            INSERT INTO members (
                chat_id, member_id, member_id_type, name, tenant_key,
                is_external, active, raw_json, first_seen_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, member_id) DO UPDATE SET
                member_id_type = COALESCE(excluded.member_id_type, members.member_id_type),
                name = COALESCE(excluded.name, members.name),
                tenant_key = COALESCE(excluded.tenant_key, members.tenant_key),
                is_external = COALESCE(excluded.is_external, members.is_external),
                active = excluded.active,
                raw_json = excluded.raw_json,
                updated_at = excluded.updated_at
            """,
            (
                chat_id,
                member_id,
                member_id_type,
                member.get("name"),
                member.get("tenant_key"),
                bool_or_none(member.get("is_external")),
                1 if active else 0,
                json_text(member),
                updated_at,
                updated_at,
            ),
        )

    def replace_members(
        self, chat_id: str, members: Iterable[dict[str, Any]]
    ) -> None:
        timestamp = now_iso()
        items = list(members)
        with self.session() as connection:
            self.ensure_chat(connection, chat_id, updated_at=timestamp)
            connection.execute(
                "UPDATE members SET active = 0, updated_at = ? WHERE chat_id = ?",
                (timestamp, chat_id),
            )
            for member in items:
                self.upsert_member(
                    connection,
                    chat_id,
                    member,
                    active=True,
                    updated_at=timestamp,
                )
            chat = connection.execute(
                "SELECT external, active FROM chats WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            if chat and chat["active"] and chat["external"]:
                active_assignment = connection.execute(
                    """
                    SELECT 1
                    FROM student_chat_assignments
                    WHERE chat_id = ? AND status = 'active'
                    """,
                    (chat_id,),
                ).fetchone()
                open_case = connection.execute(
                    """
                    SELECT 1
                    FROM chat_onboarding_cases
                    WHERE chat_id = ?
                      AND status IN (
                        'pending_sync', 'pending_confirmation',
                        'blocked_roster', 'blocked_conflict', 'failed'
                      )
                    """,
                    (chat_id,),
                ).fetchone()
                if not active_assignment and not open_case:
                    self._ensure_onboarding_case_in_connection(
                        connection,
                        chat_id=chat_id,
                        case_type="new_chat",
                        status="pending_confirmation",
                        timestamp=timestamp,
                    )

    def message_values(
        self, message: dict[str, Any], source: str, seen_at: str
    ) -> tuple[Any, ...] | None:
        message_id = str(message.get("message_id") or "")
        if not message_id:
            return None
        sender = message.get("sender") or {}
        sender_value, sender_type_id = sender_id(sender)
        body = message.get("body") or {}
        content = message.get("body_parsed")
        if content is None:
            content = parse_json_object(body.get("content") or message.get("content"))
        return (
            message_id,
            message.get("chat_id"),
            message.get("msg_type") or message.get("message_type"),
            integer_or_none(message.get("create_time")),
            integer_or_none(message.get("update_time")),
            1 if message.get("deleted") else 0,
            1 if message.get("updated") else 0,
            integer_or_none(message.get("recall_time")),
            message.get("recall_type"),
            sender_value,
            sender_type_id,
            sender.get("sender_type"),
            sender.get("tenant_key"),
            json_text(content),
            json_text(message),
            source,
            seen_at,
            seen_at,
        )

    def upsert_message_in_connection(
        self,
        connection: sqlite3.Connection,
        message: dict[str, Any],
        *,
        source: str,
        seen_at: str,
    ) -> None:
        values = self.message_values(message, source, seen_at)
        if values is None:
            return
        chat_id = values[1]
        if chat_id:
            self.ensure_chat(connection, str(chat_id), updated_at=seen_at)
        connection.execute(
            """
            INSERT INTO messages (
                message_id, chat_id, msg_type, create_time_ms, update_time_ms,
                deleted, updated, recall_time_ms, recall_type,
                sender_id, sender_id_type, sender_type, sender_tenant_key,
                content_json, raw_json, source, first_seen_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id) DO UPDATE SET
                chat_id = COALESCE(excluded.chat_id, messages.chat_id),
                msg_type = COALESCE(excluded.msg_type, messages.msg_type),
                create_time_ms = COALESCE(excluded.create_time_ms, messages.create_time_ms),
                update_time_ms = COALESCE(excluded.update_time_ms, messages.update_time_ms),
                deleted = MAX(messages.deleted, excluded.deleted),
                updated = MAX(messages.updated, excluded.updated),
                recall_time_ms = COALESCE(excluded.recall_time_ms, messages.recall_time_ms),
                recall_type = COALESCE(excluded.recall_type, messages.recall_type),
                sender_id = COALESCE(excluded.sender_id, messages.sender_id),
                sender_id_type = COALESCE(excluded.sender_id_type, messages.sender_id_type),
                sender_type = COALESCE(excluded.sender_type, messages.sender_type),
                sender_tenant_key = COALESCE(
                    excluded.sender_tenant_key, messages.sender_tenant_key
                ),
                content_json = CASE
                    WHEN excluded.content_json NOT IN ('{}', 'null')
                    THEN excluded.content_json
                    ELSE messages.content_json
                END,
                raw_json = excluded.raw_json,
                source = CASE
                    WHEN excluded.source = 'history' THEN 'history'
                    WHEN messages.source = 'resource' THEN excluded.source
                    ELSE messages.source
                END,
                updated_at = excluded.updated_at
            """,
            values,
        )
        self._process_message_in_connection(connection, str(values[0]))

    def upsert_messages(
        self, messages: Iterable[dict[str, Any]], source: str = "history"
    ) -> None:
        timestamp = now_iso()
        with self.session() as connection:
            for message in messages:
                self.upsert_message_in_connection(
                    connection,
                    message,
                    source=source,
                    seen_at=message.get("archived_at") or timestamp,
                )

    def upsert_resource(self, entry: dict[str, Any]) -> None:
        message_id = str(entry.get("message_id") or "")
        file_key = str(entry.get("file_key") or "")
        resource_type = str(entry.get("resource_type") or "")
        if not (message_id and file_key and resource_type):
            return
        error = entry.get("error") or {}
        timestamp = now_iso()
        with self.session() as connection:
            self.upsert_message_in_connection(
                connection,
                {"message_id": message_id},
                source="resource",
                seen_at=timestamp,
            )
            connection.execute(
                """
                INSERT INTO resources (
                    message_id, resource_type, file_key, suggested_name,
                    status, relative_path, size, error_code, error_message,
                    last_attempt_at, downloaded_at, raw_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(message_id, resource_type, file_key) DO UPDATE SET
                    suggested_name = COALESCE(
                        excluded.suggested_name, resources.suggested_name
                    ),
                    status = COALESCE(excluded.status, resources.status),
                    relative_path = COALESCE(
                        excluded.relative_path, resources.relative_path
                    ),
                    size = COALESCE(excluded.size, resources.size),
                    error_code = excluded.error_code,
                    error_message = excluded.error_message,
                    last_attempt_at = COALESCE(
                        excluded.last_attempt_at, resources.last_attempt_at
                    ),
                    downloaded_at = COALESCE(
                        excluded.downloaded_at, resources.downloaded_at
                    ),
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    message_id,
                    resource_type,
                    file_key,
                    entry.get("suggested_name"),
                    entry.get("status"),
                    entry.get("path"),
                    integer_or_none(entry.get("size")),
                    integer_or_none(error.get("code")),
                    error.get("msg"),
                    entry.get("last_attempt_at"),
                    entry.get("downloaded_at"),
                    json_text(entry),
                    timestamp,
                ),
            )
            self._process_message_in_connection(connection, message_id)

    def ingest_event(self, record: dict[str, Any]) -> bool:
        payload = record.get("payload")
        if not isinstance(payload, dict):
            payload = {"raw": payload}
        header = payload.get("header") or {}
        event = payload.get("event") or {}
        message = event.get("message") or {}
        event_name = str(record.get("event_name") or header.get("event_type") or "")
        received_at = str(record.get("received_at") or now_iso())
        event_id = str(header.get("event_id") or "")
        if not event_id:
            digest = hashlib.sha256(json_text(record).encode("utf-8")).hexdigest()
            event_id = f"sha256:{digest}"
        chat_id = message.get("chat_id") or event.get("chat_id")
        message_id = message.get("message_id") or event.get("message_id")

        with self.session() as connection:
            cursor = connection.execute(
                """
                INSERT INTO events (
                    event_id, event_name, received_at, tenant_key, app_id,
                    chat_id, message_id, payload_json, inserted_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO NOTHING
                """,
                (
                    event_id,
                    event_name,
                    received_at,
                    header.get("tenant_key"),
                    header.get("app_id"),
                    chat_id,
                    message_id,
                    json_text(payload),
                    now_iso(),
                ),
            )
            if cursor.rowcount == 0:
                return False

            if chat_id:
                bot_present = None
                active = True
                if event_name == "im.chat.member.bot.added_v1":
                    bot_present = True
                elif event_name == "im.chat.member.bot.deleted_v1":
                    bot_present = False
                    active = False
                self.ensure_chat(
                    connection,
                    str(chat_id),
                    name=event.get("name"),
                    external=event.get("external"),
                    tenant_key=header.get("tenant_key"),
                    bot_present=bot_present,
                    active=active,
                    raw=event if event_name.startswith("im.chat.") else None,
                    updated_at=received_at,
                )
                if event_name == "im.chat.member.bot.added_v1":
                    operator = event.get("operator_id") or {}
                    self._ensure_onboarding_case_in_connection(
                        connection,
                        chat_id=str(chat_id),
                        case_type="new_chat",
                        status="pending_sync",
                        timestamp=received_at,
                        trigger_event_id=event_id,
                        operator_open_id=operator.get("open_id"),
                    )
                elif event_name == "im.chat.member.bot.deleted_v1":
                    connection.execute(
                        """
                        UPDATE chat_onboarding_cases
                        SET status = 'cancelled',
                            error_code = 'bot_removed',
                            error_message = '机器人已被移出群聊',
                            resolved_at = ?,
                            updated_at = ?
                        WHERE chat_id = ?
                          AND status IN (
                            'pending_sync', 'pending_confirmation',
                            'blocked_roster', 'blocked_conflict', 'failed'
                          )
                        """,
                        (received_at, received_at, str(chat_id)),
                    )

            if event_name == "im.message.receive_v1":
                realtime_message = dict(message)
                realtime_message["msg_type"] = message.get("message_type")
                realtime_message["body"] = {"content": message.get("content")}
                realtime_message["body_parsed"] = parse_json_object(
                    message.get("content")
                )
                realtime_message["sender"] = event.get("sender") or {}
                self.upsert_message_in_connection(
                    connection,
                    realtime_message,
                    source="realtime",
                    seen_at=received_at,
                )
            elif event_name == "im.message.recalled_v1":
                self.upsert_message_in_connection(
                    connection,
                    {
                        "message_id": event.get("message_id"),
                        "chat_id": event.get("chat_id"),
                        "deleted": True,
                        "recall_time": event.get("recall_time"),
                        "recall_type": event.get("recall_type"),
                    },
                    source="realtime",
                    seen_at=received_at,
                )
            elif event_name in (
                "im.chat.member.user.added_v1",
                "im.chat.member.user.deleted_v1",
            ):
                active = event_name.endswith("added_v1")
                own_tenant_key = header.get("tenant_key")
                changed_open_ids: list[str] = []
                for user in event.get("users") or []:
                    member = dict(user)
                    nested_id = member.get("user_id")
                    if isinstance(nested_id, dict):
                        changed_open_ids.append(
                            str(nested_id.get("open_id") or "")
                        )
                    else:
                        changed_open_ids.append(
                            str(member.get("member_id") or "")
                        )
                    member["is_external"] = bool(
                        member.get("tenant_key")
                        and own_tenant_key
                        and member.get("tenant_key") != own_tenant_key
                    )
                    self.upsert_member(
                        connection,
                        str(chat_id),
                        member,
                        active=active,
                        updated_at=received_at,
                    )
                if self._event_affects_active_assignment(
                    connection,
                    str(chat_id),
                    changed_open_ids,
                ):
                    self._ensure_onboarding_case_in_connection(
                        connection,
                        chat_id=str(chat_id),
                        case_type="membership_change",
                        status="pending_sync",
                        timestamp=received_at,
                        trigger_event_id=event_id,
                    )
        return True

    def _ensure_onboarding_case_in_connection(
        self,
        connection: sqlite3.Connection,
        *,
        chat_id: str,
        case_type: str,
        status: str,
        timestamp: str,
        trigger_event_id: str | None = None,
        operator_open_id: str | None = None,
    ) -> int:
        existing = connection.execute(
            """
            SELECT case_id
            FROM chat_onboarding_cases
            WHERE chat_id = ? AND case_type = ?
              AND status IN (
                'pending_sync', 'pending_confirmation',
                'blocked_roster', 'blocked_conflict', 'failed'
              )
            ORDER BY case_id DESC
            LIMIT 1
            """,
            (chat_id, case_type),
        ).fetchone()
        if existing:
            connection.execute(
                """
                UPDATE chat_onboarding_cases
                SET trigger_event_id = COALESCE(?, trigger_event_id),
                    operator_open_id = COALESCE(?, operator_open_id),
                    status = CASE
                        WHEN status = 'failed' THEN ?
                        ELSE status
                    END,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (
                    trigger_event_id,
                    operator_open_id,
                    status,
                    timestamp,
                    existing["case_id"],
                ),
            )
            return int(existing["case_id"])
        cursor = connection.execute(
            """
            INSERT INTO chat_onboarding_cases (
                case_type, chat_id, status, trigger_event_id,
                operator_open_id, member_snapshot_json, candidate_json,
                card_version, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, '[]', '{}', 1, ?, ?)
            """,
            (
                case_type,
                chat_id,
                status,
                trigger_event_id,
                operator_open_id,
                timestamp,
                timestamp,
            ),
        )
        return int(cursor.lastrowid)

    def ensure_onboarding_case(
        self,
        *,
        chat_id: str,
        case_type: str = "new_chat",
        status: str = "pending_sync",
        trigger_event_id: str | None = None,
        operator_open_id: str | None = None,
    ) -> int:
        timestamp = now_iso()
        with self.session() as connection:
            return self._ensure_onboarding_case_in_connection(
                connection,
                chat_id=chat_id,
                case_type=case_type,
                status=status,
                timestamp=timestamp,
                trigger_event_id=trigger_event_id,
                operator_open_id=operator_open_id,
            )

    def _event_affects_active_assignment(
        self,
        connection: sqlite3.Connection,
        chat_id: str,
        changed_open_ids: list[str],
    ) -> bool:
        ids = [value for value in changed_open_ids if value]
        if not ids:
            return False
        placeholders = ",".join("?" for _ in ids)
        row = connection.execute(
            f"""
            SELECT 1
            FROM (
                SELECT student_person_id AS person_id
                FROM student_chat_assignments
                WHERE chat_id = ? AND status = 'active'
                UNION
                SELECT teacher_person_id
                FROM student_teacher_assignments
                WHERE chat_id = ? AND status = 'active'
                UNION
                SELECT admin_person_id
                FROM student_admin_assignments
                WHERE chat_id = ? AND status = 'active'
            ) assigned
            JOIN feishu_identities identity
              ON identity.person_id = assigned.person_id
             AND identity.status = 'active'
            WHERE identity.open_id IN ({placeholders})
            LIMIT 1
            """,
            (chat_id, chat_id, chat_id, *ids),
        ).fetchone()
        return row is not None

    def mark_sync_started(
        self, chat_id: str, start_time: int | None, end_time: int | None
    ) -> None:
        timestamp = now_iso()
        with self.session() as connection:
            self.ensure_chat(connection, chat_id, updated_at=timestamp)
            connection.execute(
                """
                INSERT INTO sync_state (
                    chat_id, last_started_at, last_start_time, last_end_time,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    last_started_at = excluded.last_started_at,
                    last_start_time = excluded.last_start_time,
                    last_end_time = excluded.last_end_time,
                    last_error = NULL,
                    updated_at = excluded.updated_at
                """,
                (chat_id, timestamp, start_time, end_time, timestamp),
            )

    def mark_sync_success(self, chat_id: str, message_count: int) -> None:
        timestamp = now_iso()
        with self.session() as connection:
            connection.execute(
                """
                UPDATE sync_state SET
                    last_success_at = ?,
                    last_message_count = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE chat_id = ?
                """,
                (timestamp, message_count, timestamp, chat_id),
            )

    def mark_sync_failure(self, chat_id: str, error: str) -> None:
        timestamp = now_iso()
        with self.session() as connection:
            self.ensure_chat(connection, chat_id, updated_at=timestamp)
            connection.execute(
                """
                INSERT INTO sync_state (chat_id, last_error, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (chat_id, error, timestamp),
            )

    def import_events_file(self, path: Path) -> tuple[int, int]:
        inserted = 0
        duplicate = 0
        if not path.exists():
            return inserted, duplicate
        with path.open("r", encoding="utf-8") as file:
            for line in file:
                if not line.strip():
                    continue
                record = json.loads(line)
                if self.ingest_event(record):
                    inserted += 1
                else:
                    duplicate += 1
        return inserted, duplicate

    def import_archive(self, archive_dir: Path) -> dict[str, int]:
        counts = {"chats": 0, "members": 0, "messages": 0, "resources": 0}
        if not archive_dir.exists():
            return counts
        for chat_dir in archive_dir.iterdir():
            if not chat_dir.is_dir():
                continue
            chat_path = chat_dir / "chat.json"
            if chat_path.exists():
                chat = json.loads(chat_path.read_text(encoding="utf-8"))
                self.upsert_chat(chat)
                counts["chats"] += 1
            members_path = chat_dir / "members.json"
            if members_path.exists():
                data = json.loads(members_path.read_text(encoding="utf-8"))
                members = data.get("items") or []
                self.replace_members(str(data.get("chat_id") or chat_dir.name), members)
                counts["members"] += len(members)
            messages_path = chat_dir / "messages.jsonl"
            if messages_path.exists():
                messages = []
                with messages_path.open("r", encoding="utf-8") as file:
                    for line in file:
                        if line.strip():
                            messages.append(json.loads(line))
                self.upsert_messages(messages)
                counts["messages"] += len(messages)
            resources_path = chat_dir / "resources.json"
            if resources_path.exists():
                data = json.loads(resources_path.read_text(encoding="utf-8"))
                entries = list((data.get("items") or {}).values())
                for entry in entries:
                    self.upsert_resource(entry)
                counts["resources"] += len(entries)
        return counts

    def binding_candidates(self) -> list[dict[str, Any]]:
        with self.session() as connection:
            rows = connection.execute(
                """
                SELECT
                    c.chat_id,
                    c.name AS chat_name,
                    c.external AS chat_external,
                    c.bot_present,
                    m.member_id AS external_member_id,
                    m.name AS external_name,
                    m.tenant_key AS external_tenant_key,
                    (
                        SELECT COUNT(*)
                        FROM messages msg
                        WHERE msg.chat_id = c.chat_id
                    ) AS message_count,
                    (
                        SELECT MAX(msg.create_time_ms)
                        FROM messages msg
                        WHERE msg.chat_id = c.chat_id
                    ) AS last_message_time_ms
                FROM chats c
                JOIN members m
                    ON m.chat_id = c.chat_id
                   AND m.active = 1
                   AND m.is_external = 1
                LEFT JOIN student_bindings b
                    ON b.chat_id = c.chat_id
                   AND b.status = 'confirmed'
                WHERE c.active = 1
                  AND b.binding_id IS NULL
                ORDER BY c.chat_id, m.name
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def list_bindings(
        self,
        *,
        include_inactive: bool = False,
        student_id: str | None = None,
        chat_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conditions = []
        values: list[Any] = []
        if not include_inactive:
            conditions.append("b.status = 'confirmed'")
        if student_id:
            conditions.append("b.student_id = ?")
            values.append(student_id)
        if chat_id:
            conditions.append("b.chat_id = ?")
            values.append(chat_id)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self.session() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    b.binding_id,
                    b.student_id,
                    b.chat_id,
                    c.name AS chat_name,
                    b.external_member_id,
                    b.external_name,
                    b.external_tenant_key,
                    b.status,
                    b.confirmed_by,
                    b.confirmed_at,
                    b.notes,
                    b.updated_at,
                    (
                        SELECT COUNT(*)
                        FROM messages msg
                        WHERE msg.chat_id = b.chat_id
                    ) AS message_count
                FROM student_bindings b
                LEFT JOIN chats c ON c.chat_id = b.chat_id
                {where}
                ORDER BY b.status, b.student_id, b.confirmed_at
                """,
                values,
            ).fetchall()
            return [dict(row) for row in rows]

    def bind_student(
        self,
        *,
        student_id: str,
        chat_id: str,
        confirmed_by: str,
        external_member_id: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        student_id = student_id.strip()
        chat_id = chat_id.strip()
        confirmed_by = confirmed_by.strip()
        if not student_id:
            raise ValueError("student_id 不能为空")
        if not chat_id:
            raise ValueError("chat_id 不能为空")
        if not confirmed_by:
            raise ValueError("confirmed_by 不能为空")

        timestamp = now_iso()
        with self.session() as connection:
            chat = connection.execute(
                """
                SELECT chat_id, name, external, active, bot_present
                FROM chats
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()
            if chat is None:
                raise ValueError(f"数据库中不存在群 {chat_id}")
            if not chat["active"]:
                raise ValueError(f"群 {chat_id} 当前不是活动群")
            if not chat["external"]:
                raise ValueError(f"群 {chat_id} 不是外部群，不能作为学生群绑定")

            member_values: list[Any] = [chat_id]
            member_filter = ""
            if external_member_id:
                member_filter = "AND member_id = ?"
                member_values.append(external_member_id.strip())
            members = connection.execute(
                f"""
                SELECT member_id, member_id_type, name, tenant_key
                FROM members
                WHERE chat_id = ?
                  AND active = 1
                  AND is_external = 1
                  {member_filter}
                ORDER BY member_id
                """,
                member_values,
            ).fetchall()
            if not members:
                raise ValueError("没有找到符合条件的活动外部成员")
            if len(members) > 1:
                member_list = ", ".join(
                    f"{member['name']}({member['member_id']})"
                    for member in members
                )
                raise ValueError(
                    "群内存在多个外部成员，请使用 --external-member-id 明确指定："
                    + member_list
                )
            member = members[0]

            conflicts = connection.execute(
                """
                SELECT student_id, chat_id, external_member_id
                FROM student_bindings
                WHERE status = 'confirmed'
                  AND (
                    student_id = ?
                    OR chat_id = ?
                    OR external_member_id = ?
                  )
                """,
                (student_id, chat_id, member["member_id"]),
            ).fetchall()
            for conflict in conflicts:
                if (
                    conflict["student_id"] == student_id
                    and conflict["chat_id"] == chat_id
                    and conflict["external_member_id"] == member["member_id"]
                ):
                    existing = connection.execute(
                        """
                        SELECT *
                        FROM student_bindings
                        WHERE student_id = ?
                          AND chat_id = ?
                          AND external_member_id = ?
                          AND status = 'confirmed'
                        """,
                        (student_id, chat_id, member["member_id"]),
                    ).fetchone()
                    return dict(existing)
                raise ValueError(
                    "绑定冲突：学生编号、群聊或外部成员已经存在活动绑定。"
                    f"现有绑定 student_id={conflict['student_id']}, "
                    f"chat_id={conflict['chat_id']}, "
                    f"external_member_id={conflict['external_member_id']}"
                )

            cursor = connection.execute(
                """
                INSERT INTO student_bindings (
                    student_id, chat_id, external_member_id,
                    external_tenant_key, external_name, status,
                    confirmed_by, confirmed_at, notes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?)
                """,
                (
                    student_id,
                    chat_id,
                    member["member_id"],
                    member["tenant_key"],
                    member["name"],
                    confirmed_by,
                    timestamp,
                    notes,
                    timestamp,
                ),
            )
            binding_id = int(cursor.lastrowid)
            binding = connection.execute(
                "SELECT * FROM student_bindings WHERE binding_id = ?",
                (binding_id,),
            ).fetchone()
            snapshot = dict(binding)
            connection.execute(
                """
                INSERT INTO binding_audit (
                    binding_id, action, student_id, chat_id,
                    external_member_id, actor, reason,
                    occurred_at, snapshot_json
                )
                VALUES (?, 'bind', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    binding_id,
                    student_id,
                    chat_id,
                    member["member_id"],
                    confirmed_by,
                    notes,
                    timestamp,
                    json_text(snapshot),
                ),
            )
            return snapshot

    def unbind_student(
        self,
        *,
        actor: str,
        student_id: str | None = None,
        chat_id: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        actor = actor.strip()
        if not actor:
            raise ValueError("actor 不能为空")
        if bool(student_id) == bool(chat_id):
            raise ValueError("必须且只能提供 student_id 或 chat_id 其中之一")
        field = "student_id" if student_id else "chat_id"
        value = (student_id or chat_id or "").strip()
        timestamp = now_iso()
        with self.session() as connection:
            binding = connection.execute(
                f"""
                SELECT *
                FROM student_bindings
                WHERE {field} = ?
                  AND status = 'confirmed'
                """,
                (value,),
            ).fetchone()
            if binding is None:
                raise ValueError(f"没有找到活动绑定：{field}={value}")
            connection.execute(
                """
                UPDATE student_bindings
                SET status = 'inactive',
                    updated_at = ?
                WHERE binding_id = ?
                """,
                (timestamp, binding["binding_id"]),
            )
            snapshot = dict(binding)
            snapshot["status"] = "inactive"
            snapshot["updated_at"] = timestamp
            connection.execute(
                """
                INSERT INTO binding_audit (
                    binding_id, action, student_id, chat_id,
                    external_member_id, actor, reason,
                    occurred_at, snapshot_json
                )
                VALUES (?, 'unbind', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    binding["binding_id"],
                    binding["student_id"],
                    binding["chat_id"],
                    binding["external_member_id"],
                    actor,
                    reason,
                    timestamp,
                    json_text(snapshot),
                ),
            )
            return snapshot

    def binding_audit(
        self, *, student_id: str | None = None, chat_id: str | None = None
    ) -> list[dict[str, Any]]:
        conditions = []
        values: list[Any] = []
        if student_id:
            conditions.append("student_id = ?")
            values.append(student_id)
        if chat_id:
            conditions.append("chat_id = ?")
            values.append(chat_id)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        with self.session() as connection:
            rows = connection.execute(
                f"""
                SELECT audit_id, binding_id, action, student_id, chat_id,
                       external_member_id, actor, reason, occurred_at
                FROM binding_audit
                {where}
                ORDER BY occurred_at, audit_id
                """,
                values,
            ).fetchall()
            return [dict(row) for row in rows]

    def student_messages(
        self,
        *,
        student_id: str,
        limit: int = 50,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            raise ValueError("limit 必须大于 0")
        deleted_filter = "" if include_deleted else "AND msg.deleted = 0"
        with self.session() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    b.student_id,
                    b.chat_id,
                    b.external_member_id,
                    msg.message_id,
                    msg.msg_type,
                    msg.create_time_ms,
                    msg.deleted,
                    msg.sender_id,
                    msg.sender_tenant_key,
                    msg.content_json,
                    msg.source
                FROM student_bindings b
                JOIN messages msg ON msg.chat_id = b.chat_id
                WHERE b.student_id = ?
                  AND b.status = 'confirmed'
                  {deleted_filter}
                ORDER BY msg.create_time_ms DESC, msg.message_id DESC
                LIMIT ?
                """,
                (student_id, limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def stats(self) -> dict[str, int]:
        with self.session() as connection:
            result = {}
            for table in (
                "events",
                "chats",
                "members",
                "messages",
                "resources",
                "student_bindings",
                "people",
                "feishu_identities",
                "chat_onboarding_cases",
                "student_chat_assignments",
                "student_teacher_assignments",
                "student_admin_assignments",
                "message_processing",
            ):
                result[table] = int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {table}"
                    ).fetchone()[0]
                )
            result["external_members"] = int(
                connection.execute(
                    "SELECT COUNT(*) FROM members WHERE is_external = 1 AND active = 1"
                ).fetchone()[0]
            )
            result["downloaded_resources"] = int(
                connection.execute(
                    "SELECT COUNT(*) FROM resources WHERE status = 'downloaded'"
                ).fetchone()[0]
            )
            result["confirmed_bindings"] = int(
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM student_bindings
                    WHERE status = 'confirmed'
                    """
                ).fetchone()[0]
            )
            result["pending_onboarding_cases"] = int(
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM chat_onboarding_cases
                    WHERE status IN (
                        'pending_sync', 'pending_confirmation',
                        'blocked_roster', 'blocked_conflict', 'failed'
                    )
                    """
                ).fetchone()[0]
            )
            result["blocked_onboarding_cases"] = int(
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM chat_onboarding_cases
                    WHERE status IN (
                        'blocked_roster', 'blocked_conflict', 'failed'
                    )
                    """
                ).fetchone()[0]
            )
            result["failed_message_processing"] = int(
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM message_processing
                    WHERE status = 'failed'
                    """
                ).fetchone()[0]
            )
            return result
