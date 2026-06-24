import argparse
import getpass
import hashlib
from pathlib import Path
from typing import Any

from business import BusinessService
from roster import read_roster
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
        description="校验、导入和查看中心人员名册。"
    )
    parser.add_argument(
        "--database", type=Path, default=DEFAULT_DB_PATH
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser("validate", help="只校验名册。")
    validate.add_argument("--file", type=Path, required=True)

    import_parser = subparsers.add_parser("import", help="导入名册。")
    import_parser.add_argument("--file", type=Path, required=True)
    import_parser.add_argument("--dry-run", action="store_true")
    import_parser.add_argument(
        "--actor", default=getpass.getuser(), help="导入操作人。"
    )

    list_parser = subparsers.add_parser("list", help="列出人员。")
    list_parser.add_argument(
        "--type",
        choices=(
            "student",
            "teaching_teacher",
            "academic_admin",
            "other",
        ),
    )
    list_parser.add_argument("--all", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    database = Database(args.database)
    service = BusinessService(database)
    if args.command in {"validate", "import"}:
        actor = getattr(args, "actor", getpass.getuser())
        is_dry_run = args.command == "validate" or args.dry_run
        try:
            rows, digest = read_roster(args.file)
            result = service.import_roster(
                rows,
                source_file=args.file,
                file_sha256=digest,
                actor=actor,
                dry_run=is_dry_run,
            )
        except Exception as error:
            if not is_dry_run:
                digest = (
                    hashlib.sha256(args.file.read_bytes()).hexdigest()
                    if args.file.exists()
                    else hashlib.sha256(
                        str(args.file).encode("utf-8")
                    ).hexdigest()
                )
                service.record_roster_import_failure(
                    source_file=args.file,
                    file_sha256=digest,
                    actor=actor,
                    error=str(error),
                )
            raise
        print(
            f"名册校验通过：行数={result['rows']}；"
            f"新增={result['inserted']}；更新={result['updated']}；"
            f"dry_run={result['dry_run']}"
        )
    elif args.command == "list":
        print_records(
            service.list_people(
                person_type=args.type,
                include_inactive=args.all,
            )
        )


if __name__ == "__main__":
    main()
