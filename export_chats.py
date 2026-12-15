"""导出全部会话聊天记录为 txt（每会话一个文件 + 一份总览）。

语音消息会尽量带上转写文字（读取 voice_text.json，若存在）。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vendor_db import reader  # noqa: E402

ACC = Path(os.environ.get("WECHAT_ACCOUNT_DIR", r"C:\path\to\xwechat_files\your_wxid_account"))
cache = os.path.join(tempfile.gettempdir(), "wechatauto_db", ACC.name)

# 需要剔除的原始 XML 体积，只保留可读摘要
NOISE_LIMIT = 120


def fmt(ts) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def safe(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|]', "_", s or "")
    return s.strip() or "未命名"


def clean_content(mtype: str, content: str) -> str:
    """把图片/语音/表情等 XML 原始内容变成可读占位说明。"""
    if not isinstance(content, str):
        content = ""
    c = content.strip()
    if mtype == "图片":
        m = re.search(r'md5="([0-9a-fA-F]{32})"', c)
        return f"[图片{(' md5=' + m.group(1)) if m else ''}]"
    if mtype == "语音":
        m = re.search(r'voicelength="(\d+)"', c)
        secs = f"{int(m.group(1)) / 1000:.1f}s" if m else ""
        return f"[语音 {secs}]".strip()
    if mtype == "视频":
        return "[视频]"
    if mtype == "动画表情":
        return "[动画表情]"
    if mtype in ("链接", "分享链接"):
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", c, re.S)
        u = re.search(r"<url>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</url>", c, re.S)
        if t or u:
            return "[链接] %s %s" % ((t.group(1).strip() if t else ""),
                                    (u.group(1).strip() if u else ""))
        return "[链接]"
    if mtype == "文件":
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", c, re.S)
        return "[文件] " + (t.group(1).strip() if t else "")
    if mtype in ("系统消息", "音视频通话", "红包", "转账"):
        m = re.search(r"<!\[CDATA\[(.*?)\]\]>", c, re.S) or re.search(r"<des>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</des>", c, re.S)
        return f"[{mtype}] " + (m.group(1).strip() if m else "")
    # 纯文本但意外带 XML 时，避免刷屏
    if c.startswith("<?xml") or c.startswith("<msg"):
        m = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", c, re.S)
        return "[%s] %s" % (mtype, m.group(1).strip() if m else "")
    return c


def load_voice_text() -> dict:
    p = Path(__file__).with_name("voice_text.json")
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return {d["file"].removesuffix(".wav"): d.get("text", "") for d in data}


def main() -> int:
    outdir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("chat_export")
    outdir.mkdir(parents=True, exist_ok=True)
    vtext = load_voice_text()
    if vtext:
        print(f"已载入 {len(vtext)} 条语音转写")

    db = reader.WeChatDB(db_dir=str(ACC.parent), account=ACC.name, workdir=cache)
    conn = db._contact_conn()
    contacts = conn.execute(
        "SELECT username, nick_name, remark FROM contact WHERE delete_flag=0").fetchall()
    conn.close()
    names = {r["username"]: (r["remark"] or r["nick_name"] or "") for r in contacts}

    # media_0.db 的 Name2Id 按自增 id 排列，chat_name_id 就是它的行序号
    id_to_chat = {}
    try:
        conn = db._open("message\\media_0.db")
        for i, r in enumerate(conn.execute("SELECT user_name FROM Name2Id"), start=1):
            id_to_chat[i] = r["user_name"]
        conn.close()
    except Exception:  # noqa: BLE001
        pass

    sessions = [s for s in db.get_sessions(limit=5000)
                if s["username"].startswith("wxid_") or "@chatroom" in s["username"]
                or s["username"] == "filehelper"]

    index_lines = [f"微信聊天记录导出  wxid={db.wxid}", f"导出时间 {fmt(datetime.now().timestamp())}", ""]
    total = 0
    for s in sessions:
        u = s["username"]
        name = names.get(u) or ("文件传输助手" if u == "filehelper" else u)
        rows = []
        n = 0
        while True:
            got = db.get_messages(u, limit=500, offset=n)
            if not got:
                break
            rows += got
            n += len(got)
            if len(got) < 500:
                break
        if not rows:
            continue
        rows.sort(key=lambda r: (r.get("sort_seq") or 0, r.get("local_id") or 0))
        total += len(rows)
        lines = [f"会话：{name}", f"微信号：{u}", f"消息数：{len(rows)}", "=" * 56, ""]
        for r in rows:
            sender = r.get("sender_username") or ""
            who = "我" if sender == db.wxid else (names.get(sender) or sender or "?")
            mtype = r.get("type") or ""
            body = clean_content(mtype, r.get("content") or "")
            # 语音：尝试用 media_0 中同 local_id 的转写
            if mtype == "语音":
                key = None
                for cid, cu in id_to_chat.items():
                    if cu == u:
                        key = f"c{cid}_l{r.get('local_id')}"
                        break
                if key and vtext.get(key):
                    body = f"[语音] {vtext[key]}"
            lines.append(f"{fmt(r.get('create_time'))}  {who}: {body}")
        fname = safe(name) + ".txt"
        (outdir / fname).write_text("\n".join(lines) + "\n", encoding="utf-8")
        index_lines.append(f"{name}\t{u}\t{len(rows)} 条\t{fname}")
        print(f"写出 {fname}  ({len(rows)} 条)")

    (outdir / "00_总览.txt").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    print(f"\n共 {len(sessions)} 个会话，{total} 条消息 -> {outdir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
