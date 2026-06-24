import tempfile
import unittest
from pathlib import Path

from storage import Database


class BindingTests(unittest.TestCase):
    def seed_external_group(self, database: Database) -> None:
        database.upsert_chat(
            {
                "chat_id": "oc_external",
                "name": "学生群",
                "external": True,
                "tenant_key": "tenant_school",
                "chat_status": "normal",
            }
        )
        database.replace_members(
            "oc_external",
            [
                {
                    "member_id": "ou_teacher",
                    "member_id_type": "open_id",
                    "name": "老师",
                    "tenant_key": "tenant_school",
                    "is_external": False,
                },
                {
                    "member_id": "ou_student",
                    "member_id_type": "open_id",
                    "name": "学生",
                    "tenant_key": "tenant_external",
                    "is_external": True,
                },
            ],
        )

    def test_bind_is_idempotent_and_audited(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "test.db")
            self.seed_external_group(database)
            first = database.bind_student(
                student_id="STU-001",
                chat_id="oc_external",
                confirmed_by="tester",
            )
            second = database.bind_student(
                student_id="STU-001",
                chat_id="oc_external",
                confirmed_by="tester",
            )
            self.assertEqual(first["binding_id"], second["binding_id"])
            self.assertEqual(database.stats()["confirmed_bindings"], 1)
            self.assertEqual(len(database.binding_audit()), 1)

    def test_bind_rejects_conflicting_student(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "test.db")
            self.seed_external_group(database)
            database.bind_student(
                student_id="STU-001",
                chat_id="oc_external",
                confirmed_by="tester",
            )
            with self.assertRaises(ValueError):
                database.bind_student(
                    student_id="STU-002",
                    chat_id="oc_external",
                    confirmed_by="tester",
                )

    def test_unbind_preserves_history_and_allows_rebind(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "test.db")
            self.seed_external_group(database)
            database.bind_student(
                student_id="STU-001",
                chat_id="oc_external",
                confirmed_by="tester",
            )
            database.unbind_student(
                student_id="STU-001",
                actor="tester",
                reason="测试解绑",
            )
            self.assertEqual(database.stats()["confirmed_bindings"], 0)
            database.bind_student(
                student_id="STU-002",
                chat_id="oc_external",
                confirmed_by="tester",
            )
            self.assertEqual(database.stats()["confirmed_bindings"], 1)
            self.assertEqual(len(database.binding_audit()), 3)

    def test_multiple_external_members_require_explicit_choice(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "test.db")
            self.seed_external_group(database)
            database.replace_members(
                "oc_external",
                [
                    {
                        "member_id": "ou_student",
                        "member_id_type": "open_id",
                        "name": "学生",
                        "tenant_key": "tenant_external",
                        "is_external": True,
                    },
                    {
                        "member_id": "ou_parent",
                        "member_id_type": "open_id",
                        "name": "家长",
                        "tenant_key": "tenant_parent",
                        "is_external": True,
                    },
                ],
            )
            with self.assertRaises(ValueError):
                database.bind_student(
                    student_id="STU-001",
                    chat_id="oc_external",
                    confirmed_by="tester",
                )
            binding = database.bind_student(
                student_id="STU-001",
                chat_id="oc_external",
                external_member_id="ou_student",
                confirmed_by="tester",
            )
            self.assertEqual(binding["external_member_id"], "ou_student")

    def test_messages_are_isolated_by_bound_chat(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "test.db")
            self.seed_external_group(database)
            database.upsert_messages(
                [
                    {
                        "message_id": "om_student",
                        "chat_id": "oc_external",
                        "msg_type": "text",
                        "create_time": "1000",
                        "body_parsed": {"text": "student message"},
                    },
                    {
                        "message_id": "om_other",
                        "chat_id": "oc_other",
                        "msg_type": "text",
                        "create_time": "2000",
                        "body_parsed": {"text": "other message"},
                    },
                ]
            )
            database.bind_student(
                student_id="STU-001",
                chat_id="oc_external",
                confirmed_by="tester",
            )
            messages = database.student_messages(student_id="STU-001")
            self.assertEqual([row["message_id"] for row in messages], ["om_student"])


if __name__ == "__main__":
    unittest.main()
