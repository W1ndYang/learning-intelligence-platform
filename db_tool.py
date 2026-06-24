import argparse
from pathlib import Path

from storage import DEFAULT_DB_PATH, Database


PROJECT_DIR = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="管理飞书采集 SQLite 数据库。")
    parser.add_argument(
        "command",
        choices=("import", "status", "retry-processing"),
        help=(
            "import 导入现有 JSON/JSONL；status 显示数据库统计；"
            "retry-processing 重试标准化失败消息。"
        ),
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite 数据库路径。",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="retry-processing 单次最多处理数量。",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    database = Database(args.database)
    if args.command == "import":
        inserted, duplicate = database.import_events_file(
            PROJECT_DIR / "events" / "events.jsonl"
        )
        archive_counts = database.import_archive(PROJECT_DIR / "archive")
        print(
            f"事件导入：新增={inserted}，已存在={duplicate}；"
            f"归档导入：{archive_counts}"
        )
    elif args.command == "retry-processing":
        count = database.retry_failed_message_processing(args.limit)
        print(f"已重试消息标准化：{count}")
    stats = database.stats()
    print(f"数据库：{database.path}")
    for name, count in stats.items():
        print(f"{name}: {count}")


if __name__ == "__main__":
    main()
