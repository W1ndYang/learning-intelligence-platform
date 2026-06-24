import json
from typing import Any

import lark_oapi as lark
from lark_oapi.event.callback.model.p2_card_action_trigger import (
    P2CardActionTrigger,
    P2CardActionTriggerResponse,
)

from business import BusinessService


def plain_text(content: str) -> dict[str, str]:
    return {"tag": "plain_text", "content": content}


def option(label: str, value: str | int) -> dict[str, Any]:
    return {"text": plain_text(label), "value": str(value)}


def select_element(
    *,
    name: str,
    label: str,
    options: list[dict[str, Any]],
    initial_option: str | int | None = None,
) -> dict[str, Any]:
    element: dict[str, Any] = {
        "tag": "select_static",
        "name": name,
        "required": True,
        "placeholder": plain_text(label),
        "options": options,
    }
    if initial_option not in (None, ""):
        element["initial_option"] = str(initial_option)
    return element


def matched_role(
    members: list[dict[str, Any]], role: str
) -> tuple[int | None, str | None]:
    matches = [
        member
        for member in members
        if member.get("person_type") == role
        and member.get("person_status") == "active"
    ]
    if len(matches) == 1:
        return int(matches[0]["person_id"]), str(matches[0]["member_id"])
    return None, None


def build_onboarding_card(case: dict[str, Any]) -> dict[str, Any]:
    case_id = int(case["case_id"])
    version = int(case["card_version"])
    status = str(case["status"])
    members = list(case.get("members") or [])
    candidates = dict(case.get("candidates") or {})
    roles = candidates.get("roles") or {}
    chat_name = case.get("chat_name") or case.get("chat_id")
    member_lines = []
    for member in members:
        matched = ""
        if member.get("person_id"):
            matched = (
                f" → {member.get('person_type')}/"
                f"{member.get('organization_id')} "
                f"{member.get('person_name')}"
            )
        external = "外部" if member.get("is_external") else "内部"
        member_lines.append(
            f"- {member.get('name') or '未命名'}（{external}）"
            f"`{member.get('member_id')}`{matched}"
        )
    summary = (
        f"**群：** {chat_name}\n"
        f"**Chat ID：** `{case.get('chat_id')}`\n"
        f"**任务：** {case.get('case_type')} / {status}\n\n"
        "**当前成员**\n"
        + ("\n".join(member_lines) if member_lines else "- 尚未同步")
    )
    body_elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": summary}
    ]
    if case.get("error_message"):
        body_elements.append(
            {
                "tag": "markdown",
                "content": f"⚠️ **当前阻塞：** {case['error_message']}",
            }
        )
    if status == "pending_confirmation":
        form_elements: list[dict[str, Any]] = []
        existing_student = candidates.get("existing_student")
        member_options = [
            option(
                f"{member.get('name') or '未命名'} | "
                f"{'外部' if member.get('is_external') else '内部'}",
                member["member_id"],
            )
            for member in members
        ]
        if existing_student:
            body_elements.append(
                {
                    "tag": "markdown",
                    "content": (
                        "**已有学生：** "
                        f"{existing_student['organization_id']} "
                        f"{existing_student['name']}"
                    ),
                }
            )
            existing_student_member = next(
                (
                    member["member_id"]
                    for member in members
                    if member.get("person_id")
                    == existing_student.get("student_person_id")
                ),
                None,
            )
            if not existing_student_member:
                form_elements.append(
                    select_element(
                        name="student_member_open_id",
                        label="选择已有学生对应的群成员",
                        options=member_options,
                    )
                )
        else:
            student_person, student_member = matched_role(
                members, "student"
            )
            form_elements.extend(
                [
                    select_element(
                        name="student_person_id",
                        label="选择学生档案",
                        options=[
                            option(
                                f"{item['organization_id']} | {item['name']}",
                                item["person_id"],
                            )
                            for item in roles.get("student", [])
                        ],
                        initial_option=student_person,
                    ),
                    select_element(
                        name="student_member_open_id",
                        label="选择学生对应的群成员",
                        options=member_options,
                        initial_option=student_member,
                    ),
                ]
            )
        teacher_person, teacher_member = matched_role(
            members, "teaching_teacher"
        )
        admin_person, admin_member = matched_role(
            members, "academic_admin"
        )
        form_elements.extend(
            [
                select_element(
                    name="teacher_person_id",
                    label="选择教学老师档案",
                    options=[
                        option(
                            f"{item['organization_id']} | {item['name']}",
                            item["person_id"],
                        )
                        for item in roles.get("teaching_teacher", [])
                    ],
                    initial_option=teacher_person,
                ),
                select_element(
                    name="teacher_member_open_id",
                    label="选择教学老师对应的群成员",
                    options=member_options,
                    initial_option=teacher_member,
                ),
                select_element(
                    name="admin_person_id",
                    label="选择负责教务档案",
                    options=[
                        option(
                            f"{item['organization_id']} | {item['name']}",
                            item["person_id"],
                        )
                        for item in roles.get("academic_admin", [])
                    ],
                    initial_option=admin_person,
                ),
                select_element(
                    name="admin_member_open_id",
                    label="选择教务对应的群成员",
                    options=member_options,
                    initial_option=admin_member,
                ),
                {
                    "tag": "button",
                    "name": "confirm_onboarding",
                    "form_action_type": "submit",
                    "text": plain_text("确认绑定"),
                    "type": "primary",
                    "width": "fill",
                    "behaviors": [
                        {
                            "type": "callback",
                            "value": {
                                "action": "confirm_onboarding",
                                "case_id": case_id,
                                "card_version": version,
                            },
                        }
                    ],
                },
            ]
        )
        body_elements.append(
            {
                "tag": "form",
                "name": "onboarding_form",
                "elements": form_elements,
            }
        )
        body_elements.extend(
            [
                {
                    "tag": "button",
                    "text": plain_text("稍后处理"),
                    "width": "fill",
                    "behaviors": [
                        {
                            "type": "callback",
                            "value": {
                                "action": "postpone_onboarding",
                                "case_id": case_id,
                                "card_version": version,
                            },
                        }
                    ],
                },
                {
                    "tag": "button",
                    "text": plain_text("标记异常"),
                    "type": "danger",
                    "width": "fill",
                    "behaviors": [
                        {
                            "type": "callback",
                            "value": {
                                "action": "mark_onboarding_anomaly",
                                "case_id": case_id,
                                "card_version": version,
                            },
                        }
                    ],
                },
            ]
        )
    else:
        body_elements.append(
            {
                "tag": "markdown",
                "content": (
                    "请先补齐名册或处理冲突，然后运行 "
                    f"`onboarding_tool.py resend --case-id {case_id}`。"
                ),
            }
        )
    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {
            "title": plain_text("学生群接入确认"),
            "subtitle": plain_text(f"任务 #{case_id} · v{version}"),
            "template": (
                "blue" if status == "pending_confirmation" else "orange"
            ),
        },
        "body": {"elements": body_elements},
    }


