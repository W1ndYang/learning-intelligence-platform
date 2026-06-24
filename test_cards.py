import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger,
)

from business import BusinessService
from cards import build_onboarding_card, handle_card_action, send_case_card
from storage import Database


class FakeResponse:
    code = 0
    msg = "ok"
    data = SimpleNamespace(message_id="om_card")

    def success(self) -> bool:
        return True

    def get_log_id(self) -> str:
        return "log-test"


class FakeMessageService:
    def __init__(self) -> None:
        self.requests = []

    def create(self, request):
        self.requests.append(request)
        return FakeResponse()


class FakeClient:
    def __init__(self) -> None:
        self.message_service = FakeMessageService()
        self.im = SimpleNamespace(
            v1=SimpleNamespace(message=self.message_service)
        )


class CardTests(unittest.TestCase):
    def prepare(self, directory: str):
        database = Database(Path(directory) / "test.db")
        database.upsert_chat(
            {
                "chat_id": "oc_card",
                "name": "卡片测试群",
                "external": True,
                "tenant_key": "tenant_school",
                "chat_status": "normal",
            }
        )
        database.replace_members(
            "oc_card",
            [
                {
                    "member_id": "ou_student",
                    "name": "学生账号",
                    "tenant_key": "tenant_student",
                    "is_external": True,
                },
                {
                    "member_id": "ou_teacher",
                    "name": "老师账号",
                    "tenant_key": "tenant_teacher",
                    "is_external": True,
                },
                {
                    "member_id": "ou_admin",
                    "name": "教务账号",
                    "tenant_key": "tenant_school",
                    "is_external": False,
                },
            ],
        )
        service = BusinessService(database, app_id="cli_test")
        service.import_roster(
            [
                {
                    "person_type": "student",
                    "organization_id": "0001",
                    "name": "学生甲",
                    "status": "active",
                    "can_handle_new_groups": False,
                    "open_id": "",
                    "notes": "",
                },
                {
                    "person_type": "teaching_teacher",
                    "organization_id": "T001",
                    "name": "老师甲",
                    "status": "active",
                    "can_handle_new_groups": False,
                    "open_id": "",
                    "notes": "",
                },
                {
                    "person_type": "academic_admin",
                    "organization_id": "A001",
                    "name": "教务甲",
                    "status": "active",
                    "can_handle_new_groups": True,
                    "open_id": "ou_admin",
                    "notes": "",
                },
            ],
            source_file="cards.csv",
            actor="tester",
        )
        case = service.case_detail(
            int(service.list_cases()[0]["case_id"])
        )
        return database, service, case

    def test_card_build_and_delivery_are_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database, service, case = self.prepare(directory)
            card = build_onboarding_card(case)
            self.assertEqual(card["schema"], "2.0")
            self.assertEqual(
                card["header"]["title"]["content"], "学生群接入确认"
            )
            form = next(
                element
                for element in card["body"]["elements"]
                if element["tag"] == "form"
            )
            submit = next(
                element
                for element in form["elements"]
                if element["tag"] == "button"
            )
            self.assertEqual(submit["form_action_type"], "submit")
            client = FakeClient()
            self.assertTrue(send_case_card(service, case, client))
            self.assertEqual(len(client.message_service.requests), 1)
            with database.session() as connection:
                delivery = connection.execute(
                    "SELECT * FROM card_deliveries"
                ).fetchone()
            self.assertEqual(delivery["status"], "sent")
            self.assertEqual(delivery["message_id"], "om_card")
            self.assertEqual(service.cases_for_delivery(), [])

    def test_card_callback_confirms_relationships(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database, service, case = self.prepare(directory)
            roles = case["candidates"]["roles"]
            callback = P2CardActionTrigger(
                {
                    "event": {
                        "operator": {"open_id": "ou_admin"},
                        "action": {
                            "value": {
                                "action": "confirm_onboarding",
                                "case_id": case["case_id"],
                                "card_version": case["card_version"],
                            },
                            "form_value": {
                                "student_person_id": str(
                                    roles["student"][0]["person_id"]
                                ),
                                "student_member_open_id": "ou_student",
                                "teacher_person_id": str(
                                    roles["teaching_teacher"][0][
                                        "person_id"
                                    ]
                                ),
                                "teacher_member_open_id": "ou_teacher",
                                "admin_person_id": str(
                                    roles["academic_admin"][0]["person_id"]
                                ),
                                "admin_member_open_id": "ou_admin",
                            },
                        },
                    }
                }
            )
            response = handle_card_action(service, callback)
            self.assertEqual(response.toast.type, "success")
            self.assertEqual(response.card.type, "raw")
            self.assertEqual(
                database.stats()["student_teacher_assignments"], 1
            )
            stale = handle_card_action(service, callback)
            self.assertEqual(stale.toast.type, "error")


if __name__ == "__main__":
    unittest.main()
