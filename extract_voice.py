"""从 media_0.db 提取语音 SILK 数据 -> 调用 silk_v3_decoder -> pcm -> wav。"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vendor_db import reader  # noqa: E402

ACC = Path(os.environ.get("WECHAT_ACCOUNT_DIR", r"C:\path\to\xwechat_files\your_wxid_account"))
SILK = Path(os.environ["TEMP"]) / "silk" / "silk_v3_decoder.exe"
cache = os.path.join(tempfile.gettempdir(), "wechatauto_db", ACC.name)

SILK_HDR = b"\x02#!SILK_V3"


def norm(data: bytes) -> bytes:
    """voice_data 前面是 1 字节长度(0x02) + '#!SILK_V3'，直接就是标准 silk 文件。"""
    if data[:len(SILK_HDR)] == SILK_HDR:
        return data
    i = data.find(b"#!SILK_V3")
    if i < 0:
        raise ValueError("找不到 SILK_V3 头")
    return b"\x02" + data[i:]


def main() -> int:
    db = reader.WeChatDB(db_dir=str(ACC.parent), account=ACC.name, workdir=cache)
    conn = db._open("message\\media_0.db")
    cur = conn.execute(
        "SELECT chat_name_id, local_id, create_time, svr_id, voice_data "
        "FROM VoiceInfo ORDER BY chat_name_id, local_id")
    rows = cur.fetchall()
    conn.close()
    print("语音总条数:", len(rows))

    outdir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("voice_out")
    outdir.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="silk-", dir=os.environ["TEMP"]))  # 纯 ASCII 工作目录

    ok = fail = 0
    for chat, local_id, ctime, svr, blob in rows:
        tag = f"c{chat}_l{local_id}"
        silk_path = work / f"{tag}.silk"
        pcm_path = work / f"{tag}.pcm"
        wav_path = outdir / f"{tag}.wav"
        try:
            silk_path.write_bytes(norm(bytes(blob)))
        except Exception as exc:  # noqa: BLE001
            print(f"  {tag} 头解析失败: {exc}")
            fail += 1
            continue
        subprocess.run([str(SILK), str(silk_path), str(pcm_path)],
                       capture_output=True, timeout=60)
        if not pcm_path.exists() or pcm_path.stat().st_size == 0:
            fail += 1
            continue
        pcm = pcm_path.read_bytes()
        with wave.open(str(wav_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm)
        ok += 1
        print(f"  {tag} ok {len(pcm)/48000:.2f}s")
        silk_path.unlink(missing_ok=True)
        pcm_path.unlink(missing_ok=True)
    shutil.rmtree(work, ignore_errors=True)
    print(f"成功 {ok} 条，失败 {fail} 条 -> {outdir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
