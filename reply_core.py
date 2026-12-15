"""Reply rules and message tracking, independent of Windows/WeChat."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Callable
from urllib.parse import urlparse


PREFIX = "[自動回覆] "

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def is_local_service(url: str) -> bool:
    """True when the endpoint runs on this machine, so no API Key is needed."""
    try:
        host = urlparse(url.strip()).hostname or ""
    except ValueError:
        return False
    return host.casefold() in _LOCAL_HOSTS


@dataclass
class Rule:
    keywords: list[str]
    reply: str


@dataclass
class Settings:
    contact: str = ""
    default_reply: str = "我現在不方便回覆，已收到你的訊息，稍後會聯絡你。"
    cooldown_seconds: float = 30
    poll_seconds: float = 1
    preview_only: bool = True
    background_mode: bool = True
    account_directory: str = ""
    detect_voice: bool = True
    ai_enabled: bool = False
    ai_base_url: str = "http://127.0.0.1:11434/v1"
    ai_model: str = "qwen3:8b"
    ai_api_key: str = ""
    ai_persona: str = ""
    ai_max_chars: int = 40
    ai_timeout: float = 20
    ai_use_style: bool = True
    ai_style_dir: str = ""
    rules: list[Rule] = field(default_factory=lambda: [
        Rule(["急事", "緊急", "紧急"], "如果有急事，請直接打電話給我，謝謝。"),
        Rule(["你好", "您好", "hello"], "你好！我目前不方便使用微信，稍後回覆你。"),
    ])

    def validate(self, require_contact: bool = True) -> None:
        if not isinstance(self.contact, str) or (require_contact and not self.contact.strip()):
            raise ValueError("請填寫好友的完整備註名稱。")
        if not isinstance(self.default_reply, str) or len(self.default_reply) > 1000:
            raise ValueError("預設回覆需為文字，且最多 1000 字。")
        if not isinstance(self.preview_only, bool):
            raise ValueError("preview_only 必須是 true 或 false。")
        if not isinstance(self.background_mode, bool):
            raise ValueError("background_mode 必須是 true 或 false。")
        if not isinstance(self.account_directory, str):
            raise ValueError("微信帳號資料夾必須是文字路徑。")
        if not isinstance(self.detect_voice, bool):
            raise ValueError("detect_voice 必須是 true 或 false。")
        if not isinstance(self.ai_enabled, bool):
            raise ValueError("ai_enabled 必須是 true 或 false。")
        if not isinstance(self.ai_base_url, str):
            raise ValueError("AI 服務位址必須是文字。")
        if not isinstance(self.ai_model, str):
            raise ValueError("AI 模型名稱必須是文字。")
        if not isinstance(self.ai_api_key, str):
            raise ValueError("AI API Key 必須是文字。")
        if not isinstance(self.ai_persona, str) or len(self.ai_persona) > 2000:
            raise ValueError("AI 人設需為文字，且最多 2000 字。")
        if not isinstance(self.ai_use_style, bool):
            raise ValueError("ai_use_style 必須是 true 或 false。")
        if not isinstance(self.ai_style_dir, str):
            raise ValueError("ai_style_dir 必須是文字路徑。")
        if (isinstance(self.ai_max_chars, bool) or not isinstance(self.ai_max_chars, int)
                or not 1 <= self.ai_max_chars <= 500):
            raise ValueError("AI 回覆長度需為 1～500 之間的整數。")
        if isinstance(self.ai_timeout, bool) or not isinstance(self.ai_timeout, (int, float)):
            raise ValueError("AI 逾時需為數字。")
        if not math.isfinite(self.ai_timeout) or not 3 <= self.ai_timeout <= 120:
            raise ValueError("AI 逾時需介於 3～120 秒。")
        if self.ai_enabled:
            url = self.ai_base_url.strip()
            if not url.startswith(("http://", "https://")):
                raise ValueError("已開啟 AI 回覆，服務位址需以 http:// 或 https:// 開頭。")
            # 本機服務（Ollama 等）不需要 API Key；只有遠端服務才要求。
            if not is_local_service(url) and not self.ai_api_key.strip():
                raise ValueError("已開啟 AI 回覆，請填寫 API Key。")
            if not self.ai_model.strip():
                raise ValueError("已開啟 AI 回覆，請填寫模型名稱。")
        for name, value, lower, upper in [
            ("回覆間隔", self.cooldown_seconds, 1, 86400),
            ("檢查間隔", self.poll_seconds, 0.5, 60),
        ]:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name}必須是數字。")
            if not math.isfinite(value) or not lower <= value <= upper:
                raise ValueError(f"{name}需介於 {lower}～{upper} 秒。")
        if not isinstance(self.rules, list):
            raise ValueError("rules 必須是規則列表。")
        for rule in self.rules:
            if not isinstance(rule, Rule) or not isinstance(rule.keywords, list):
                raise ValueError("每條規則需包含 keywords 列表與 reply 文字。")
            if not rule.keywords or any(not isinstance(k, str) or not k.strip() for k in rule.keywords):
                raise ValueError("關鍵字不能為空白。")
            if not isinstance(rule.reply, str) or not rule.reply.strip() or len(rule.reply) > 1000:
                raise ValueError("規則回覆不能為空白，且最多 1000 字。")

    @classmethod
    def load(cls, filename: Path) -> Settings:
        if not filename.exists():
            return cls()
        try:
            data = json.loads(filename.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("設定檔最外層必須是 JSON 物件。")
            data["rules"] = [Rule(**rule) for rule in data.get("rules", [])]
            result = cls(**data)
            result.validate(require_contact=False)
            return result
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"設定檔格式錯誤：{exc}") from exc

    def save(self, filename: Path) -> None:
        self.validate(require_contact=False)
        temporary = filename.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(filename)

    def reply_for(self, message: str) -> str:
        folded = message.casefold()
        for rule in self.rules:
            if any(keyword.casefold() in folded for keyword in rule.keywords):
                return PREFIX + rule.reply
        return PREFIX + self.default_reply if self.default_reply.strip() else ""

    def reply_for_rule(self, message: str) -> str:
        """Only the keyword rules; empty means no rule matched."""
        folded = message.casefold()
        for rule in self.rules:
            if any(keyword.casefold() in folded for keyword in rule.keywords):
                return rule.reply
        return ""


@dataclass
class Message:
    key: tuple[int, ...]
    kind: str
    text: str
    native: object = None


class TailTracker:
    """Runtime IDs are valid only while the same UI is open.

    If that UI is rebuilt or the history is scrolled, establish a new baseline
    instead of treating the entire visible history as new messages.
    """
    def __init__(self) -> None:
        self.initialized = False
        self.previous: list[tuple[int, ...]] = []

    def update(self, messages: list[Message]) -> tuple[list[Message], str]:
        keys = [message.key for message in messages]
        if any(not key for key in keys) or len(set(keys)) != len(keys):
            raise RuntimeError("微信未提供可靠的訊息識別碼，已停止。")
        if not self.initialized:
            self.initialized = True
            self.previous = keys
            return [], "baseline"
        if not keys:
            # Keep the old anchor during a transient empty UI snapshot.
            return [], "empty"
        if not self.previous:
            self.previous = keys
            return messages, "new"
        old_tail = self.previous[-1]
        self.previous = keys
        if old_tail not in keys:
            return [], "reset"
        new = messages[keys.index(old_tail) + 1:]
        return new, "new" if new else "unchanged"


class ReplySession:
    def __init__(self, settings: Settings, log: Callable[[str], None], clock=monotonic,
                 ai=None, history=None):
        settings.validate()
        self.settings, self.log, self.clock = settings, log, clock
        self.tracker = TailTracker()
        self.last_reply: float | None = None
        self.ai = ai
        self.history = history
        self.last_incoming = ""

    def step(self, backend, stop: Event) -> None:
        if stop.is_set():
            return
        messages, state = self.tracker.update(backend.snapshot())
        if state == "baseline":
            self.log("已建立起點；現有聊天記錄已略過，開始等待新訊息。")
        elif state == "reset":
            self.log("聊天介面已更新，重新建立起點；本次畫面中的訊息已略過。")
        if not messages or stop.is_set():
            return
        # A burst is handled once, according to its final message. A manual
        # outgoing reply or non-text final message therefore suppresses replies.
        message = messages[-1]
        self.handle_message(backend, message, stop)

    def handle_message(self, backend, message: Message, stop: Event) -> None:
        if stop.is_set():
            return
        voice = message.kind == "voice" and self.settings.detect_voice
        if not voice and (message.kind != "text" or not message.text.strip()):
            return
        if not voice and message.text.startswith((PREFIX.strip(), "[自动回复]")):
            return
        if not backend.is_incoming(message):
            return
        if voice:
            self.log("偵測到好友的新語音訊息。")
        now = self.clock()
        if self.last_reply is not None and now - self.last_reply < self.settings.cooldown_seconds:
            self.log(f"收到新{'語音' if voice else '文字'}訊息；仍在回覆間隔內，本次略過。")
            return
        # Voice detection does not transcribe audio. Never match keywords
        # against a voice XML payload, filename, or a generic voice label.
        reply = self._compose(message, voice)
        if not reply or stop.is_set():
            return
        if self.settings.preview_only:
            self.log(f"預覽回覆（未傳送）：{reply}")
        else:
            if not backend.send(reply, stop):
                return
            self.log(f"已確認回覆出現在微信聊天記錄：{reply}")
            if self.history is not None:
                self.history.append((False, reply))
        self.last_reply = self.clock()

    def _compose(self, message: Message, voice: bool) -> str:
        """Pick the reply text: fix rules first, then AI, then the default."""
        rule = "" if voice else self.settings.reply_for_rule(message.text)
        if rule:
            return PREFIX + rule
        # Voice has no text to reason about, so it never goes to the AI.
        if not voice and self.settings.ai_enabled and self.ai is not None:
            # Snapshot the context first: the current line is passed separately
            # as `message`, so appending it beforehand would send it twice.
            context = list(self.history or ())
            if message.text != self.last_incoming:
                # Remember the incoming line once, so a failed send retry does
                # not append the same message to the context twice.
                self.last_incoming = message.text
                if self.history is not None:
                    self.history.append((True, message.text))
            try:
                generated = self.ai(self.settings, message.text, context)
            except Exception as exc:  # any failure falls back to the default
                self.log(f"AI 回覆失敗，改用預設回覆：{exc}")
            else:
                if generated:
                    return PREFIX + generated
        if not self.settings.default_reply.strip():
            return ""
        return PREFIX + self.settings.default_reply


_style_cache = None
_style_cache_key = None


def load_style(settings, refresh=False):
    """Mine the user's voice once per folder; chatting must not touch disk."""
    global _style_cache, _style_cache_key
    if not settings.ai_use_style:
        return None
    key = settings.ai_style_dir.strip()
    if refresh or _style_cache_key != key:
        import style_profile
        _style_cache = style_profile.load_or_mine(key or None) or None
        _style_cache_key = key
    return _style_cache


