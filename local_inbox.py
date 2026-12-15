"""Read only the selected account's local inbox; never activate a window."""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import os
import re
import struct
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from reply_core import Message
from ui_recovery import ReadCancelled


EXCLUDED = {"filehelper", "fmessage", "weixin", "newsapp", "notification_messages",
            "brandsessionholder", "opencustomerservicemsg", "notifymessage", "qqmail",
            "tmessage", "qmessage", "floatbottle", "medianote", "readerapp", "blogapp",
            "shakeapp", "lbsapp", "masssendapp", "voip", "voipapp", "voipnotify",
            "exmail_tool", "weixinreminder"}


@dataclass(frozen=True)
class InboxEvent:
    username: str
    name: str
    row: dict

    @property
    def identity(self):
        return (self.row.get("shard"), self.row.get("local_id"), self.row.get("sort_seq"))

    def message(self):
        kind = {"文本": "text", "语音": "voice"}.get(self.row.get("type"), "other")
        content = "[語音訊息]" if kind == "voice" else self.row.get("content") or ""
        return Message(self.identity, kind, content, self)


def wechat_processes():
    """Never inspect another Windows user's WeChat process."""
    import psutil
    owner = psutil.Process().username().casefold()
    result = []
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").casefold() not in {"weixin.exe", "wechat.exe"}:
            continue
        try:
            if process.username().casefold() == owner:
                result.append(process)
        except (psutil.Error, OSError):
            continue
    return result


def active_account_directories():
    """Use open-file ownership, rather than guess from directory timestamps."""
    import psutil
    accounts = set()
    for process in wechat_processes():
        try:
            for entry in process.open_files():
                for ancestor in Path(entry.path).parents:
                    if ancestor.name == "db_storage":
                        accounts.add(ancestor.parent.resolve())
                        break
        except (psutil.Error, OSError):
            continue
    return sorted(accounts)


def select_account(reader, directory=""):
    if directory:
        account = Path(directory).expanduser().resolve()
        if account.name == "db_storage":
            account = account.parent
        if not (account / "db_storage").is_dir():
            raise RuntimeError("請選擇包含 db_storage 的微信帳號資料夾。")
        return str(account.parent), account.name
    active = active_account_directories()
    if len(active) == 1:
        return str(active[0].parent), active[0].name
    if len(active) > 1:
        raise RuntimeError("偵測到多個正在使用的微信帳號；請選擇要監聽的帳號資料夾。")
    root = reader.auto_detect_db_dir()
    accounts = reader._find_account_dirs(root) if root else []
    if len(accounts) != 1:
        if len(accounts) > 1:
            listed = "；".join(str(Path(a)) for a in accounts)
            raise RuntimeError(
                "偵測到多個微信帳號資料夾，請在設定選擇目前登入的帳號（內含 db_storage）："
                + listed)
        raise RuntimeError("無法唯一確認微信資料夾；請在設定選擇目前登入帳號的資料夾（內含 db_storage）。")
    account = Path(accounts[0])
    return str(account.parent), account.name


