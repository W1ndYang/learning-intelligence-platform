import argparse
import json
import mimetypes
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    GetChatMembersRequest,
    GetChatRequest,
    GetMessageResourceRequest,
    ListChatRequest,
    ListMessageRequest,
)
from storage import DEFAULT_DB_PATH, Database


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_EVENTS_FILE = PROJECT_DIR / "events" / "events.jsonl"
DEFAULT_ARCHIVE_DIR = PROJECT_DIR / "archive"
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class FeishuApiError(RuntimeError):
    def __init__(self, operation: str, response: Any) -> None:
        self.operation = operation
        self.code = getattr(response, "code", None)
        self.msg = getattr(response, "msg", "") or ""
        self.log_id = response.get_log_id() if hasattr(response, "get_log_id") else None
        self.troubleshooter = (
            response.get_troubleshooter()
            if hasattr(response, "get_troubleshooter")
            else None
        )
        details = f"{operation}失败：code={self.code}, msg={self.msg}"
        if self.log_id:
            details += f", log_id={self.log_id}"
        super().__init__(details)

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "code": self.code,
            "msg": self.msg,
            "log_id": self.log_id,
            "troubleshooter": self.troubleshooter,
        }


def now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量 {name}")
    return value


def build_client() -> lark.Client:
    return (
        lark.Client.builder()
        .app_id(require_env("FEISHU_APP_ID"))
        .app_secret(require_env("FEISHU_APP_SECRET"))
        .log_level(lark.LogLevel.INFO)
        .build()
    )


def ensure_success(operation: str, response: Any) -> None:
    if not response.success():
        raise FeishuApiError(operation, response)


def to_jsonable(value: Any) -> Any:
    raw = lark.JSON.marshal(value)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.write("\n")
    temp_path.replace(path)


