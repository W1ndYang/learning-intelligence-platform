import argparse
import getpass
from datetime import datetime
from pathlib import Path
from typing import Any

from storage import DEFAULT_DB_PATH, Database


def format_time_ms(value: Any) -> str:
    if value in (None, ""):
        return ""
    try:
        return datetime.fromtimestamp(int(value) / 1000).astimezone().isoformat()
    except (TypeError, ValueError, OSError):
        return str(value)


def print_records(records: list[dict[str, Any]]) -> None:
    if not records:
        print("没有记录。")
        return
    for index, record in enumerate(records, start=1):
        print(f"[{index}]")
        for key, value in record.items():
            if key == "last_message_time_ms":
                value = format_time_ms(value)
                key = "last_message_time"
            print(f"  {key}: {value if value is not None else ''}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="人工确认飞书群与学生档案的绑定关系。"
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite 数据库路径。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "candidates",
        help="列出包含外部成员但尚未绑定学生的群。",
    )

    list_parser = subparsers.add_parser("list", help="列出学生绑定。")
    list_parser.add_argument("--all", action="store_true", help="包含已解绑记录。")
    list_parser.add_argument("--student-id")
    list_parser.add_argument("--chat-id")

    bind_parser = subparsers.add_parser("bind", help="确认学生与群的绑定。")
    bind_parser.add_argument("--student-id", required=True, help="机构内部学生编号。")
    bind_parser.add_argument("--chat-id", required=True)
    bind_parser.add_argument(
        "--external-member-id",
        help="群内有多个外部成员时必须明确指定其 Open ID。",
    )
    bind_parser.add_argument(
        "--confirmed-by",
        default=getpass.getuser(),
        help="确认人，默认当前 Windows 用户。",
    )
    bind_parser.add_argument("--notes", help="可选备注。")

    unbind_parser = subparsers.add_parser("unbind", help="停用绑定并保留审计记录。")
    target = unbind_parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--student-id")
    target.add_argument("--chat-id")
    unbind_parser.add_argument(
        "--actor",
        default=getpass.getuser(),
        help="操作人，默认当前 Windows 用户。",
    )
    unbind_parser.add_argument("--reason", required=True, help="解绑原因。")

    audit_parser = subparsers.add_parser("audit", help="查看绑定和解绑审计记录。")
    audit_parser.add_argument("--student-id")
    audit_parser.add_argument("--chat-id")

    messages_parser = subparsers.add_parser(
        "messages",
        help="按学生编号查看其当前绑定群的消息。",
    )
    messages_parser.add_argument("--student-id", required=True)
    messages_parser.add_argument("--limit", type=int, default=50)
    messages_parser.add_argument(
        "--include-deleted",
        action="store_true",
        help="包含已撤回或删除消息。",
    )

    return parser.parse_args()


def main() -> None:
    args = parse_args()
    database = Database(args.database)

    if args.command == "candidates":
        print_records(database.binding_candidates())
    elif args.command == "list":
        print_records(
            database.list_bindings(
                include_inactive=args.all,
                student_id=args.student_id,
                chat_id=args.chat_id,
            )
        )
    elif args.command == "bind":
        binding = database.bind_student(
            student_id=args.student_id,
            chat_id=args.chat_id,
            external_member_id=args.external_member_id,
            confirmed_by=args.confirmed_by,
            notes=args.notes,
        )
        print("绑定成功：")
        print_records([binding])
    elif args.command == "unbind":
        binding = database.unbind_student(
            actor=args.actor,
            student_id=args.student_id,
            chat_id=args.chat_id,
            reason=args.reason,
        )
        print("绑定已停用，审计记录已保留：")
        print_records([binding])
    elif args.command == "audit":
        print_records(
            database.binding_audit(
                student_id=args.student_id,
                chat_id=args.chat_id,
            )
        )
    elif args.command == "messages":
        print_records(
            database.student_messages(
                student_id=args.student_id,
                limit=args.limit,
                include_deleted=args.include_deleted,
            )
        )


if __name__ == "__main__":
    main()
