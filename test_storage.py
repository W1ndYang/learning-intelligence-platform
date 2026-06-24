import tempfile
import unittest
from pathlib import Path

from storage import Database


class StorageTests(unittest.TestCase):
    def create_database(self, directory: str) -> Database:
        return Database(Path(directory) / "test.db")

    def test_duplicate_event_is_idempotent(self) -> None:
        record = {
            "received_at": "2026-06-22T20:00:00+08:00",
            "event_name": "im.message.receive_v1",
            "payload": {
                "header": {
                    "event_id": "event_1",
                    "tenant_key": "tenant_a",
                },
                "event": {
                    "sender": {
                        "sender_id": {"open_id": "ou_1"},
                        "sender_type": "user",
                        "tenant_key": "tenant_b",
                    },
                    "message": {
                        "message_id": "om_1",
                        "chat_id": "oc_1",
                        "message_type": "text",
                        "content": '{"text":"hello"}',
                        "create_time": "1000",
                        "update_time": "1000",
                    },
                },
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            self.assertTrue(database.ingest_event(record))
            self.assertFalse(database.ingest_event(record))
            self.assertEqual(database.stats()["events"], 1)
            self.assertEqual(database.stats()["messages"], 1)

    def test_recall_updates_existing_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            database.upsert_messages(
                [
                    {
                        "message_id": "om_1",
                        "chat_id": "oc_1",
                        "msg_type": "text",
                        "body_parsed": {"text": "hello"},
                    }
                ]
            )
            database.ingest_event(
                {
                    "received_at": "2026-06-22T20:00:00+08:00",
                    "event_name": "im.message.recalled_v1",
                    "payload": {
                        "header": {"event_id": "event_recall"},
                        "event": {
                            "message_id": "om_1",
                            "chat_id": "oc_1",
                            "recall_time": "2000",
                            "recall_type": "message_owner",
                        },
                    },
                }
            )
            with database.session() as connection:
                row = connection.execute(
                    "SELECT deleted, recall_time_ms, content_json "
                    "FROM messages WHERE message_id = 'om_1'"
                ).fetchone()
            self.assertEqual(row["deleted"], 1)
            self.assertEqual(row["recall_time_ms"], 2000)
            self.assertIn("hello", row["content_json"])

    def test_history_upsert_does_not_duplicate_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            message = {
                "message_id": "om_1",
                "chat_id": "oc_1",
                "msg_type": "text",
                "create_time": "1000",
                "body_parsed": {"text": "hello"},
            }
            database.upsert_messages([message])
            database.upsert_messages([message])
            self.assertEqual(database.stats()["messages"], 1)

    def test_replace_members_marks_missing_member_inactive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = self.create_database(directory)
            database.replace_members(
                "oc_1",
                [
                    {
                        "member_id": "ou_1",
                        "member_id_type": "open_id",
                        "name": "A",
                    },
                    {
                        "member_id": "ou_2",
                        "member_id_type": "open_id",
                        "name": "B",
                    },
                ],
            )
            database.replace_members(
                "oc_1",
                [
                    {
                        "member_id": "ou_1",
                        "member_id_type": "open_id",
                        "name": "A",
                    }
                ],
            )
            with database.session() as connection:
                row = connection.execute(
                    "SELECT active FROM members "
                    "WHERE chat_id = 'oc_1' AND member_id = 'ou_2'"
                ).fetchone()
            self.assertEqual(row["active"], 0)


if __name__ == "__main__":
    unittest.main()
