import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, TextIO

import lark_oapi as lark

import archive as archive_tool
from business import BusinessService
from cards import dispatch_pending_cards, handle_card_action
from storage import DEFAULT_DB_PATH, Database

if os.name == "nt":
    import msvcrt
else:
    import fcntl


PROJECT_DIR = Path(__file__).resolve().parent
EVENTS_DIR = PROJECT_DIR / "events"
EVENTS_FILE = EVENTS_DIR / "events.jsonl"
DEFAULT_LOCK_FILE = PROJECT_DIR / "data" / "collector.lock"
WRITE_LOCK = threading.Lock()
SYNC_WAKE_EVENT = threading.Event()
DATABASE: Database | None = None
BUSINESS_SERVICE: BusinessService | None = None
INSTANCE_LOCK: "SingleInstanceLock | None" = None
LOG_STREAM: "TeeStream | None" = None


class TeeStream:
    def __init__(self, original: TextIO, log_file: TextIO) -> None:
        self.original = original
        self.log_file = log_file
        self.lock = threading.Lock()

    def write(self, value: str) -> int:
        with self.lock:
            try:
                self.original.write(value)
                self.original.flush()
            except Exception:
                pass
            self.log_file.write(value)
            self.log_file.flush()
        return len(value)

    def flush(self) -> None:
        with self.lock:
            try:
                self.original.flush()
            except Exception:
                pass
            self.log_file.flush()

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return "utf-8"


class SingleInstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.file: BinaryIO | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = self.path.open("a+b", buffering=0)
        try:
            os.lseek(file.fileno(), 0, os.SEEK_SET)
            if file.read(1) == b"":
                file.write(b"0")
                file.flush()
            os.lseek(file.fileno(), 0, os.SEEK_SET)
            if os.name == "nt":
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError) as error:
            file.close()
            raise RuntimeError(
                "采集器已经在运行。请先关闭现有 PowerShell/后台任务，"
                f"或检查锁文件 {self.path}"
            ) from error
        os.lseek(file.fileno(), 0, os.SEEK_SET)
        file.truncate()
        file.write(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": datetime.now().astimezone().isoformat(),
                },
                ensure_ascii=False,
            ).encode("utf-8")
        )
        file.flush()
        self.file = file

    def release(self) -> None:
        if self.file is None:
            return
        try:
            self.file.flush()
            os.lseek(self.file.fileno(), 0, os.SEEK_SET)
            if os.name == "nt":
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        finally:
            self.file.close()
            self.file = None


def setup_file_logging() -> None:
    global LOG_STREAM
    log_path_value = os.getenv("FEISHU_LOG_FILE", "").strip()
    if not log_path_value:
        return
    log_path = Path(log_path_value).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("a", encoding="utf-8", buffering=1)
    LOG_STREAM = TeeStream(sys.stdout, log_file)
    sys.stdout = LOG_STREAM
    sys.stderr = LOG_STREAM
    print(
        f"\n===== collector start {datetime.now().astimezone().isoformat()} "
        f"pid={os.getpid()} =====",
        flush=True,
    )


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量 {name}")
    return value


