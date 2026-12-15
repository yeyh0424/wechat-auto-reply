"""只读命令行：列出会话 / 读取指定会话的聊天记录。不改动微信，不发送任何消息。"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vendor_db import reader  # noqa: E402


def fmt(ts) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def build(account_dir: str | None, cache: str, keys_file: str | None = None):
    if account_dir:
        account = Path(account_dir).expanduser()
        if account.name == "db_storage":
            account = account.parent
        if not (account / "db_storage").is_dir():
            raise SystemExit(f"{account} 不是有效的账号目录（缺少 db_storage）")
    else:
        root = reader.auto_detect_db_dir()
        if not root:
            raise SystemExit("找不到微信数据目录")
        accounts = reader._find_account_dirs(root)
        if not accounts:
            raise SystemExit(f"在 {root} 下没有找到账号目录")
        if len(accounts) > 1:
            raise SystemExit("多个账号目录，请用 --account 指定：" + "；".join(accounts))
        account = Path(accounts[0])
    return reader.WeChatDB(db_dir=str(account.parent), account=account.name,
                           workdir=cache, keys_file=keys_file)


def names_map(db) -> dict:
    conn = db._contact_conn()
    if conn is None:
        return {}
    try:
        rows = conn.execute(
            "SELECT username, nick_name, remark FROM contact WHERE delete_flag=0").fetchall()
    finally:
        conn.close()
    return {r["username"]: (r["remark"] or r["nick_name"] or "") for r in rows}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--account", help="账号目录（含 db_storage 的父目录）")
    p.add_argument("--cache", default=None, help="解密临时目录")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_list = sub.add_parser("sessions", help="列出会话")
    s_list.add_argument("--limit", type=int, default=40)

    s_msg = sub.add_parser("messages", help="读取某会话消息")
    s_msg.add_argument("--user", required=True, help="会话 username 或昵称/备注")
    s_msg.add_argument("--limit", type=int, default=30)
    s_msg.add_argument("--offset", type=int, default=0)

    s_search = sub.add_parser("search", help="搜索联系人")
    s_search.add_argument("--keyword", required=True)

    sub.add_parser("stats", help="统计消息总量与分布")

    args = p.parse_args()
    cache = args.cache or tempfile.mkdtemp(prefix="wxread-")
    own = args.cache is None
    try:
        db = build(args.account, cache)
        names = names_map(db)
        if args.cmd == "sessions":
            for s in db.get_sessions(limit=args.limit):
                print(f"{fmt(s['last_time'])}\t{s['username']}\t{names.get(s['username']) or ''}"
                      f"\t{(s.get('summary') or '')[:60]}")
        elif args.cmd == "search":
            for c in db.search_contact(args.keyword):
                print(f"{c.get('username')}\t{c.get('remark') or ''}\t{c.get('nick_name') or ''}")
        elif args.cmd == "stats":
            out, total, oldest, newest = [], 0, None, None
            for s in db.get_sessions(limit=2000):
                u = s["username"]
                if not (u.startswith("wxid_") or "@chatroom" in u):
                    continue
                n, last = 0, None
                while True:
                    got = db.get_messages(u, limit=500, offset=n)
                    if not got:
                        break
                    last = last or got[0]
                    n += len(got)
                    if len(got) < 500:
                        break
                if not n:
                    continue
                total += n
                t = (last or {}).get("create_time")
                out.append((t or 0, names.get(u) or u, u, n))
                if t:
                    oldest = t if oldest is None or t < oldest else oldest
                    newest = t if newest is None or t > newest else newest
            print(f"有记录的会话 {len(out)} 个，消息总数 {total} 条")
            if oldest:
                print(f"最早 {fmt(oldest)}  最新 {fmt(newest)}")
            print("--- 消息数最多的前 20 ---")
            for t, name, u, n in sorted(out, key=lambda x: -x[3])[:20]:
                print(f"{n:>6} 条  {fmt(t) or '        '}  {name}  {u}")
        else:
            user = args.user
            if not (user.startswith("wxid_") or "@chatroom" in user or user.startswith("gh_")):
                hit = db.username_by_nickname(user)
                if hit:
                    user = hit
            rows = db.get_messages(user, limit=args.limit, offset=args.offset)
            for r in reversed(rows):
                sender = r.get("sender_username") or ""
                who = "我" if sender == db.wxid else (names.get(sender) or sender)
                if not who and "@chatroom" in user:
                    who = "群成员"
                print(f"{fmt(r.get('create_time'))}\t{who}\t{r.get('type')}\t{(r.get('content') or '')[:300]}")
    finally:
        if own:
            shutil.rmtree(cache, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