def default_ai_caller(settings, message, history):
    """Adapt the settings to ai_reply.generate_reply (imported lazily)."""
    from ai_reply import generate_reply
    return generate_reply(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key,
        model=settings.ai_model,
        message=message,
        persona=settings.ai_persona,
        history=history,
        max_chars=settings.ai_max_chars,
        timeout=settings.ai_timeout,
        style=load_style(settings),
    )


class AllFriendsSession:
    """Each conversation gets its own reply clock; polling stays serial."""
    def __init__(self, settings: Settings, log: Callable[[str], None], clock=monotonic,
                 ai=None):
        settings.validate(require_contact=False)
        self.settings, self.log, self.clock = settings, log, clock
        self.ai = ai or (default_ai_caller if settings.ai_enabled else None)
        self.friends: dict[str, ReplySession] = {}
        self.histories: dict[str, list] = {}
        self.pending = None
        self.event_stream = None

    def step(self, backend, stop: Event) -> None:
        while not stop.is_set():
            if self.pending is None:
                if self.event_stream is None:
                    self.event_stream = iter(backend.poll(stop))
                try:
                    self.pending = next(self.event_stream)
                except StopIteration:
                    self.event_stream = None
                    return
                except Exception:
                    # If polling itself paused before yielding an event, its
                    # generator is closed. The backend retains queued rows.
                    self.event_stream = None
                    raise
            name, chat, message = self.pending
            # The database supplies a stable account ID. Display-name changes
            # must not reset that friend's cooldown.
            identity = getattr(chat, "conversation_id", None)
            identity = identity if isinstance(identity, str) and identity else name
            if identity not in self.friends:
                history = self.histories.setdefault(identity, [])
                self.friends[identity] = ReplySession(
                    replace(self.settings, contact=name),
                    lambda text, friend=name: self.log(f"【{friend}】{text}"),
                    self.clock,
                    ai=self.ai if self.settings.ai_enabled else None,
                    history=history if self.settings.ai_enabled else None,
                )
            self.friends[identity].handle_message(chat, message, stop)
            # A focus pause before input leaves this event and the remainder
            # of the generator pending. Only acknowledge completed handling.
            self.pending = None


def parse_rule_lines(text: str) -> list[Rule]:
    rules = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if "=>" not in line:
            raise ValueError(f"第 {number} 行規則缺少 =>。範例：你好|hello => 你好！")
        words, reply = line.split("=>", 1)
        rules.append(Rule([word.strip() for word in words.split("|")], reply.strip()))
    return rules
