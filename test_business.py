import sqlite3
import tempfile
import unittest
from pathlib import Path

from business import BusinessConflictError, BusinessService
from storage import Database


class BusinessTests(unittest.TestCase):
    def create_database(self, directory: str) -> Database:
        return Database(Path(directory) / "test.db")

    def roster_rows(self) -> list[dict[str, object]]:
        return [
            {
                "person_type": "student",
                "organization_id": "0001",
                "name": "测试学生",
                "status": "active",
                "can_handle_new_groups": False,
                "open_id": "",
                "notes": "",
            },
            {
                "person_type": "teaching_teacher",
                "organization_id": "T001",
                "name": "测试教学老师",
                "status": "active",
                "can_handle_new_groups": False,
                "open_id": "",
                "notes": "",
            },
            {
                "person_type": "academic_admin",
                "organization_id": "A001",
                "name": "默认教务",
                "status": "active",
                "can_handle_new_groups": True,
                "open_id": "ou_admin",
                "notes": "",
            },
            {
                "person_type": "academic_admin",
                "organization_id": "A002",
                "name": "其他教务",
                "status": "active",
                "can_handle_new_groups": False,
                "open_id": "ou_other_admin",
                "notes": "",
            },
        ]

    def seed_chat(
        self, database: Database, chat_id: str = "oc_new"
    ) -> None:
        database.upsert_chat(
            {
                "chat_id": chat_id,
                "name": "测试学生群",
                "external": True,
                "tenant_key": "tenant_school",
                "chat_status": "normal",
            }
        )
        database.replace_members(
            chat_id,
            [
                {
                    "member_id": "ou_student",
                    "name": "学生账号",
                    "tenant_key": "tenant_student",
                    "is_external": True,
                },
                {
                    "member_id": "ou_teacher",
                    "name": "教学老师账号",
                    "tenant_key": "tenant_teacher",
                    "is_external": True,
                },
                {
                    "member_id": "ou_admin",
                    "name": "默认教务",
                    "tenant_key": "tenant_school",
                    "is_external": False,
                },
            ],
        )

    def prepare_case(
        self, database: Database, chat_id: str = "oc_new"
    ) -> tuple[BusinessService, dict[str, object]]:
        self.seed_chat(database, chat_id)
        service = BusinessService(database, app_id="cli_test")
        service.import_roster(
            self.roster_rows(),
            source_file="test.csv",
            actor="tester",
        )
        case = service.list_cases()[0]
        return service, service.case_detail(int(case["case_id"]))

    def confirm(
        self,
        service: BusinessService,
        case: dict[str, object],
        *,
        student_id: int | None = None,
    ) -> dict[str, object]:
        candidates = case["candidates"]["roles"]
        return service.confirm_case(
            case_id=int(case["case_id"]),
            card_version=int(case["card_version"]),
            operator_open_id="ou_admin",
            student_person_id=student_id
            or int(candidates["student"][0]["person_id"]),
            student_member_open_id="ou_student",
            teacher_person_id=int(
                candidates["teaching_teacher"][0]["person_id"]
            ),
            teacher_member_open_id="ou_teacher",
            admin_person_id=int(
                candidates["academic_admin"][0]["person_id"]
            ),
            admin_member_open_id="ou_admin",
        )

    def test_roster_and_case_confirmation_create_all_relationships(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            service, case = self.prepare_case(database)
            self.assertEqual(case["status"], "pending_confirmation")
            self.assertEqual(case["assigned_open_id"], "ou_admin")
            result = self.confirm(service, case)
            self.assertEqual(result["student"]["organization_id"], "0001")
            stats = database.stats()
            self.assertEqual(stats["student_chat_assignments"], 1)
            self.assertEqual(stats["student_teacher_assignments"], 1)
            self.assertEqual(stats["student_admin_assignments"], 1)
            database.upsert_messages(
                [
                    {
                        "message_id": "om_text",
                        "chat_id": "oc_new",
                        "msg_type": "text",
                        "create_time": "1000",
                        "body_parsed": {"text": "测试消息"},
                    }
                ]
            )
            rows = service.messages_for_person(
                organization_id="0001",
                person_type="student",
            )
            self.assertEqual(rows[0]["normalized_text"], "测试消息")
            self.assertEqual(rows[0]["teacher_id"], "T001")
            self.assertEqual(rows[0]["admin_id"], "A001")

    def test_unconfirmed_chat_is_not_in_student_query(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            service, _case = self.prepare_case(database)
            database.upsert_messages(
                [
                    {
                        "message_id": "om_unconfirmed",
                        "chat_id": "oc_new",
                        "msg_type": "text",
                        "create_time": "1000",
                        "body_parsed": {"text": "尚未确认"},
                    }
                ]
            )
            self.assertEqual(
                service.messages_for_person(
                    organization_id="0001",
                    person_type="student",
                ),
                [],
            )

    def test_unknown_roster_roles_block_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            self.seed_chat(database)
            service = BusinessService(database, app_id="cli_test")
            service.import_roster(
                [self.roster_rows()[2]],
                source_file="admin-only.csv",
                actor="tester",
            )
            case = service.case_detail(
                int(service.list_cases()[0]["case_id"])
            )
            self.assertEqual(case["status"], "blocked_roster")
            self.assertIn("名册缺少活动人员", case["error_message"])

    def test_default_admin_requires_real_open_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            service = BusinessService(database, app_id="cli_test")
            row = dict(self.roster_rows()[2])
            row["open_id"] = ""
            with self.assertRaises(ValueError):
                service.import_roster(
                    [row],
                    source_file="missing-open-id.csv",
                    actor="tester",
                    dry_run=True,
                )
            row["open_id"] = "ou_请替换为真实OpenID"
            with self.assertRaises(ValueError):
                service.import_roster(
                    [row],
                    source_file="placeholder.csv",
                    actor="tester",
                    dry_run=True,
                )

    def test_unauthorized_and_stale_card_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            service, case = self.prepare_case(database)
            candidates = case["candidates"]["roles"]
            kwargs = {
                "case_id": int(case["case_id"]),
                "student_person_id": int(
                    candidates["student"][0]["person_id"]
                ),
                "student_member_open_id": "ou_student",
                "teacher_person_id": int(
                    candidates["teaching_teacher"][0]["person_id"]
                ),
                "teacher_member_open_id": "ou_teacher",
                "admin_person_id": int(
                    candidates["academic_admin"][0]["person_id"]
                ),
                "admin_member_open_id": "ou_admin",
            }
            with self.assertRaises(ValueError):
                service.confirm_case(
                    card_version=int(case["card_version"]),
                    operator_open_id="ou_other_admin",
                    **kwargs,
                )
            with self.assertRaises(ValueError):
                service.confirm_case(
                    card_version=int(case["card_version"]) - 1,
                    operator_open_id="ou_admin",
                    **kwargs,
                )

    def test_duplicate_case_and_student_conflict_are_safe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            service, first_case = self.prepare_case(database)
            self.confirm(service, first_case)
            first = database.ensure_onboarding_case(
                chat_id="oc_new", case_type="membership_change"
            )
            second = database.ensure_onboarding_case(
                chat_id="oc_new", case_type="membership_change"
            )
            self.assertEqual(first, second)

            self.seed_chat(database, "oc_second")
            second_case = service.case_detail(
                int(
                    [
                        row
                        for row in service.list_cases()
                        if row["chat_id"] == "oc_second"
                    ][0]["case_id"]
                )
            )
            with self.assertRaises(BusinessConflictError):
                self.confirm(service, second_case)
            blocked = service.case_detail(int(second_case["case_id"]))
            self.assertEqual(blocked["status"], "blocked_conflict")
            self.assertEqual(
                database.stats()["student_chat_assignments"], 1
            )

    def test_member_change_creates_auditable_case(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            service, case = self.prepare_case(database)
            self.confirm(service, case)
            record = {
                "received_at": "2026-06-24T10:00:00+08:00",
                "event_name": "im.chat.member.user.deleted_v1",
                "payload": {
                    "header": {
                        "event_id": "evt-member-delete",
                        "app_id": "cli_test",
                        "tenant_key": "tenant_school",
                    },
                    "event": {
                        "chat_id": "oc_new",
                        "users": [
                            {
                                "user_id": {"open_id": "ou_teacher"},
                                "name": "教学老师账号",
                                "tenant_key": "tenant_teacher",
                            }
                        ],
                    },
                },
            }
            self.assertTrue(database.ingest_event(record))
            self.assertFalse(database.ingest_event(record))
            cases = [
                item
                for item in service.list_cases()
                if item["case_type"] == "membership_change"
            ]
            self.assertEqual(len(cases), 1)

    def test_message_processing_is_idempotent_and_retryable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            database.upsert_messages(
                [
                    {
                        "message_id": "om_post",
                        "chat_id": "oc_message",
                        "msg_type": "post",
                        "body_parsed": {
                            "title": "周总结",
                            "content": [[{"tag": "text", "text": "完成作业"}]],
                        },
                    }
                ]
            )
            database.upsert_messages(
                [
                    {
                        "message_id": "om_post",
                        "chat_id": "oc_message",
                        "msg_type": "post",
                        "body_parsed": {
                            "title": "周总结",
                            "content": [[{"tag": "text", "text": "完成作业"}]],
                        },
                    }
                ]
            )
            with database.session() as connection:
                row = connection.execute(
                    """
                    SELECT status, normalized_text, attempt_count
                    FROM message_processing
                    WHERE message_id = 'om_post'
                    """
                ).fetchone()
            self.assertEqual(row["status"], "processed")
            self.assertIn("周总结", row["normalized_text"])
            self.assertIn("完成作业", row["normalized_text"])
            self.assertEqual(row["attempt_count"], 2)

    def test_legacy_database_is_backed_up_and_migrated_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            database = Database(path)
            with database.session() as connection:
                connection.execute(
                    """
                    INSERT INTO chats (
                        chat_id, external, active, first_seen_at, updated_at
                    )
                    VALUES ('oc_legacy', 1, 1, 'now', 'now')
                    """
                )
                connection.execute(
                    """
                    INSERT INTO members (
                        chat_id, member_id, name, tenant_key,
                        is_external, active, first_seen_at, updated_at
                    )
                    VALUES (
                        'oc_legacy', 'ou_legacy', '旧学生',
                        'tenant_external', 1, 1, 'now', 'now'
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO student_bindings (
                        student_id, chat_id, external_member_id,
                        external_tenant_key, external_name, status,
                        confirmed_by, confirmed_at, updated_at
                    )
                    VALUES (
                        '0001', 'oc_legacy', 'ou_legacy',
                        'tenant_external', '旧学生', 'confirmed',
                        'tester', 'now', 'now'
                    )
                    """
                )
            business_tables = (
                "message_processing",
                "card_deliveries",
                "student_admin_assignments",
                "student_teacher_assignments",
                "student_chat_assignments",
                "chat_onboarding_cases",
                "roster_import_runs",
                "feishu_identities",
                "business_audit",
                "people",
                "schema_migrations",
            )
            raw = sqlite3.connect(path)
            try:
                raw.execute("PRAGMA foreign_keys = OFF")
                for table in business_tables:
                    raw.execute(f"DROP TABLE IF EXISTS {table}")
                raw.commit()
            finally:
                raw.close()

            migrated = Database(path)
            self.assertIsNotNone(migrated.pre_migration_backup)
            self.assertTrue(migrated.pre_migration_backup.exists())
            self.assertEqual(migrated.stats()["people"], 1)
            self.assertEqual(
                migrated.stats()["student_chat_assignments"], 1
            )
            cases = BusinessService(
                migrated, app_id="cli_test"
            ).list_cases()
            self.assertEqual(cases[0]["case_type"], "legacy_completion")
            reopened = Database(path)
            self.assertIsNone(reopened.pre_migration_backup)
            self.assertEqual(reopened.stats()["people"], 1)


if __name__ == "__main__":
    unittest.main()
