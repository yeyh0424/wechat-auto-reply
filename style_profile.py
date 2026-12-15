"""Learn the user's own writing voice from an exported WeChat chat log.

The folder ``chat_export`` holds plain-text transcripts produced by
``export_chats.py``. Every message starts with a line like::

    2026-11-15 00:37:37  我: 那特么是睡着了

Only the user's own lines are mined. Media placeholders (``[图片]``,
``[动画表情]`` …) are counted but never used as text samples: the program
cannot send stickers, so imitating them would teach nothing useful.

Everything stays on this machine. The output is a short style guide plus a
handful of real sentences, both fed to the local model as context.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# "2026-11-15 00:37:37  我: 那特么是睡着了" — two spaces before the name.
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\s{2}(.+?): ?(.*)$")
_MEDIA = re.compile(r"^\[[^\]]*\]")
_URL = re.compile(r"https?://", re.I)
# Covers the usual pictographic ranges, not every possible emoji block.
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⬀-⯿]")
_ENDS_PUNCT = "。！？!?.，,～~…"

SELF = "我"
MAX_SAMPLES = 14
MAX_SAMPLE_CHARS = 60


@dataclass
class Style:
    """What the model is told about the user's voice."""
    guide: str = ""
    samples: list[str] = field(default_factory=list)
    count: int = 0          # text messages of the user that were mined
    media_count: int = 0    # stickers/images the user sent instead of words

    def __bool__(self) -> bool:
        return bool(self.guide)


