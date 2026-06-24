import argparse
from pathlib import Path
from typing import Any

from business import BusinessService
from storage import DEFAULT_DB_PATH, Database


def print_records(records: list[dict[str, Any]]) -> None:
    if not records:
        print("没有记录。")
        return
    for index, record in enumerate(records, start=1):
        print(f"[{index}]")
        for key, value in record.items():
            print(f"  {key}: {value if value is not None else ''}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按人员或群聊查询中心数据库。"
    )
    parser.add_argument(
        "--database", type=Path, default=DEFAULT_DB_PATH
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    show = subparsers.add_parser("show", help="查看人员档案。")
    show.add_argument("--organization-id", required=True)
    show.add_argument(
        "--type",
        choices=(
            "student",
            "teaching_teacher",
            "academic_admin",
            "other",
        ),
    )

    messages = subparsers.add_parser(
        "messages", help="按人员或群聊查看消息。"
    )
    target = messages.add_mutually_exclusive_group(required=True)
    target.add_argument("--student-id")
    target.add_argument("--teacher-id")
    target.add_argument("--admin-id")
    target.add_argument("--chat-id")
    messages.add_argument("--limit", type=int, default=50)
    messages.add_argument("--include-deleted", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    service = BusinessService(Database(args.database))
    if args.command == "show":
        person = service.person_by_organization_id(
            args.organization_id, args.type
        )
        print_records([person] if person else [])
        return
    if args.chat_id:
        records = service.messages_for_chat(
            chat_id=args.chat_id,
            limit=args.limit,
            include_deleted=args.include_deleted,
        )
    else:
        if args.student_id:
            organization_id = args.student_id
            person_type = "student"
        elif args.teacher_id:
            organization_id = args.teacher_id
            person_type = "teaching_teacher"
        else:
            organization_id = args.admin_id
            person_type = "academic_admin"
        records = service.messages_for_person(
            organization_id=organization_id,
            person_type=person_type,
            limit=args.limit,
            include_deleted=args.include_deleted,
        )
    print_records(records)


if __name__ == "__main__":
    main()