def env_int(name: str, default: int) -> int:
    value = os.getenv(name, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError as error:
        raise RuntimeError(f"环境变量 {name} 必须是整数") from error


def save_event(event_name: str, data: Any) -> None:
    """快速落盘后立即返回，避免超过飞书事件处理的 3 秒限制。"""
    raw = lark.JSON.marshal(data)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")

    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        payload = raw

    record = {
        "received_at": datetime.now().astimezone().isoformat(),
        "event_name": event_name,
        "payload": payload,
    }

    EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    with WRITE_LOCK:
        with EVENTS_FILE.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
        if DATABASE is not None:
            inserted = DATABASE.ingest_event(record)
        else:
            inserted = False

    database_status = "数据库新增" if inserted else "数据库已存在"
    print(
        f"[收到事件] {event_name} -> {EVENTS_FILE}（{database_status}）",
        flush=True,
    )
    if event_name in (
        "im.chat.member.bot.added_v1",
        "im.chat.member.user.added_v1",
        "im.chat.member.user.deleted_v1",
    ):
        SYNC_WAKE_EVENT.set()


def on_message_receive(data: lark.im.v1.P2ImMessageReceiveV1) -> None:
    save_event("im.message.receive_v1", data)


def on_message_recalled(data: lark.im.v1.P2ImMessageRecalledV1) -> None:
    save_event("im.message.recalled_v1", data)


def on_bot_added(data: lark.im.v1.P2ImChatMemberBotAddedV1) -> None:
    save_event("im.chat.member.bot.added_v1", data)


def on_bot_deleted(data: lark.im.v1.P2ImChatMemberBotDeletedV1) -> None:
    save_event("im.chat.member.bot.deleted_v1", data)


def on_user_added(data: lark.im.v1.P2ImChatMemberUserAddedV1) -> None:
    save_event("im.chat.member.user.added_v1", data)


def on_user_deleted(data: lark.im.v1.P2ImChatMemberUserDeletedV1) -> None:
    save_event("im.chat.member.user.deleted_v1", data)


def on_card_action(data: Any) -> Any:
    save_event("p2.card.action.trigger", data)
    if BUSINESS_SERVICE is None:
        raise RuntimeError("业务服务尚未初始化")
    return handle_card_action(BUSINESS_SERVICE, data)


def run_sync_cycle(
    rest_client: lark.Client,
    database: Database,
    lookback_hours: int,
    download_media: bool,
) -> None:
    chats = archive_tool.list_chats(rest_client)
    if not chats:
        print("[自动补采] 机器人当前没有可见群聊。", flush=True)
    end_time = int(datetime.now(timezone.utc).timestamp())
    start_time = int(
        (
            datetime.now(timezone.utc)
            - timedelta(hours=max(1, lookback_hours))
        ).timestamp()
    )
    print(
        f"[自动补采] 开始处理 {len(chats)} 个群，"
        f"回看最近 {lookback_hours} 小时。",
        flush=True,
    )
    for chat in chats:
        chat_id = chat.chat_id
        if not chat_id:
            continue
        try:
            result = archive_tool.archive_chat(
                client=rest_client,
                chat_id=chat_id,
                output_dir=archive_tool.DEFAULT_ARCHIVE_DIR,
                start_time=start_time,
                end_time=end_time,
                max_messages=5000,
                download_media=download_media,
                database=database,
            )
            print(
                f"[自动补采完成] {result['name'] or chat_id}："
                f"消息={result['fetched_messages']}，"
                f"下载={result['downloaded']}，失败={result['download_failed']}",
                flush=True,
            )
        except Exception as error:
            print(f"[自动补采失败] {chat_id}：{error}", flush=True)
    service = BusinessService(database)
    sent, failed = dispatch_pending_cards(service, rest_client)
    if sent or failed:
        print(
            f"[接入卡片] 发送成功={sent}，失败={failed}",
            flush=True,
        )


def start_periodic_sync(database: Database) -> None:
    interval_minutes = env_int("FEISHU_SYNC_INTERVAL_MINUTES", 30)
    if interval_minutes <= 0:
        print("[自动补采] 已禁用。", flush=True)
        return
    lookback_hours = env_int("FEISHU_SYNC_LOOKBACK_HOURS", 48)
    initial_delay = env_int("FEISHU_SYNC_INITIAL_DELAY_SECONDS", 10)
    download_media = os.getenv("FEISHU_AUTO_DOWNLOAD", "1").strip() != "0"

    def worker() -> None:
        if initial_delay > 0:
            time.sleep(initial_delay)
        rest_client = archive_tool.build_client()
        while True:
            SYNC_WAKE_EVENT.clear()
            try:
                run_sync_cycle(
                    rest_client,
                    database,
                    lookback_hours,
                    download_media,
                )
            except Exception as error:
                print(f"[自动补采失败] {error}", flush=True)
            with database.session() as connection:
                pending_sync = int(
                    connection.execute(
                        """
                        SELECT COUNT(*)
                        FROM chat_onboarding_cases
                        WHERE status = 'pending_sync'
                        """
                    ).fetchone()[0]
                )
            wait_seconds = 30 if pending_sync else interval_minutes * 60
            SYNC_WAKE_EVENT.wait(wait_seconds)

    thread = threading.Thread(
        target=worker,
        name="feishu-periodic-sync",
        daemon=True,
    )
    thread.start()
    print(
        f"[自动补采] 已启用：每 {interval_minutes} 分钟，"
        f"回看 {lookback_hours} 小时，"
        f"媒体下载={'开启' if download_media else '关闭'}。",
        flush=True,
    )


def main() -> None:
    global DATABASE, BUSINESS_SERVICE, INSTANCE_LOCK
    setup_file_logging()
    lock_path = Path(
        os.getenv("FEISHU_LOCK_FILE", str(DEFAULT_LOCK_FILE))
    ).resolve()
    INSTANCE_LOCK = SingleInstanceLock(lock_path)
    INSTANCE_LOCK.acquire()
    app_id = require_env("FEISHU_APP_ID")
    app_secret = require_env("FEISHU_APP_SECRET")
    database_path = Path(
        os.getenv("FEISHU_DB_PATH", str(DEFAULT_DB_PATH))
    ).resolve()
    DATABASE = Database(database_path)
    BUSINESS_SERVICE = BusinessService(DATABASE, app_id=app_id)
    inserted, duplicate = DATABASE.import_events_file(EVENTS_FILE)
    archive_counts = DATABASE.import_archive(archive_tool.DEFAULT_ARCHIVE_DIR)
    print(
        f"SQLite 已就绪：{database_path}；"
        f"历史事件新增={inserted}、已存在={duplicate}；"
        f"归档导入={archive_counts}",
        flush=True,
    )

    event_handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message_receive)
        .register_p2_im_message_recalled_v1(on_message_recalled)
        .register_p2_im_chat_member_bot_added_v1(on_bot_added)
        .register_p2_im_chat_member_bot_deleted_v1(on_bot_deleted)
        .register_p2_im_chat_member_user_added_v1(on_user_added)
        .register_p2_im_chat_member_user_deleted_v1(on_user_deleted)
        .register_p2_card_action_trigger(on_card_action)
        .build()
    )

    print("正在连接飞书开放平台……", flush=True)
    print("看到 connected to wss://... 后，请保持本窗口运行。", flush=True)
    start_periodic_sync(DATABASE)

    client = lark.ws.Client(
        app_id,
        app_secret,
        event_handler=event_handler,
        log_level=lark.LogLevel.INFO,
    )
    client.start()


if __name__ == "__main__":
    try:
        main()
    finally:
        if INSTANCE_LOCK is not None:
            INSTANCE_LOCK.release()