def completed_card(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "2.0",
        "header": {
            "title": plain_text("学生群绑定完成"),
            "template": "green",
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"✅ **学生：** "
                        f"{result['student']['organization_id']} "
                        f"{result['student']['name']}\n"
                        f"**教学老师：** "
                        f"{result['teacher']['organization_id']} "
                        f"{result['teacher']['name']}\n"
                        f"**负责教务：** "
                        f"{result['admin']['organization_id']} "
                        f"{result['admin']['name']}\n"
                        f"**Chat ID：** `{result['chat_id']}`"
                    ),
                }
            ]
        },
    }


def anomaly_card(case_id: int, reason: str) -> dict[str, Any]:
    return {
        "schema": "2.0",
        "header": {
            "title": plain_text("接入任务已标记异常"),
            "template": "orange",
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"任务 #{case_id}\n\n原因：{reason}",
                }
            ]
        },
    }


def callback_response(
    *,
    toast_type: str,
    content: str,
    card: dict[str, Any] | None = None,
) -> P2CardActionTriggerResponse:
    payload: dict[str, Any] = {
        "toast": {"type": toast_type, "content": content}
    }
    if card is not None:
        payload["card"] = {"type": "raw", "data": card}
    return P2CardActionTriggerResponse(payload)


def send_case_card(
    service: BusinessService,
    case: dict[str, Any],
    client: lark.Client,
) -> bool:
    recipient = str(case.get("assigned_open_id") or "")
    if not recipient:
        return False
    case_id = int(case["case_id"])
    version = int(case["card_version"])
    delivery_id = service.create_card_delivery(
        case_id, version, recipient
    )
    card = build_onboarding_card(case)
    request = (
        lark.im.v1.CreateMessageRequest.builder()
        .receive_id_type("open_id")
        .request_body(
            lark.im.v1.CreateMessageRequestBody.builder()
            .receive_id(recipient)
            .msg_type("interactive")
            .content(json.dumps(card, ensure_ascii=False))
            .uuid(f"onboarding-{case_id}-v{version}")
            .build()
        )
        .build()
    )
    try:
        response = client.im.v1.message.create(request)
        if not response.success():
            error = (
                f"code={response.code}, msg={response.msg}, "
                f"log_id={response.get_log_id()}"
            )
            service.finish_card_delivery(
                delivery_id, success=False, error=error
            )
            print(f"[接入卡片发送失败] case={case_id}: {error}", flush=True)
            return False
        message_id = (
            response.data.message_id if response.data is not None else None
        )
        service.finish_card_delivery(
            delivery_id, success=True, message_id=message_id
        )
        print(
            f"[接入卡片已发送] case={case_id}, recipient={recipient}",
            flush=True,
        )
        return True
    except Exception as error:
        service.finish_card_delivery(
            delivery_id, success=False, error=str(error)
        )
        print(
            f"[接入卡片发送失败] case={case_id}: {error}", flush=True
        )
        return False


