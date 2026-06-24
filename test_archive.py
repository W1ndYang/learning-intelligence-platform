import json
import tempfile
import unittest
from pathlib import Path

import archive


class ArchiveTests(unittest.TestCase):
    def test_infer_chat_ids_from_message_and_bot_event(self) -> None:
        records = [
            {
                "payload": {
                    "event": {"message": {"chat_id": "oc_message"}}
                }
            },
            {"payload": {"event": {"chat_id": "oc_bot"}}},
            {
                "payload": {
                    "event": {"message": {"chat_id": "oc_message"}}
                }
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            path.write_text(
                "\n".join(json.dumps(record) for record in records),
                encoding="utf-8",
            )
            self.assertEqual(
                archive.infer_chat_ids(path),
                ["oc_bot", "oc_message"],
            )

    def test_extract_image_and_file_resources(self) -> None:
        image = {
            "message_id": "om_image",
            "msg_type": "image",
            "body_parsed": {"image_key": "img_key"},
        }
        file_message = {
            "message_id": "om_file",
            "msg_type": "file",
            "body_parsed": {
                "file_key": "file_key",
                "file_name": "讲义.pdf",
            },
        }
        self.assertEqual(
            archive.extract_resources(image)[0]["resource_type"],
            "image",
        )
        self.assertEqual(
            archive.extract_resources(file_message)[0],
            {
                "file_key": "file_key",
                "resource_type": "file",
                "suggested_name": "讲义.pdf",
            },
        )

    def test_deleted_message_has_no_resources(self) -> None:
        message = {
            "deleted": True,
            "body_parsed": {"file_key": "file_key"},
        }
        self.assertEqual(archive.extract_resources(message), [])

    def test_merge_messages_replaces_existing_record(self) -> None:
        existing = {
            "om_1": {
                "message_id": "om_1",
                "create_time": 1,
                "updated": False,
            }
        }
        fetched = [
            {
                "message_id": "om_1",
                "create_time": 1,
                "updated": True,
            },
            {"message_id": "om_2", "create_time": 2},
        ]
        merged = archive.merge_messages(existing, fetched)
        self.assertEqual([item["message_id"] for item in merged], ["om_1", "om_2"])
        self.assertTrue(merged[0]["updated"])

    def test_safe_filename_removes_windows_invalid_characters(self) -> None:
        self.assertEqual(
            archive.safe_filename('a<b>c:d"e/f\\g|h?i*.pdf'),
            "a_b_c_d_e_f_g_h_i_.pdf",
        )

    def test_detect_ogg_extension(self) -> None:
        self.assertEqual(archive.detect_extension(b"OggS\x00\x02"), ".ogg")


if __name__ == "__main__":
    unittest.main()
