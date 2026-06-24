import argparse
import getpass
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
        description="管理新群确认和成员变化任务。"
    )
    parser.add_argument(
        "--database", type=Path, default=DEFAULT_DB_PATH
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list")
    list_parser.add_argument("--all", action="store_true")
    list_parser.add_argument("--status")

    show = subparsers.add_parser("show")
    show.add_argument("--case-id", type=int, required=True)

    resend = subparsers.add_parser("resend")
    resend.add_argument("--case-id", type=int, required=True)

    cancel = subparsers.add_parser("cancel")
    cancel.add_argument("--case-id", type=int, required=True)
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--actor", default=getpass.getuser())
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    database = Database(args.database)
    service = BusinessService(database)
    if args.command == "list":
        print_records(
            service.list_cases(
                include_closed=args.all, status=args.status
            )
        )
    elif args.command == "show":
        print_records([service.case_detail(args.case_id)])
    elif args.command == "resend":
        service.bump_case_version(args.case_id)
        print("已加入重发队列，运行中的采集器会在下一轮发送。")
    elif args.command == "cancel":
        print_records(
            [
                service.cancel_case(
                    args.case_id,
                    actor=args.actor,
                    reason=args.reason,
                )
            ]
        )


if __name__ == "__main__":
    main()