def read_jsonl_by_id(path: Path, key: str) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return records
    with path.open("r", encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            record = json.loads(line)
            record_id = record.get(key)
            if record_id:
                records[str(record_id)] = record
    return records


def write_jsonl(path: Path, records: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    temp_path.replace(path)


def load_event_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not path.exists():
        return records
    with path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as error:
                print(f"[警告] 忽略事件文件第 {line_number} 行：{error}", file=sys.stderr)
    return records


def infer_chat_ids(events_file: Path) -> list[str]:
    chat_ids: set[str] = set()
    for record in load_event_records(events_file):
        event = record.get("payload", {}).get("event", {})
        message = event.get("message") or {}
        chat_id = message.get("chat_id") or event.get("chat_id")
        if chat_id:
            chat_ids.add(str(chat_id))
    return sorted(chat_ids)


def safe_filename(value: str, fallback: str = "resource") -> str:
    cleaned = INVALID_FILENAME_CHARS.sub("_", value).strip().rstrip(". ")
    if not cleaned:
        cleaned = fallback
    return cleaned[:140]


def parse_content(content: Any) -> dict[str, Any]:
    if isinstance(content, dict):
        return content
    if not isinstance(content, str) or not content:
        return {}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {"raw": content}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def normalize_message(message: Any) -> dict[str, Any]:
    record = to_jsonable(message)
    body = record.get("body") or {}
    record["body_parsed"] = parse_content(body.get("content"))
    record["archived_at"] = now_iso()
    return record


def extract_resources(message: dict[str, Any]) -> list[dict[str, str]]:
    if message.get("deleted"):
        return []
    content = message.get("body_parsed") or parse_content(
        (message.get("body") or {}).get("content")
    )
    resources: list[dict[str, str]] = []
    image_key = content.get("image_key")
    if image_key:
        resources.append(
            {
                "file_key": str(image_key),
                "resource_type": "image",
                "suggested_name": "image",
            }
        )
    file_key = content.get("file_key")
    if file_key:
        suggested_name = (
            content.get("file_name")
            or content.get("name")
            or str(message.get("msg_type") or "file")
        )
        resources.append(
            {
                "file_key": str(file_key),
                "resource_type": "file",
                "suggested_name": str(suggested_name),
            }
        )
    return resources


def list_chats(client: lark.Client) -> list[Any]:
    items: list[Any] = []
    page_token = ""
    while True:
        builder = ListChatRequest.builder().page_size(50)
        if page_token:
            builder = builder.page_token(page_token)
        response = client.im.v1.chat.list(builder.build())
        ensure_success("获取机器人所在群列表", response)
        data = response.data
        items.extend(data.items or [])
        if not data.has_more:
            break
        page_token = data.page_token or ""
        if not page_token:
            break
    return items


def get_chat(client: lark.Client, chat_id: str) -> dict[str, Any]:
    request = (
        GetChatRequest.builder()
        .chat_id(chat_id)
        .user_id_type("open_id")
        .build()
    )
    response = client.im.v1.chat.get(request)
    ensure_success(f"获取群信息 {chat_id}", response)
    data = to_jsonable(response.data)
    data["chat_id"] = chat_id
    data["synced_at"] = now_iso()
    return data


def get_members(client: lark.Client, chat_id: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page_token = ""
    while True:
        builder = (
            GetChatMembersRequest.builder()
            .chat_id(chat_id)
            .member_id_type("open_id")
            .page_size(100)
        )
        if page_token:
            builder = builder.page_token(page_token)
        response = client.im.v1.chat_members.get(builder.build())
        ensure_success(f"获取群成员 {chat_id}", response)
        data = response.data
        items.extend(to_jsonable(item) for item in (data.items or []))
        if not data.has_more:
            break
        page_token = data.page_token or ""
        if not page_token:
            break
    return items


def get_history(
    client: lark.Client,
    chat_id: str,
    start_time: int | None,
    end_time: int | None,
    max_messages: int,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    page_token = ""
    while True:
        builder = (
            ListMessageRequest.builder()
            .container_id_type("chat")
            .container_id(chat_id)
            .sort_type("ByCreateTimeAsc")
            .page_size(50)
        )
        if start_time is not None:
            builder = builder.start_time(str(start_time))
        if end_time is not None:
            builder = builder.end_time(str(end_time))
        if page_token:
            builder = builder.page_token(page_token)
        response = client.im.v1.message.list(builder.build())
        ensure_success(f"获取历史消息 {chat_id}", response)
        data = response.data
        for message in data.items or []:
            items.append(normalize_message(message))
            if max_messages and len(items) >= max_messages:
                return items
        if not data.has_more:
            break
        page_token = data.page_token or ""
        if not page_token:
            break
    return items


def detect_extension(data: bytes) -> str | None:
    if data.startswith(b"OggS"):
        return ".ogg"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"%PDF-"):
        return ".pdf"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return ".mp4"
    return None


def resource_extension(
    response: Any, resource_type: str, data: bytes = b""
) -> str:
    response_name = getattr(response, "file_name", None)
    if response_name:
        suffix = Path(response_name).suffix
        if suffix:
            return suffix
    headers = getattr(getattr(response, "raw", None), "headers", {}) or {}
    content_type = str(headers.get("Content-Type", "")).split(";", 1)[0].strip()
    suffix = mimetypes.guess_extension(content_type) if content_type else None
    if suffix == ".jpe":
        suffix = ".jpg"
    if suffix and suffix != ".bin":
        return suffix
    detected = detect_extension(data)
    if detected:
        return detected
    return ".bin" if resource_type == "file" else ".img"


def download_resource(
    client: lark.Client,
    message_id: str,
    resource: dict[str, str],
    media_dir: Path,
) -> dict[str, Any]:
    file_key = resource["file_key"]
    resource_type = resource["resource_type"]
    request = (
        GetMessageResourceRequest.builder()
        .message_id(message_id)
        .file_key(file_key)
        .type(resource_type)
        .build()
    )
    response = client.im.v1.message_resource.get(request)
    ensure_success(f"下载消息资源 {message_id}/{file_key}", response)

    data = response.file.read()
    suggested = safe_filename(resource["suggested_name"])
    suggested_path = Path(suggested)
    extension = suggested_path.suffix or resource_extension(
        response, resource_type, data
    )
    stem = safe_filename(suggested_path.stem or suggested)
    key_tail = safe_filename(file_key[-12:])
    filename = f"{safe_filename(message_id)}_{resource_type}_{key_tail}_{stem}{extension}"
    target = media_dir / filename
    media_dir.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_suffix(target.suffix + ".tmp")
    with temp_path.open("wb") as file:
        file.write(data)
    temp_path.replace(target)
    return {
        "status": "downloaded",
        "path": str(target.relative_to(media_dir.parent)),
        "size": len(data),
        "downloaded_at": now_iso(),
        "response_file_name": getattr(response, "file_name", None),
    }


def resource_manifest_key(
    message_id: str, file_key: str, resource_type: str
) -> str:
    return f"{message_id}:{resource_type}:{file_key}"


def repair_download_extension(
    chat_dir: Path, entry: dict[str, Any]
) -> dict[str, Any]:
    relative_path = entry.get("path")
    if entry.get("status") != "downloaded" or not relative_path:
        return entry
    current_path = chat_dir / relative_path
    if not current_path.exists() or current_path.suffix.lower() != ".bin":
        return entry
    with current_path.open("rb") as file:
        extension = detect_extension(file.read(32))
    if not extension:
        return entry
    target_path = current_path.with_suffix(extension)
    if target_path.exists():
        current_path.unlink()
    else:
        current_path.replace(target_path)
    repaired = dict(entry)
    repaired["path"] = str(target_path.relative_to(chat_dir))
    repaired["detected_extension"] = extension
    repaired["extension_repaired_at"] = now_iso()
    return repaired


def merge_messages(
    existing: dict[str, dict[str, Any]],
    fetched: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = dict(existing)
    for message in fetched:
        message_id = message.get("message_id")
        if message_id:
            merged[str(message_id)] = message
    return sorted(
        merged.values(),
        key=lambda item: (
            int(item.get("create_time") or 0),
            str(item.get("message_id") or ""),
        ),
    )


def _archive_chat_impl(
    client: lark.Client,
    chat_id: str,
    output_dir: Path,
    start_time: int | None,
    end_time: int | None,
    max_messages: int,
    download_media: bool,
    database: Database | None,
) -> dict[str, Any]:
    chat_dir = output_dir / safe_filename(chat_id)
    chat_info = get_chat(client, chat_id)
    members = get_members(client, chat_id)
    own_tenant_key = chat_info.get("tenant_key")
    for member in members:
        member_tenant = member.get("tenant_key")
        member["is_external"] = (
            bool(member_tenant and own_tenant_key)
            and member_tenant != own_tenant_key
        )
    write_json(chat_dir / "chat.json", chat_info)
    write_json(
        chat_dir / "members.json",
        {"chat_id": chat_id, "synced_at": now_iso(), "items": members},
    )
    if database:
        database.upsert_chat(chat_info)
        database.replace_members(chat_id, members)

    fetched = get_history(client, chat_id, start_time, end_time, max_messages)
    messages_path = chat_dir / "messages.jsonl"
    existing = read_jsonl_by_id(messages_path, "message_id")
    merged = merge_messages(existing, fetched)
    write_jsonl(messages_path, merged)
    if database:
        database.upsert_messages(fetched)

    manifest_path = chat_dir / "resources.json"
    manifest = read_json(manifest_path, {"chat_id": chat_id, "items": {}})
    manifest.setdefault("items", {})
    downloaded = 0
    failed = 0
    if download_media:
        if chat_info.get("external"):
            print(
                "[提示] 这是外部群。飞书官方文档注明消息资源下载可能返回 "
                "234009（暂不支持外部群）。本次仍会逐项实测。"
            )
        for message in fetched:
            message_id = str(message.get("message_id") or "")
            if not message_id:
                continue
            for resource in extract_resources(message):
                key = resource_manifest_key(
                    message_id,
                    resource["file_key"],
                    resource["resource_type"],
                )
                previous = manifest["items"].get(key) or {}
                previous = repair_download_extension(chat_dir, previous)
                if previous:
                    manifest["items"][key] = previous
                    if database:
                        database.upsert_resource(previous)
                previous_path = previous.get("path")
                if (
                    previous.get("status") == "downloaded"
                    and previous_path
                    and (chat_dir / previous_path).exists()
                ):
                    continue
                entry = {
                    "message_id": message_id,
                    **resource,
                    "last_attempt_at": now_iso(),
                }
                try:
                    entry.update(
                        download_resource(
                            client,
                            message_id,
                            resource,
                            chat_dir / "media",
                        )
                    )
                    downloaded += 1
                    print(
                        f"[已下载] {message.get('msg_type')} "
                        f"{message_id} -> {entry['path']}"
                    )
                except FeishuApiError as error:
                    entry.update({"status": "failed", "error": error.as_dict()})
                    failed += 1
                    print(f"[下载失败] {error}", file=sys.stderr)
                manifest["items"][key] = entry
                if database:
                    database.upsert_resource(entry)
                manifest["updated_at"] = now_iso()
                write_json(manifest_path, manifest)
    manifest["updated_at"] = now_iso()
    write_json(manifest_path, manifest)

    return {
        "chat_id": chat_id,
        "name": chat_info.get("name"),
        "external": chat_info.get("external"),
        "members": len(members),
        "fetched_messages": len(fetched),
        "total_archived_messages": len(merged),
        "downloaded": downloaded,
        "download_failed": failed,
        "path": str(chat_dir),
    }


def archive_chat(
    client: lark.Client,
    chat_id: str,
    output_dir: Path,
    start_time: int | None,
    end_time: int | None,
    max_messages: int,
    download_media: bool,
    database: Database | None = None,
) -> dict[str, Any]:
    if database:
        database.mark_sync_started(chat_id, start_time, end_time)
    try:
        result = _archive_chat_impl(
            client=client,
            chat_id=chat_id,
            output_dir=output_dir,
            start_time=start_time,
            end_time=end_time,
            max_messages=max_messages,
            download_media=download_media,
            database=database,
        )
    except Exception as error:
        if database:
            database.mark_sync_failure(chat_id, str(error))
        raise
    if database:
        database.mark_sync_success(chat_id, result["fetched_messages"])
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="补采飞书群历史消息、群成员信息并下载消息资源。"
    )
    parser.add_argument(
        "--chat-id",
        action="append",
        default=[],
        help="指定群 chat_id；可重复传入。省略时从 events/events.jsonl 推断。",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="向前补采天数，默认 7 天。",
    )
    parser.add_argument(
        "--all-history",
        action="store_true",
        help="不设置开始时间，遍历接口可见的全部历史消息。",
    )
    parser.add_argument(
        "--max-messages",
        type=int,
        default=5000,
        help="每个群单次最多读取消息数；0 表示不限制，默认 5000。",
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="只补采历史消息，不下载媒体资源。",
    )
    parser.add_argument(
        "--list-chats",
        action="store_true",
        help="仅列出机器人所在群，不执行归档。",
    )
    parser.add_argument(
        "--events-file",
        type=Path,
        default=DEFAULT_EVENTS_FILE,
        help="用于推断 chat_id 的实时事件文件。",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_ARCHIVE_DIR,
        help="归档输出目录。",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite 数据库路径。",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.days < 0:
        raise RuntimeError("--days 不能小于 0")
    if args.max_messages < 0:
        raise RuntimeError("--max-messages 不能小于 0")

    database = Database(args.database)
    database.import_events_file(args.events_file)
    database.import_archive(args.output)
    client = build_client()
    if args.list_chats:
        chats = list_chats(client)
        if not chats:
            print("机器人当前不在任何可见群聊中。")
            return 0
        for chat in chats:
            print(
                f"{chat.chat_id}\t"
                f"external={chat.external}\t"
                f"name={chat.name or ''}"
            )
        return 0

    chat_ids = list(dict.fromkeys(args.chat_id))
    if not chat_ids:
        chat_ids = infer_chat_ids(args.events_file)
        if chat_ids:
            print(
                f"已从 {args.events_file} 发现 {len(chat_ids)} 个群："
                + ", ".join(chat_ids)
            )
    if not chat_ids:
        chats = list_chats(client)
        chat_ids = [chat.chat_id for chat in chats if chat.chat_id]
        print(f"事件文件没有 chat_id，将处理机器人所在的 {len(chat_ids)} 个群。")
    if not chat_ids:
        print("没有找到可处理的群。")
        return 0

    end_time = int(datetime.now(timezone.utc).timestamp())
    start_time = None
    if not args.all_history:
        start_time = int(
            (datetime.now(timezone.utc) - timedelta(days=args.days)).timestamp()
        )

    failures = 0
    for chat_id in chat_ids:
        print(f"\n[开始] 同步群 {chat_id}")
        try:
            result = archive_chat(
                client=client,
                chat_id=chat_id,
                output_dir=args.output.resolve(),
                start_time=start_time,
                end_time=end_time,
                max_messages=args.max_messages,
                download_media=not args.no_download,
                database=database,
            )
            print(
                "[完成] "
                f"{result['name'] or chat_id} | external={result['external']} | "
                f"成员={result['members']} | 本次消息={result['fetched_messages']} | "
                f"归档总数={result['total_archived_messages']} | "
                f"下载={result['downloaded']} | 下载失败={result['download_failed']}"
            )
        except FeishuApiError as error:
            failures += 1
            print(f"[失败] {error}", file=sys.stderr)
        except Exception as error:
            failures += 1
            print(f"[失败] 群 {chat_id}：{error}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        raise SystemExit(130)
    except Exception as error:
        print(f"错误：{error}", file=sys.stderr)
        raise SystemExit(1)
