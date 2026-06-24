import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from storage import Database, json_text, now_iso


PERSON_TYPES = {
    "student",
    "teaching_teacher",
    "academic_admin",
    "other",
}
ACTIVE_CASE_STATUSES = {
    "pending_sync",
    "pending_confirmation",
    "blocked_roster",
    "blocked_conflict",
    "failed",
}


class BusinessConflictError(ValueError):
    pass


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class BusinessService:
    def __init__(
        self, database: Database, app_id: str | None = None
    ) -> None:
        self.database = database
        self.app_id = (app_id or os.getenv("FEISHU_APP_ID", "")).strip()

    def detect_app_id(
        self, connection: sqlite3.Connection | None = None
    ) -> str:
        if self.app_id:
            return self.app_id
        owns_connection = connection is None
        current = connection or self.database.connect()
        try:
            row = current.execute(
                """
                SELECT app_id
                FROM events
                WHERE app_id IS NOT NULL AND app_id != ''
                ORDER BY received_at DESC
                LIMIT 1
                """
            ).fetchone()
            if row and row[0]:
                self.app_id = str(row[0])
                return self.app_id
        finally:
            if owns_connection:
                current.close()
        return ""

    def _audit(
        self,
        connection: sqlite3.Connection,
        *,
        entity_type: str,
        entity_id: str | int,
        action: str,
        actor_person_id: int | None = None,
        actor_open_id: str | None = None,
        actor_name: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO business_audit (
                entity_type, entity_id, action, actor_person_id,
                actor_open_id, actor_name, before_json, after_json,
                occurred_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entity_type,
                str(entity_id),
                action,
                actor_person_id,
                actor_open_id,
                actor_name,
                json_text(before) if before is not None else None,
                json_text(after) if after is not None else None,
                now_iso(),
            ),
        )

    def _validate_roster_rows(
        self,
        connection: sqlite3.Connection,
        rows: list[dict[str, Any]],
    ) -> None:
        seen_people: set[tuple[str, str]] = set()
        seen_open_ids: set[str] = set()
        simulated: dict[tuple[str, str], dict[str, Any]] = {
            (str(row["person_type"]), str(row["organization_id"])): dict(row)
            for row in connection.execute(
                """
                SELECT person_type, organization_id, name, status,
                       can_handle_new_groups
                FROM people
                """
            ).fetchall()
        }
        app_id = self.detect_app_id(connection)
        for index, item in enumerate(rows, start=2):
            person_type = str(item.get("person_type") or "").strip()
            organization_id = str(
                item.get("organization_id") or ""
            ).strip()
            name = str(item.get("name") or "").strip()
            status = str(item.get("status") or "active").strip()
            open_id = str(item.get("open_id") or "").strip()
            can_handle = bool(item.get("can_handle_new_groups"))
            if person_type not in PERSON_TYPES:
                raise ValueError(
                    f"第 {index} 行人员类型无效：{person_type}"
                )
            if not organization_id or not name:
                raise ValueError(
                    f"第 {index} 行机构编号和姓名不能为空"
                )
            if status not in {"active", "inactive"}:
                raise ValueError(
                    f"第 {index} 行状态必须是 active 或 inactive"
                )
            if can_handle and person_type != "academic_admin":
                raise ValueError(
                    f"第 {index} 行只有教务可设置“可处理新群”"
                )
            key = (person_type, organization_id)
            if key in seen_people:
                raise ValueError(
                    f"名册中人员重复：{person_type}/{organization_id}"
                )
            seen_people.add(key)
            if open_id:
                if not re.fullmatch(r"ou_[A-Za-z0-9_-]{5,}", open_id):
                    raise ValueError(
                        f"第 {index} 行飞书 Open ID 格式无效：{open_id}"
                    )
                if not app_id:
                    raise ValueError(
                        "名册含飞书 Open ID，但无法确定当前飞书 App ID"
                    )
                if open_id in seen_open_ids:
                    raise ValueError(
                        f"名册中飞书 Open ID 重复：{open_id}"
                    )
                seen_open_ids.add(open_id)
                conflict = connection.execute(
                    """
                    SELECT p.person_type, p.organization_id
                    FROM feishu_identities i
                    JOIN people p ON p.person_id = i.person_id
                    WHERE i.app_id = ? AND i.open_id = ?
                      AND NOT (
                        p.person_type = ? AND p.organization_id = ?
                      )
                    """,
                    (
                        app_id,
                        open_id,
                        person_type,
                        organization_id,
                    ),
                ).fetchone()
                if conflict:
                    raise ValueError(
                        f"Open ID {open_id} 已属于 "
                        f"{conflict['person_type']}/"
                        f"{conflict['organization_id']}"
                    )
            simulated[key] = {
                "person_type": person_type,
                "organization_id": organization_id,
                "name": name,
                "status": status,
                "can_handle_new_groups": 1 if can_handle else 0,
            }
        defaults = [
            item
            for item in simulated.values()
            if item["person_type"] == "academic_admin"
            and item["status"] == "active"
            and int(item["can_handle_new_groups"]) == 1
        ]
        if len(defaults) != 1:
            raise ValueError(
                "名册生效后必须恰好有一名活动教务设置“可处理新群”"
            )
        default_key = (
            str(defaults[0]["person_type"]),
            str(defaults[0]["organization_id"]),
        )
        imported_default = next(
            (
                item
                for item in rows
                if (
                    str(item.get("person_type")),
                    str(item.get("organization_id")),
                )
                == default_key
            ),
            None,
        )
        default_has_open_id = bool(
            imported_default
            and str(imported_default.get("open_id") or "").strip()
        )
        if not default_has_open_id:
            existing_default = connection.execute(
                """
                SELECT 1
                FROM people p
                JOIN feishu_identities i ON i.person_id = p.person_id
                WHERE p.person_type = ? AND p.organization_id = ?
                  AND p.status = 'active'
                  AND i.app_id = ? AND i.status = 'active'
                LIMIT 1
                """,
                (*default_key, app_id),
            ).fetchone()
            default_has_open_id = existing_default is not None
        if not default_has_open_id:
            raise ValueError("默认新群管理员必须填写真实飞书 Open ID")

    def import_roster(
        self,
        rows: Iterable[dict[str, Any]],
        *,
        source_file: Path | str,
        file_sha256: str | None = None,
        actor: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        items = [dict(item) for item in rows]
        source = Path(source_file)
        digest = file_sha256
        if not digest:
            digest = (
                hashlib.sha256(source.read_bytes()).hexdigest()
                if source.exists()
                else hashlib.sha256(json_text(items).encode()).hexdigest()
            )
        inserted = 0
        updated = 0
        with self.database.session() as connection:
            self._validate_roster_rows(connection, items)
            if dry_run:
                return {
                    "status": "validated",
                    "rows": len(items),
                    "inserted": 0,
                    "updated": 0,
                    "dry_run": True,
                }
            app_id = self.detect_app_id(connection)
            timestamp = now_iso()
            for item in items:
                person_type = str(item["person_type"]).strip()
                organization_id = str(item["organization_id"]).strip()
                before = row_dict(
                    connection.execute(
                        """
                        SELECT *
                        FROM people
                        WHERE person_type = ? AND organization_id = ?
                        """,
                        (person_type, organization_id),
                    ).fetchone()
                )
                connection.execute(
                    """
                    INSERT INTO people (
                        person_type, organization_id, name, status,
                        can_handle_new_groups, notes, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(person_type, organization_id) DO UPDATE SET
                        name = excluded.name,
                        status = excluded.status,
                        can_handle_new_groups =
                            excluded.can_handle_new_groups,
                        notes = excluded.notes,
                        updated_at = excluded.updated_at
                    """,
                    (
                        person_type,
                        organization_id,
                        str(item["name"]).strip(),
                        str(item.get("status") or "active").strip(),
                        1 if item.get("can_handle_new_groups") else 0,
                        str(item.get("notes") or "").strip() or None,
                        timestamp,
                        timestamp,
                    ),
                )
                person = dict(
                    connection.execute(
                        """
                        SELECT *
                        FROM people
                        WHERE person_type = ? AND organization_id = ?
                        """,
                        (person_type, organization_id),
                    ).fetchone()
                )
                if before is None:
                    inserted += 1
                    action = "roster_person_created"
                else:
                    updated += 1
                    action = "roster_person_updated"
                open_id = str(item.get("open_id") or "").strip()
                if open_id:
                    self._bind_identity_in_connection(
                        connection,
                        person_id=int(person["person_id"]),
                        open_id=open_id,
                        app_id=app_id,
                        display_name=person["name"],
                    )
                self._audit(
                    connection,
                    entity_type="person",
                    entity_id=person["person_id"],
                    action=action,
                    actor_name=actor,
                    before=before,
                    after=person,
                )
            connection.execute(
                """
                INSERT INTO roster_import_runs (
                    source_file, file_sha256, dry_run, status,
                    inserted_count, updated_count, failed_count,
                    errors_json, imported_by, imported_at
                )
                VALUES (?, ?, 0, 'success', ?, ?, 0, '[]', ?, ?)
                """,
                (
                    str(source),
                    digest,
                    inserted,
                    updated,
                    actor,
                    timestamp,
                ),
            )
        self.refresh_open_cases()
        return {
            "status": "success",
            "rows": len(items),
            "inserted": inserted,
            "updated": updated,
            "dry_run": False,
        }

    def record_roster_import_failure(
        self,
        *,
        source_file: Path | str,
        file_sha256: str,
        actor: str,
        error: str,
    ) -> None:
        with self.database.session() as connection:
            connection.execute(
                """
                INSERT INTO roster_import_runs (
                    source_file, file_sha256, dry_run, status,
                    inserted_count, updated_count, failed_count,
                    errors_json, imported_by, imported_at
                )
                VALUES (?, ?, 0, 'failed', 0, 0, 1, ?, ?, ?)
                """,
                (
                    str(source_file),
                    file_sha256,
                    json_text([error]),
                    actor,
                    now_iso(),
                ),
            )

    def list_people(
        self,
        *,
        person_type: str | None = None,
        include_inactive: bool = False,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        values: list[Any] = []
        if person_type:
            conditions.append("p.person_type = ?")
            values.append(person_type)
        if not include_inactive:
            conditions.append("p.status = 'active'")
        where = (
            "WHERE " + " AND ".join(conditions) if conditions else ""
        )
        with self.database.session() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    p.person_id, p.person_type, p.organization_id,
                    p.name, p.status, p.can_handle_new_groups, p.notes,
                    GROUP_CONCAT(i.open_id) AS open_ids
                FROM people p
                LEFT JOIN feishu_identities i
                  ON i.person_id = p.person_id AND i.status = 'active'
                {where}
                GROUP BY p.person_id
                ORDER BY p.person_type, p.organization_id
                """,
                values,
            ).fetchall()
            return [dict(row) for row in rows]

    def person_by_organization_id(
        self, organization_id: str, person_type: str | None = None
    ) -> dict[str, Any] | None:
        conditions = ["p.organization_id = ?"]
        values: list[Any] = [organization_id]
        if person_type:
            conditions.append("p.person_type = ?")
            values.append(person_type)
        with self.database.session() as connection:
            row = connection.execute(
                f"""
                SELECT p.*
                FROM people p
                WHERE {' AND '.join(conditions)}
                ORDER BY p.person_type
                LIMIT 1
                """,
                values,
            ).fetchone()
            return row_dict(row)

    def _bind_identity_in_connection(
        self,
        connection: sqlite3.Connection,
        *,
        person_id: int,
        open_id: str,
        app_id: str,
        union_id: str | None = None,
        tenant_key: str | None = None,
        display_name: str | None = None,
    ) -> None:
        if not app_id:
            raise ValueError("无法确定飞书 App ID")
        existing = connection.execute(
            """
            SELECT identity_id, person_id
            FROM feishu_identities
            WHERE app_id = ? AND open_id = ?
            """,
            (app_id, open_id),
        ).fetchone()
        if existing and int(existing["person_id"]) != person_id:
            raise BusinessConflictError(
                f"Open ID {open_id} 已绑定其他人员"
            )
        timestamp = now_iso()
        connection.execute(
            """
            INSERT INTO feishu_identities (
                person_id, app_id, open_id, union_id, tenant_key,
                display_name, status, first_seen_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
            ON CONFLICT(app_id, open_id) DO UPDATE SET
                union_id = COALESCE(
                    excluded.union_id, feishu_identities.union_id
                ),
                tenant_key = COALESCE(
                    excluded.tenant_key, feishu_identities.tenant_key
                ),
                display_name = COALESCE(
                    excluded.display_name, feishu_identities.display_name
                ),
                status = 'active',
                updated_at = excluded.updated_at
            """,
            (
                person_id,
                app_id,
                open_id,
                union_id,
                tenant_key,
                display_name,
                timestamp,
                timestamp,
            ),
        )

    def _default_admin(
        self, connection: sqlite3.Connection, app_id: str
    ) -> sqlite3.Row | None:
        rows = connection.execute(
            """
            SELECT p.person_id, p.organization_id, p.name, i.open_id
            FROM people p
            JOIN feishu_identities i
              ON i.person_id = p.person_id
             AND i.app_id = ?
             AND i.status = 'active'
            WHERE p.person_type = 'academic_admin'
              AND p.status = 'active'
              AND p.can_handle_new_groups = 1
            """,
            (app_id,),
        ).fetchall()
        return rows[0] if len(rows) == 1 else None

    def _route_case_recipient(
        self,
        connection: sqlite3.Connection,
        case: sqlite3.Row,
        app_id: str,
    ) -> sqlite3.Row | None:
        operator_open_id = case["operator_open_id"]
        if operator_open_id:
            operator = connection.execute(
                """
                SELECT p.person_id, p.organization_id, p.name, i.open_id
                FROM feishu_identities i
                JOIN people p ON p.person_id = i.person_id
                WHERE i.app_id = ? AND i.open_id = ?
                  AND i.status = 'active'
                  AND p.person_type = 'academic_admin'
                  AND p.status = 'active'
                """,
                (app_id, operator_open_id),
            ).fetchone()
            if operator:
                return operator
        return self._default_admin(connection, app_id)

    def _case_snapshot(
        self,
        connection: sqlite3.Connection,
        chat_id: str,
        app_id: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        members: list[dict[str, Any]] = []
        for row in connection.execute(
            """
            SELECT m.chat_id, m.member_id, m.name, m.tenant_key,
                   m.is_external, m.active,
                   p.person_id, p.person_type, p.organization_id,
                   p.name AS person_name, p.status AS person_status
            FROM members m
            LEFT JOIN feishu_identities i
              ON i.app_id = ? AND i.open_id = m.member_id
             AND i.status = 'active'
            LEFT JOIN people p ON p.person_id = i.person_id
            WHERE m.chat_id = ? AND m.active = 1
            ORDER BY m.is_external DESC, m.name, m.member_id
            """,
            (app_id, chat_id),
        ).fetchall():
            members.append(dict(row))
        candidates: dict[str, list[dict[str, Any]]] = {}
        for role in ("student", "teaching_teacher", "academic_admin"):
            candidates[role] = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT person_id, organization_id, name
                    FROM people
                    WHERE person_type = ? AND status = 'active'
                    ORDER BY organization_id
                    """,
                    (role,),
                ).fetchall()
            ]
        existing = connection.execute(
            """
            SELECT a.student_person_id, p.organization_id, p.name
            FROM student_chat_assignments a
            JOIN people p ON p.person_id = a.student_person_id
            WHERE a.chat_id = ? AND a.status = 'active'
            """,
            (chat_id,),
        ).fetchone()
        candidate_data: dict[str, Any] = {
            "roles": candidates,
            "existing_student": dict(existing) if existing else None,
            "matched_members": {
                item["member_id"]: item["person_id"]
                for item in members
                if item.get("person_id")
            },
        }
        return members, candidate_data

    def refresh_case(self, case_id: int) -> dict[str, Any]:
        with self.database.session() as connection:
            case = connection.execute(
                "SELECT * FROM chat_onboarding_cases WHERE case_id = ?",
                (case_id,),
            ).fetchone()
            if case is None:
                raise ValueError(f"不存在接入任务 {case_id}")
            if case["status"] not in ACTIVE_CASE_STATUSES:
                return dict(case)
            app_id = self.detect_app_id(connection)
            if not app_id:
                return self._update_case_state(
                    connection,
                    case,
                    status="failed",
                    error_code="app_id_missing",
                    error_message="无法确定飞书 App ID",
                )
            members, candidates = self._case_snapshot(
                connection, str(case["chat_id"]), app_id
            )
            recipient = self._route_case_recipient(
                connection, case, app_id
            )
            chat = connection.execute(
                """
                SELECT chat_id, name, external, bot_present, active
                FROM chats WHERE chat_id = ?
                """,
                (case["chat_id"],),
            ).fetchone()
            missing: list[str] = []
            if not members:
                status = "pending_sync"
                error_code = "members_pending"
                error_message = "群成员尚未同步"
            elif not recipient:
                status = "blocked_roster"
                error_code = "default_admin_missing"
                error_message = (
                    "需要一名带飞书 Open ID 的默认新群管理员"
                )
            else:
                required_roles = ["teaching_teacher", "academic_admin"]
                if not candidates.get("existing_student"):
                    required_roles.insert(0, "student")
                for role in required_roles:
                    if not candidates["roles"][role]:
                        missing.append(role)
                if missing:
                    status = "blocked_roster"
                    error_code = "roster_role_missing"
                    error_message = (
                        "名册缺少活动人员：" + ", ".join(missing)
                    )
                else:
                    status = "pending_confirmation"
                    error_code = None
                    error_message = None
            if (
                case["status"] == "blocked_conflict"
                and case["error_code"] == "assignment_conflict"
            ):
                status = "blocked_conflict"
                error_code = case["error_code"]
                error_message = case["error_message"]
            elif (
                case["status"] == "failed"
                and case["error_code"] == "manual_anomaly"
            ):
                status = "failed"
                error_code = case["error_code"]
                error_message = case["error_message"]
            new_snapshot = json_text(members)
            new_candidates = json_text(candidates)
            changed = any(
                (
                    case["member_snapshot_json"] != new_snapshot,
                    case["candidate_json"] != new_candidates,
                    case["status"] != status,
                    case["assigned_open_id"]
                    != (recipient["open_id"] if recipient else None),
                )
            )
            version = int(case["card_version"]) + (1 if changed else 0)
            timestamp = now_iso()
            connection.execute(
                """
                UPDATE chat_onboarding_cases
                SET status = ?,
                    assigned_person_id = ?,
                    assigned_open_id = ?,
                    member_snapshot_json = ?,
                    candidate_json = ?,
                    card_version = ?,
                    error_code = ?,
                    error_message = ?,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (
                    status,
                    recipient["person_id"] if recipient else None,
                    recipient["open_id"] if recipient else None,
                    new_snapshot,
                    new_candidates,
                    version,
                    error_code,
                    error_message,
                    timestamp,
                    case_id,
                ),
            )
            if changed:
                connection.execute(
                    """
                    UPDATE card_deliveries
                    SET status = 'superseded', updated_at = ?
                    WHERE case_id = ? AND status = 'sent'
                    """,
                    (timestamp, case_id),
                )
            result = dict(
                connection.execute(
                    """
                    SELECT c.*, ch.name AS chat_name
                    FROM chat_onboarding_cases c
                    LEFT JOIN chats ch ON ch.chat_id = c.chat_id
                    WHERE c.case_id = ?
                    """,
                    (case_id,),
                ).fetchone()
            )
            result["chat"] = dict(chat) if chat else None
            result["members"] = members
            result["candidates"] = candidates
            return result

    def _update_case_state(
        self,
        connection: sqlite3.Connection,
        case: sqlite3.Row,
        *,
        status: str,
        error_code: str | None,
        error_message: str | None,
    ) -> dict[str, Any]:
        timestamp = now_iso()
        connection.execute(
            """
            UPDATE chat_onboarding_cases
            SET status = ?, error_code = ?, error_message = ?,
                updated_at = ?
            WHERE case_id = ?
            """,
            (
                status,
                error_code,
                error_message,
                timestamp,
                case["case_id"],
            ),
        )
        return dict(
            connection.execute(
                "SELECT * FROM chat_onboarding_cases WHERE case_id = ?",
                (case["case_id"],),
            ).fetchone()
        )

    def refresh_open_cases(self) -> list[dict[str, Any]]:
        with self.database.session() as connection:
            ids = [
                int(row["case_id"])
                for row in connection.execute(
                    """
                    SELECT case_id
                    FROM chat_onboarding_cases
                    WHERE status IN (
                        'pending_sync', 'pending_confirmation',
                        'blocked_roster', 'blocked_conflict', 'failed'
                    )
                    ORDER BY case_id
                    """
                ).fetchall()
            ]
        return [self.refresh_case(case_id) for case_id in ids]

    def list_cases(
        self,
        *,
        include_closed: bool = False,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        values: list[Any] = []
        if not include_closed:
            conditions.append(
                "c.status IN ('pending_sync','pending_confirmation',"
                "'blocked_roster','blocked_conflict','failed')"
            )
        if status:
            conditions.append("c.status = ?")
            values.append(status)
        where = (
            "WHERE " + " AND ".join(conditions) if conditions else ""
        )
        with self.database.session() as connection:
            rows = connection.execute(
                f"""
                SELECT c.case_id, c.case_type, c.chat_id,
                       ch.name AS chat_name, c.status,
                       c.assigned_open_id, c.card_version,
                       c.error_code, c.error_message,
                       c.created_at, c.updated_at
                FROM chat_onboarding_cases c
                LEFT JOIN chats ch ON ch.chat_id = c.chat_id
                {where}
                ORDER BY c.updated_at DESC, c.case_id DESC
                """,
                values,
            ).fetchall()
            return [dict(row) for row in rows]

    def case_detail(self, case_id: int) -> dict[str, Any]:
        refreshed = self.refresh_case(case_id)
        if "members" in refreshed:
            return refreshed
        with self.database.session() as connection:
            row = connection.execute(
                """
                SELECT c.*, ch.name AS chat_name
                FROM chat_onboarding_cases c
                LEFT JOIN chats ch ON ch.chat_id = c.chat_id
                WHERE c.case_id = ?
                """,
                (case_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"不存在接入任务 {case_id}")
            result = dict(row)
            result["members"] = json.loads(
                result["member_snapshot_json"] or "[]"
            )
            result["candidates"] = json.loads(
                result["candidate_json"] or "{}"
            )
            return result

    def cancel_case(
        self, case_id: int, *, actor: str, reason: str
    ) -> dict[str, Any]:
        timestamp = now_iso()
        with self.database.session() as connection:
            case = connection.execute(
                "SELECT * FROM chat_onboarding_cases WHERE case_id = ?",
                (case_id,),
            ).fetchone()
            if case is None:
                raise ValueError(f"不存在接入任务 {case_id}")
            if case["status"] in {"confirmed", "cancelled"}:
                return dict(case)
            connection.execute(
                """
                UPDATE chat_onboarding_cases
                SET status = 'cancelled',
                    error_code = 'manual_cancel',
                    error_message = ?,
                    resolved_at = ?,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (reason, timestamp, timestamp, case_id),
            )
            after = dict(
                connection.execute(
                    "SELECT * FROM chat_onboarding_cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
            )
            self._audit(
                connection,
                entity_type="onboarding_case",
                entity_id=case_id,
                action="cancelled",
                actor_name=actor,
                before=dict(case),
                after=after,
            )
            return after

    def bump_case_version(self, case_id: int) -> dict[str, Any]:
        with self.database.session() as connection:
            timestamp = now_iso()
            connection.execute(
                """
                UPDATE chat_onboarding_cases
                SET card_version = card_version + 1,
                    updated_at = ?
                WHERE case_id = ?
                  AND status IN (
                    'pending_sync', 'pending_confirmation',
                    'blocked_roster', 'blocked_conflict', 'failed'
                  )
                """,
                (timestamp, case_id),
            )
            connection.execute(
                """
                UPDATE card_deliveries
                SET status = 'superseded', updated_at = ?
                WHERE case_id = ? AND status = 'sent'
                """,
                (timestamp, case_id),
            )
        return self.case_detail(case_id)

    def cases_for_delivery(self) -> list[dict[str, Any]]:
        self.refresh_open_cases()
        with self.database.session() as connection:
            rows = connection.execute(
                """
                SELECT c.case_id
                FROM chat_onboarding_cases c
                WHERE c.status IN (
                    'pending_confirmation', 'blocked_roster',
                    'blocked_conflict', 'failed'
                )
                  AND c.assigned_open_id IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1
                    FROM card_deliveries d
                    WHERE d.case_id = c.case_id
                      AND d.card_version = c.card_version
                      AND d.status = 'sent'
                  )
                ORDER BY c.created_at, c.case_id
                """
            ).fetchall()
        return [self.case_detail(int(row["case_id"])) for row in rows]

    def create_card_delivery(
        self, case_id: int, card_version: int, recipient_open_id: str
    ) -> int:
        timestamp = now_iso()
        with self.database.session() as connection:
            case = connection.execute(
                """
                SELECT assigned_person_id
                FROM chat_onboarding_cases
                WHERE case_id = ?
                """,
                (case_id,),
            ).fetchone()
            cursor = connection.execute(
                """
                INSERT INTO card_deliveries (
                    case_id, card_version, recipient_person_id,
                    recipient_open_id, status, attempt_count,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (
                    case_id,
                    card_version,
                    case["assigned_person_id"] if case else None,
                    recipient_open_id,
                    timestamp,
                    timestamp,
                ),
            )
            return int(cursor.lastrowid)

    def finish_card_delivery(
        self,
        delivery_id: int,
        *,
        success: bool,
        message_id: str | None = None,
        error: str | None = None,
    ) -> None:
        timestamp = now_iso()
        with self.database.session() as connection:
            connection.execute(
                """
                UPDATE card_deliveries
                SET status = ?,
                    message_id = COALESCE(?, message_id),
                    attempt_count = attempt_count + 1,
                    last_error = ?,
                    updated_at = ?
                WHERE delivery_id = ?
                """,
                (
                    "sent" if success else "failed",
                    message_id,
                    error,
                    timestamp,
                    delivery_id,
                ),
            )
            if success:
                connection.execute(
                    """
                    UPDATE chat_onboarding_cases
                    SET last_card_message_id = ?, updated_at = ?
                    WHERE case_id = (
                        SELECT case_id FROM card_deliveries
                        WHERE delivery_id = ?
                    )
                    """,
                    (message_id, timestamp, delivery_id),
                )

    def _person_for_role(
        self,
        connection: sqlite3.Connection,
        person_id: int,
        role: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT *
            FROM people
            WHERE person_id = ? AND person_type = ? AND status = 'active'
            """,
            (person_id, role),
        ).fetchone()
        if row is None:
            raise ValueError(f"人员 {person_id} 不是活动的 {role}")
        return row

    def _active_member(
        self,
        connection: sqlite3.Connection,
        chat_id: str,
        open_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT *
            FROM members
            WHERE chat_id = ? AND member_id = ? AND active = 1
            """,
            (chat_id, open_id),
        ).fetchone()
        if row is None:
            raise ValueError(f"{open_id} 当前不是该群活动成员")
        return row

    def _authorized_operator(
        self,
        connection: sqlite3.Connection,
        case: sqlite3.Row,
        operator_open_id: str,
        app_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT p.*
            FROM feishu_identities i
            JOIN people p ON p.person_id = i.person_id
            WHERE i.app_id = ? AND i.open_id = ?
              AND i.status = 'active'
              AND p.person_type = 'academic_admin'
              AND p.status = 'active'
            """,
            (app_id, operator_open_id),
        ).fetchone()
        if row is None:
            raise ValueError("操作人不是活动教务")
        if (
            case["assigned_open_id"] != operator_open_id
            and not row["can_handle_new_groups"]
        ):
            raise ValueError("无权处理该接入任务")
        return row

    def _mark_conflict(self, case_id: int, message: str) -> None:
        with self.database.session() as connection:
            connection.execute(
                """
                UPDATE chat_onboarding_cases
                SET status = 'blocked_conflict',
                    error_code = 'assignment_conflict',
                    error_message = ?,
                    card_version = card_version + 1,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (message, now_iso(), case_id),
            )

    def confirm_case(
        self,
        *,
        case_id: int,
        card_version: int,
        operator_open_id: str,
        student_person_id: int | None,
        student_member_open_id: str | None,
        teacher_person_id: int,
        teacher_member_open_id: str,
        admin_person_id: int,
        admin_member_open_id: str,
    ) -> dict[str, Any]:
        try:
            with self.database.session() as connection:
                case = connection.execute(
                    """
                    SELECT *
                    FROM chat_onboarding_cases
                    WHERE case_id = ?
                    """,
                    (case_id,),
                ).fetchone()
                if case is None:
                    raise ValueError(f"不存在接入任务 {case_id}")
                if case["status"] != "pending_confirmation":
                    raise ValueError(
                        f"任务状态已变更：{case['status']}"
                    )
                if int(case["card_version"]) != int(card_version):
                    raise ValueError("卡片版本已失效，请使用最新卡片")
                app_id = self.detect_app_id(connection)
                operator = self._authorized_operator(
                    connection, case, operator_open_id, app_id
                )
                chat_id = str(case["chat_id"])
                existing_student = connection.execute(
                    """
                    SELECT student_person_id
                    FROM student_chat_assignments
                    WHERE chat_id = ? AND status = 'active'
                    """,
                    (chat_id,),
                ).fetchone()
                if existing_student:
                    actual_student_id = int(
                        existing_student["student_person_id"]
                    )
                    if (
                        student_person_id is not None
                        and int(student_person_id) != actual_student_id
                    ):
                        raise BusinessConflictError(
                            "该群已有其他活动学生关系"
                        )
                    student_person_id = actual_student_id
                    identity = connection.execute(
                        """
                        SELECT open_id
                        FROM feishu_identities
                        WHERE person_id = ? AND app_id = ?
                          AND status = 'active'
                        ORDER BY identity_id
                        LIMIT 1
                        """,
                        (student_person_id, app_id),
                    ).fetchone()
                    if not student_member_open_id and identity:
                        student_member_open_id = str(identity["open_id"])
                if student_person_id is None or not student_member_open_id:
                    raise ValueError("必须选择学生档案和群成员")
                student = self._person_for_role(
                    connection, int(student_person_id), "student"
                )
                teacher = self._person_for_role(
                    connection, int(teacher_person_id), "teaching_teacher"
                )
                admin = self._person_for_role(
                    connection, int(admin_person_id), "academic_admin"
                )
                if int(student["person_id"]) == int(teacher["person_id"]):
                    raise ValueError("同一人员不能同时作为学生和教学老师")
                student_member = self._active_member(
                    connection, chat_id, student_member_open_id
                )
                teacher_member = self._active_member(
                    connection, chat_id, teacher_member_open_id
                )
                admin_member = self._active_member(
                    connection, chat_id, admin_member_open_id
                )
                if len(
                    {
                        student_member_open_id,
                        teacher_member_open_id,
                        admin_member_open_id,
                    }
                ) != 3:
                    raise ValueError("学生、教学老师和教务必须选择不同群成员")
                for person, member in (
                    (student, student_member),
                    (teacher, teacher_member),
                    (admin, admin_member),
                ):
                    self._bind_identity_in_connection(
                        connection,
                        person_id=int(person["person_id"]),
                        open_id=str(member["member_id"]),
                        app_id=app_id,
                        tenant_key=member["tenant_key"],
                        display_name=member["name"],
                    )
                student_conflict = connection.execute(
                    """
                    SELECT chat_id
                    FROM student_chat_assignments
                    WHERE student_person_id = ? AND status = 'active'
                      AND chat_id != ?
                    """,
                    (student_person_id, chat_id),
                ).fetchone()
                chat_conflict = connection.execute(
                    """
                    SELECT student_person_id
                    FROM student_chat_assignments
                    WHERE chat_id = ? AND status = 'active'
                      AND student_person_id != ?
                    """,
                    (chat_id, student_person_id),
                ).fetchone()
                if student_conflict or chat_conflict:
                    raise BusinessConflictError(
                        "学生或群聊已经存在其他活动关系"
                    )
                timestamp = now_iso()
                connection.execute(
                    """
                    INSERT OR IGNORE INTO student_chat_assignments (
                        student_person_id, chat_id, status, valid_from,
                        confirmed_by_person_id, confirmed_by_open_id,
                        confirmed_by_name, onboarding_case_id,
                        created_at, updated_at
                    )
                    VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        student_person_id,
                        chat_id,
                        timestamp,
                        operator["person_id"],
                        operator_open_id,
                        operator["name"],
                        case_id,
                        timestamp,
                        timestamp,
                    ),
                )
                existing_teacher = connection.execute(
                    """
                    SELECT teacher_person_id, chat_id
                    FROM student_teacher_assignments
                    WHERE student_person_id = ? AND status = 'active'
                    """,
                    (student_person_id,),
                ).fetchone()
                if existing_teacher and (
                    int(existing_teacher["teacher_person_id"])
                    != int(teacher_person_id)
                    or existing_teacher["chat_id"] != chat_id
                ):
                    raise BusinessConflictError(
                        "学生已经存在其他活动教学老师关系"
                    )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO student_teacher_assignments (
                        student_person_id, teacher_person_id, chat_id,
                        status, valid_from, onboarding_case_id,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'active', ?, ?, ?, ?)
                    """,
                    (
                        student_person_id,
                        teacher_person_id,
                        chat_id,
                        timestamp,
                        case_id,
                        timestamp,
                        timestamp,
                    ),
                )
                existing_admin = connection.execute(
                    """
                    SELECT admin_person_id, chat_id
                    FROM student_admin_assignments
                    WHERE student_person_id = ? AND status = 'active'
                    """,
                    (student_person_id,),
                ).fetchone()
                if existing_admin and (
                    int(existing_admin["admin_person_id"])
                    != int(admin_person_id)
                    or existing_admin["chat_id"] != chat_id
                ):
                    raise BusinessConflictError(
                        "学生已经存在其他活动负责教务关系"
                    )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO student_admin_assignments (
                        student_person_id, admin_person_id, chat_id,
                        status, valid_from, onboarding_case_id,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'active', ?, ?, ?, ?)
                    """,
                    (
                        student_person_id,
                        admin_person_id,
                        chat_id,
                        timestamp,
                        case_id,
                        timestamp,
                        timestamp,
                    ),
                )
                before = dict(case)
                connection.execute(
                    """
                    UPDATE chat_onboarding_cases
                    SET status = 'confirmed',
                        error_code = NULL,
                        error_message = NULL,
                        resolved_at = ?,
                        updated_at = ?
                    WHERE case_id = ?
                    """,
                    (timestamp, timestamp, case_id),
                )
                result = {
                    "case_id": case_id,
                    "chat_id": chat_id,
                    "student": dict(student),
                    "teacher": dict(teacher),
                    "admin": dict(admin),
                    "confirmed_by": dict(operator),
                    "confirmed_at": timestamp,
                }
                self._audit(
                    connection,
                    entity_type="onboarding_case",
                    entity_id=case_id,
                    action="confirmed",
                    actor_person_id=int(operator["person_id"]),
                    actor_open_id=operator_open_id,
                    actor_name=str(operator["name"]),
                    before=before,
                    after=result,
                )
                return result
        except BusinessConflictError as error:
            self._mark_conflict(case_id, str(error))
            raise

    def mark_case_anomaly(
        self,
        *,
        case_id: int,
        card_version: int,
        operator_open_id: str,
        reason: str,
    ) -> dict[str, Any]:
        with self.database.session() as connection:
            case = connection.execute(
                "SELECT * FROM chat_onboarding_cases WHERE case_id = ?",
                (case_id,),
            ).fetchone()
            if case is None:
                raise ValueError(f"不存在接入任务 {case_id}")
            if int(case["card_version"]) != int(card_version):
                raise ValueError("卡片版本已失效")
            app_id = self.detect_app_id(connection)
            operator = self._authorized_operator(
                connection, case, operator_open_id, app_id
            )
            timestamp = now_iso()
            connection.execute(
                """
                UPDATE chat_onboarding_cases
                SET status = 'failed',
                    error_code = 'manual_anomaly',
                    error_message = ?,
                    card_version = card_version + 1,
                    updated_at = ?
                WHERE case_id = ?
                """,
                (reason, timestamp, case_id),
            )
            result = dict(
                connection.execute(
                    "SELECT * FROM chat_onboarding_cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
            )
            self._audit(
                connection,
                entity_type="onboarding_case",
                entity_id=case_id,
                action="marked_anomaly",
                actor_person_id=int(operator["person_id"]),
                actor_open_id=operator_open_id,
                actor_name=str(operator["name"]),
                before=dict(case),
                after=result,
            )
            return result

    def messages_for_person(
        self,
        *,
        organization_id: str,
        person_type: str,
        limit: int = 50,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        if person_type not in {
            "student",
            "teaching_teacher",
            "academic_admin",
        }:
            raise ValueError("仅支持学生、教学老师和教务查询")
        if limit <= 0:
            raise ValueError("limit 必须大于 0")
        relation = {
            "student": (
                "student_chat_assignments",
                "student_person_id",
            ),
            "teaching_teacher": (
                "student_teacher_assignments",
                "teacher_person_id",
            ),
            "academic_admin": (
                "student_admin_assignments",
                "admin_person_id",
            ),
        }[person_type]
        deleted_filter = "" if include_deleted else "AND m.deleted = 0"
        with self.database.session() as connection:
            rows = connection.execute(
                f"""
                SELECT
                    owner.organization_id AS queried_organization_id,
                    student.organization_id AS student_id,
                    student.name AS student_name,
                    relation.chat_id,
                    chat.name AS chat_name,
                    teacher.organization_id AS teacher_id,
                    teacher.name AS teacher_name,
                    admin.organization_id AS admin_id,
                    admin.name AS admin_name,
                    m.message_id, m.msg_type, m.create_time_ms,
                    m.deleted, m.sender_id, m.sender_tenant_key,
                    p.normalized_text, p.structured_json, m.source
                FROM people owner
                JOIN {relation[0]} relation
                  ON relation.{relation[1]} = owner.person_id
                 AND relation.status = 'active'
                JOIN student_chat_assignments sc
                  ON sc.chat_id = relation.chat_id
                 AND sc.status = 'active'
                JOIN people student
                  ON student.person_id = sc.student_person_id
                LEFT JOIN student_teacher_assignments st
                  ON st.student_person_id = sc.student_person_id
                 AND st.status = 'active'
                LEFT JOIN people teacher
                  ON teacher.person_id = st.teacher_person_id
                LEFT JOIN student_admin_assignments sa
                  ON sa.student_person_id = sc.student_person_id
                 AND sa.status = 'active'
                LEFT JOIN people admin
                  ON admin.person_id = sa.admin_person_id
                JOIN messages m ON m.chat_id = relation.chat_id
                LEFT JOIN message_processing p
                  ON p.message_id = m.message_id
                LEFT JOIN chats chat ON chat.chat_id = relation.chat_id
                WHERE owner.organization_id = ?
                  AND owner.person_type = ?
                  AND owner.status = 'active'
                  {deleted_filter}
                ORDER BY m.create_time_ms DESC, m.message_id DESC
                LIMIT ?
                """,
                (organization_id, person_type, limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def messages_for_chat(
        self,
        *,
        chat_id: str,
        limit: int = 50,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        deleted_filter = "" if include_deleted else "AND m.deleted = 0"
        with self.database.session() as connection:
            rows = connection.execute(
                f"""
                SELECT m.message_id, m.chat_id, m.msg_type,
                       m.create_time_ms, m.deleted, m.sender_id,
                       p.normalized_text, p.structured_json, m.source
                FROM messages m
                LEFT JOIN message_processing p
                  ON p.message_id = m.message_id
                WHERE m.chat_id = ?
                  {deleted_filter}
                ORDER BY m.create_time_ms DESC, m.message_id DESC
                LIMIT ?
                """,
                (chat_id, limit),
            ).fetchall()
            return [dict(row) for row in rows]