def dispatch_pending_cards(
    service: BusinessService, client: lark.Client
) -> tuple[int, int]:
    sent = 0
    failed = 0
    for case in service.cases_for_delivery():
        if send_case_card(service, case, client):
            sent += 1
        else:
            failed += 1
    return sent, failed


def _form_value(
    form: dict[str, Any], key: str, *, required: bool = True
) -> str | None:
    value = form.get(key)
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = (
            value.get("value")
            or value.get("option")
            or value.get("input_value")
        )
    text = str(value).strip() if value not in (None, "") else ""
    if required and not text:
        raise ValueError(f"缺少表单字段：{key}")
    return text or None


def handle_card_action(
    service: BusinessService, data: P2CardActionTrigger
) -> P2CardActionTriggerResponse:
    try:
        event = data.event
        if event is None or event.action is None or event.operator is None:
            raise ValueError("卡片回调缺少必要字段")
        value = dict(event.action.value or {})
        form = dict(event.action.form_value or {})
        action = str(value.get("action") or "")
        case_id = int(value.get("case_id"))
        card_version = int(value.get("card_version"))
        operator_open_id = str(event.operator.open_id or "")
        if not operator_open_id:
            raise ValueError("无法识别操作人")
        if action == "postpone_onboarding":
            return callback_response(
                toast_type="info",
                content="任务已保留，可稍后继续处理。",
            )
        if action == "mark_onboarding_anomaly":
            reason = "教务在卡片中标记异常"
            service.mark_case_anomaly(
                case_id=case_id,
                card_version=card_version,
                operator_open_id=operator_open_id,
                reason=reason,
            )
            return callback_response(
                toast_type="success",
                content="已标记异常。",
                card=anomaly_card(case_id, reason),
            )
        if action != "confirm_onboarding":
            raise ValueError(f"不支持的卡片操作：{action}")
        case = service.case_detail(case_id)
        existing_student = (
            case.get("candidates") or {}
        ).get("existing_student")
        result = service.confirm_case(
            case_id=case_id,
            card_version=card_version,
            operator_open_id=operator_open_id,
            student_person_id=(
                int(_form_value(form, "student_person_id"))
                if not existing_student
                else None
            ),
            student_member_open_id=(
                _form_value(
                    form,
                    "student_member_open_id",
                    required=not existing_student,
                )
            ),
            teacher_person_id=int(
                _form_value(form, "teacher_person_id")
            ),
            teacher_member_open_id=str(
                _form_value(form, "teacher_member_open_id")
            ),
            admin_person_id=int(_form_value(form, "admin_person_id")),
            admin_member_open_id=str(
                _form_value(form, "admin_member_open_id")
            ),
        )
        return callback_response(
            toast_type="success",
            content="学生、教学老师和教务关系已建立。",
            card=completed_card(result),
        )
    except Exception as error:
        return callback_response(
            toast_type="error",
            content=str(error)[:200],
        )