def _read_messages(path: Path) -> list[tuple[str, str]]:
    """Return ``(speaker, text)`` pairs, joining continuation lines."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    messages: list[tuple[str, str]] = []
    current = None
    for line in text.splitlines():
        stamp = _STAMP.match(line)
        if stamp:
            if current is not None:
                messages.append(current)
            current = [stamp.group(1).strip(), stamp.group(2)]
        elif current is not None and line.strip():
            # A message body that wrapped across several lines.
            current[1] += "\n" + line
    if current is not None:
        messages.append(current)
    return [(speaker, body) for speaker, body in messages]


def _is_media(text: str) -> bool:
    return bool(_MEDIA.match(text.strip()))


_MENTION = re.compile(r"^@\S+\s*")
# Pasted code and long links are not speech; file-transfer-helper leaks these.
_CODE = re.compile(r"\b(?:import|def|return|print)\b|[{};]| = |==|\(\)")


def _clean(text: str) -> str:
    return " ".join(text.split())


def _strip_mention(text: str) -> str:
    """Drop a leading "@某人" — it addresses someone, it is not speech."""
    return _MENTION.sub("", text).strip()


def _is_sample_worthy(text: str) -> bool:
    """Drop fragments that carry no voice: bare words, links, pasted code."""
    if len(text) < 3 or _URL.search(text) or _CODE.search(text):
        return False
    return any(ch.isalnum() for ch in text)


def _median(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) // 2


def _percentile(values: list[int], ratio: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * ratio))]


def _pick_samples(texts: list[str], limit: int = MAX_SAMPLES) -> list[str]:
    """Evenly spread short, distinct lines across the whole history."""
    seen = set()
    candidates = []
    for text in texts:
        if not _is_sample_worthy(text) or text in seen:
            continue
        seen.add(text)
        candidates.append(text)
    if len(candidates) <= limit:
        return candidates
    step = len(candidates) / limit
    return [candidates[int(index * step)] for index in range(limit)]


def _build_guide(texts: list[str], media_count: int) -> str:
    """Describe the voice statistically.

    Deliberately avoids listing whole example sentences. An 8B model copies
    any sentence it is shown as a template: with lines like 「在不？」 in the
    prompt, every reply came back 「在不？」. Statistics survive, catchphrases
    do not, so the guide only teaches shape, not content.
    """
    lengths = [len(text) for text in texts]
    median = _median(lengths)
    typical_high = _percentile(lengths, 0.75)
    emoji_hits = sum(len(_EMOJI.findall(text)) for text in texts)
    bare = sum(1 for text in texts if not text.endswith(tuple(_ENDS_PUNCT)))
    bare_ratio = round(100 * bare / len(texts)) if texts else 0
    asks = sum(1 for text in texts if text.endswith("？") or text.endswith("?"))

    lines = ["以下是他本人真實的說話習慣，回覆要像他，不能像客服或助理："]
    lines.append(
        f"- 極短。中位數 {median} 字，四分之三的訊息不超過 {typical_high} 字；"
        "能不說就不說，不要補充說明、不要反問、不要提供選項。")
    if emoji_hits == 0 or media_count > len(texts) / 3:
        lines.append(
            f"- 幾乎不用表情符號：{len(texts)} 則裡只出現 {emoji_hits} 個，"
            "而是直接丟表情貼圖。回覆一律不要加 emoji、顏文字或波浪號收尾。")
    else:
        lines.append(f"- 很少用表情符號（{len(texts)} 則裡 {emoji_hits} 個），別刻意加。")
    lines.append(
        f"- 標點隨性：{bare_ratio}% 的訊息結尾不加句號，講完就停；"
        f"但問句會用「？」，{asks} 則都是這樣。")
    lines.append(
        "- 語氣務實，直接下判斷或給指令；不安慰、不誇張、不說「哈哈」，"
        "也不用「親」「呢」「哦」這類軟化詞，不要用波浪號收尾。")
    lines.append("- 需要轉折時才用「那」字開頭，不要每句都加。")
    lines.append(
        "- 用字跟對方一致：對方簡體就簡體，繁體就繁體；不要突然變成書面語。")
    lines.append(
        "- 直接針對對方這次說的內容回一句，不要套用固定開場白或口頭禪。")
    lines.append(
        "- 不知道的事不要編。可以含糊帶過或反問一句，但不要憑空生出事實、"
        "數字或承諾。")
    lines.append(
        "- 不要把對方的話重述一遍當成回覆，那等於沒回答。")
    return "\n".join(lines)


def mine(directory: Path | None) -> Style:
    """Scan every transcript in ``directory`` for the user's own lines."""
    if directory is None or not Path(directory).is_dir():
        return Style()
    texts: list[str] = []
    media_count = 0
    for path in sorted(Path(directory).glob("*.txt")):
        for speaker, body in _read_messages(path):
            if speaker != SELF:
                continue
            body = _strip_mention(_clean(body))
            if not body:
                continue
            if _is_media(body):
                media_count += 1
            elif not _URL.search(body):
                texts.append(body)
    if len(texts) < 5:
        # Too little to describe a voice without making things up.
        return Style(media_count=media_count)
    return Style(
        guide=_build_guide(texts, media_count),
        samples=_pick_samples(texts),
        count=len(texts),
        media_count=media_count,
    )


def default_directory() -> Path:
    return Path(__file__).resolve().parent / "chat_export"


def load_or_mine(directory=None) -> Style:
    return mine(Path(directory) if directory else default_directory())


def main(argv=None) -> int:
    """Print (or write) what the program learned, for eyeballing."""
    import argparse
    import json
    parser = argparse.ArgumentParser(description="從聊天記錄學習語氣")
    parser.add_argument("--dir", default="", help="聊天記錄資料夾，預設為程式旁的 chat_export")
    parser.add_argument("--write", action="store_true", help="另存為 style_profile.json")
    args = parser.parse_args(argv)
    style = load_or_mine(args.dir or None)
    if not style:
        print("沒有可用的聊天記錄（找不到檔案，或本人訊息少於 5 則）。")
        return 1
    print(f"已學習 {style.count} 則本人文字訊息（另有 {style.media_count} 則為圖片／貼圖）。\n")
    print(style.guide)
    print("\n說話樣本：")
    for sample in style.samples:
        print("  ・" + sample)
    if args.write:
        target = default_directory().parent / "style_profile.json"
        target.write_text(json.dumps(
            {"count": style.count, "media_count": style.media_count,
             "guide": style.guide, "samples": style.samples},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n已寫入 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