def memory_only_reader(reader, stop):
    """No key cache, account switching, media reads, or process-memory writes."""
    class MemoryOnlyDB(reader.WeChatDB):
        def _collect_db_files(self):
            return [(rel, path, size) for rel, path, size in super()._collect_db_files()
                    if Path(path).name in {"contact.db", "session.db"}
                    or re.fullmatch(r"message_\d+\.db", Path(path).name)]

        def _load_or_extract_keys(self, master_key=None):
            self.deadline = time.monotonic() + 180
            self._keys = self.extract_keys()
            self.unkeyed = [rel for rel, _, _ in self._db_files if not self._key_works(rel)]
            if self.unkeyed:
                raise RuntimeError("無法讀取目前帳號的全部訊息資料庫；請確認微信已登入、帳號資料夾正確，並以系統管理員啟動。")

        def _save_keys(self):
            pass  # Raw keys remain in memory only.

        def _stable_key_dirs(self):
            return []

        def _find_weixin_pids(self):
            return [p.pid for p in wechat_processes()]

        def _find_bytes(self, handle, read, needle):
            hits, address = [], 0
            while True:
                if stop.is_set():
                    raise ReadCancelled()
                if time.monotonic() > self.deadline:
                    raise RuntimeError("背景讀取初始化逾時，尚未開始監聽；請確認微信登入及資料夾設定後重試。")
                info = reader._MBI()
                if not reader._k32.VirtualQueryEx(handle, ctypes.c_void_p(address),
                                                ctypes.byref(info), ctypes.sizeof(info)):
                    break
                if (info.State == 0x1000 and (info.Protect & 0xFF) & 0xE6
                        and not (info.Protect & 0x100) and 0 < info.RegionSize < 0x10000000):
                    base = info.BaseAddress or 0
                    for offset in range(0, info.RegionSize, 8 * 1024 * 1024):
                        if stop.is_set():
                            raise ReadCancelled()
                        data = read(base + offset, min(8 * 1024 * 1024 + len(needle), info.RegionSize - offset))
                        if data:
                            pos = data.find(needle)
                            while pos >= 0:
                                hits.append(base + offset + pos)
                                pos = data.find(needle, pos + 1)
                new_address = (info.BaseAddress or 0) + info.RegionSize
                if new_address <= address:
                    break
                address = new_address
            return sorted(set(hits))

        def _open(self, rel):
            if stop.is_set():
                raise ReadCancelled()
            conn = super()._open(rel)
            if stop.is_set():
                conn.close()
                raise ReadCancelled()
            return conn

        def _refresh_db_files(self):
            # New shards require fresh, validated in-memory keys. Never fall
            # back silently to a partial set of message databases.
            current = self._collect_db_files()
            if {r for r, _, _ in current} != {r for r, _, _ in self._db_files}:
                self._db_files = current
                self._load_or_extract_keys()

        def _merge_wal(self, dst, wal_path, key, from_frame):
            # Only fully committed frames from this WAL generation may enter
            # the snapshot. Do not react to an uncommitted incoming row.
            enc_key, salt = reader._split_key(key)
            if salt is None:
                with open(wal_path[:-4], "rb") as main:
                    salt = main.read(16)
            mac_key = reader._pbkdf2(enc_key, bytes(b ^ 0x3A for b in salt), 2)
            with open(wal_path, "rb") as wal:
                header = wal.read(32)
                if len(header) != 32:
                    return 0
                count = max(0, (os.fstat(wal.fileno()).st_size - 32) // 4120)
                last, pages = 0, 0
                for index in range(count):
                    wal.seek(32 + index * 4120)
                    frame = wal.read(24)
                    if len(frame) != 24 or frame[8:16] != header[16:24]:
                        break
                    size = struct.unpack(">I", frame[4:8])[0]
                    if size:
                        last, pages = index + 1, size
                if not last:
                    return 0
                with open(dst, "r+b") as out:
                    for index in range(last):
                        if stop.is_set():
                            raise ReadCancelled()
                        wal.seek(32 + index * 4120)
                        frame, page = wal.read(24), wal.read(4096)
                        number = struct.unpack(">I", frame[:4])[0]
                        if not number or len(page) != 4096 or frame[8:16] != header[16:24]:
                            raise RuntimeError("微信訊息記錄正在更新，無法建立一致的讀取副本。")
                        data = page[16:4032] if number == 1 else page[:4032]
                        digest = hmac.new(mac_key, data + struct.pack("<I", number), hashlib.sha512).digest()
                        if not hmac.compare_digest(digest, page[4032:]):
                            raise RuntimeError("微信訊息記錄校驗失敗，尚未取得可用的新訊息。")
                        out.seek((number - 1) * 4096)
                        out.write(reader._decrypt_page(key, page, number))
                    out.truncate(pages * 4096)
                wal.seek(0)
                if wal.read(32) != header:
                    raise RuntimeError("微信訊息記錄已重建，本輪讀取略過。")
                return last

    return MemoryOnlyDB


class LocalInbox:
    def __init__(self, stop, account_directory="", report=None, cache_parent=None):
        from vendor_db import reader
        self.stop, self.report = stop, report or (lambda _: None)
        self.started_at = int(time.time())
        self.previous = {}
        self.names = {}
        self.report("背景讀取初始化：確認微信帳號資料夾")
        root, account = select_account(reader, account_directory)
        parent = Path(cache_parent or Path(__file__).resolve().parent / ".runtime")
        parent.mkdir(parents=True, exist_ok=True)
        self.cache = tempfile.TemporaryDirectory(prefix="inbox-", dir=parent)
        self.db = None
        try:
            self.report("背景讀取初始化：驗證本機訊息資料庫（首次可能需要一些時間）")
            self.db = memory_only_reader(reader, stop)(db_dir=root, account=account, workdir=self.cache.name)
            self.report("背景讀取初始化：建立新訊息起點，略過現有記錄")
            for user in self._users():
                rows = self.db.get_messages(user, limit=1)
                if rows:
                    self.previous[user] = self._identity(rows[0])
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _identity(row):
        return (row.get("shard"), row.get("local_id"), row.get("sort_seq"))

    def _users(self):
        conn = self.db._contact_conn()
        if conn is None:
            raise RuntimeError("無法讀取好友資料庫，尚未取得可用的背景監聽資料。")
        try:
            contacts = conn.execute(
                "SELECT username, nick_name, remark, flag, verify_flag, "
                "username IN (SELECT username FROM biz_info) AS business "
                "FROM contact WHERE delete_flag=0").fetchall()
        finally:
            conn.close()
        names = {}
        counts = {}
        for row in contacts:
            name = row["remark"] or row["nick_name"] or ""
            if name:
                counts[name] = counts.get(name, 0) + 1
        for row in contacts:
            user = row["username"] or ""
            if user == self.db.wxid or user in EXCLUDED or "@" in user or user.startswith("gh_"):
                continue
            if row["verify_flag"] or row["business"] or not (row["flag"] or 0) & 1:
                continue
            name = row["remark"] or row["nick_name"] or ""
            if name:
                names[user] = name
        ambiguous = {name for name in names.values() if counts[name] > 1}
        if ambiguous and not getattr(self, "warned_duplicate_names", False):
            self.report("提示：有好友的顯示名稱與其他會話重複，這些好友暫不回覆；請在微信設定不同備註後重新開始。")
            self.warned_duplicate_names = True
        self.names = {user: name for user, name in names.items() if counts[name] == 1}
        return [s["username"] for s in self.db.get_sessions(limit=2147483647)
                if s["username"] in self.names]

    def poll(self):
        events = []
        for user in self._users():
            if self.stop.is_set():
                raise ReadCancelled()
            rows = self.db.get_messages(user, limit=1)
            if not rows:
                continue
            row = rows[0]
            identity = self._identity(row)
            previous = self.previous.get(user)
            if identity == previous or not row.get("sort_seq") or not row.get("local_id"):
                continue
            if previous and (row["sort_seq"] or 0) < (previous[2] or 0):
                continue  # A temporarily older snapshot is never a new message.
            self.previous[user] = identity
            if previous is None and (row.get("create_time") or 0) <= self.started_at:
                continue
            if row.get("sender_username") == user:
                events.append(InboxEvent(user, self.names[user], row))
        return events

    def still_current(self, event):
        self._users()
        if self.names.get(event.username) != event.name:
            return False
        rows = self.db.get_messages(event.username, limit=1)
        return bool(rows and self._identity(rows[0]) == event.identity
                    and rows[0].get("sender_username") == event.username
                    and rows[0].get("type") == event.row.get("type")
                    and (event.row.get("type") == "语音"
                         or rows[0].get("content") == event.row.get("content")))

    def close(self):
        if self.db is not None:
            self.db._keys.clear()
            self.db.master_key = None
            self.db = None
        if getattr(self, "cache", None) is not None:
            self.cache.cleanup()
            self.cache = None
