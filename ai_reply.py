"""Optional AI reply generation through an OpenAI-compatible chat API.

Nothing here runs unless the user explicitly switches on AI 回覆. When it is
on, the incoming message (plus a little recent context) is sent to the
configured third-party service, so the reply is no longer purely local.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse


DEFAULT_PERSONA = (
    "你在替使用者回覆微信好友的訊息。語氣要像真人朋友聊天：口語、簡短、自然，"
    "不要書面語、不要客套的開場白、不要條列、不要說自己是 AI。"
)

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _is_local(base_url: str) -> bool:
    try:
        return (urlparse(base_url or "").hostname or "").casefold() in _LOCAL_HOSTS
    except ValueError:
        return False

# 截斷時優先停在句讀，避免把一句話切一半。
_BREAKS = "。！？!?，,～~ "


class AIError(RuntimeError):
    """Raised when the AI service cannot produce a usable reply."""


class AIConnectionError(AIError):
    """Raised when the AI service cannot be reached at all."""


# 本機服務（目前是 Ollama）可能在開機後沒被啟動，或中途被關掉。
# 連線被拒絕時嘗試拉起一次，避免整段對話都掉到預設回覆。
_DEFAULT_OLLAMA_PORT = 11434
_START_COOLDOWN = 60.0
_start_lock = threading.Lock()
_last_start_attempt = 0.0


def _service_address(base_url):
    """Return (host, port) when the URL points at a local service."""
    try:
        parsed = urlparse(base_url or "")
        host = (parsed.hostname or "").casefold()
        if host not in _LOCAL_HOSTS:
            return None
        return host, parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None


def _find_ollama_exe():
    override = (os.environ.get("OLLAMA_EXE") or "").strip()
    if override and os.path.isfile(override):
        return override
    return shutil.which("ollama")


def _spawn(exe):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    subprocess.Popen(
        [exe, "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


def _port_open(host, port):
    probe = "127.0.0.1" if host in {"localhost", "0.0.0.0", "::1"} else host
    try:
        with socket.create_connection((probe, port), timeout=0.5):
            return True
    except OSError:
        return False


def start_local_service(base_url, wait=10.0):
    """Start a stopped local Ollama server once; True when it answers.

    Only acts on the default Ollama port: if the user pointed the program at
    some other local service, launching Ollama would not help.
    """
    global _last_start_attempt
    address = _service_address(base_url)
    if not address or address[1] != _DEFAULT_OLLAMA_PORT:
        return False
    with _start_lock:
        now = time.monotonic()
        # 剛試過就別再開一次行程，免得每則訊息都重複拉起。
        if now - _last_start_attempt < _START_COOLDOWN:
            return False
        _last_start_attempt = now
    exe = _find_ollama_exe()
    if not exe:
        return False
    try:
        _spawn(exe)
    except OSError:
        return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if _port_open(*address):
            return True
        time.sleep(0.2)
    return False


def _post_json(url, payload, api_key, timeout):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if (api_key or "").strip():
        headers["Authorization"] = "Bearer " + api_key.strip()
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise AIError(f"API 回應 {exc.code}：{detail}".strip()) from exc
    except urllib.error.URLError as exc:
        raise AIConnectionError(f"無法連線到 AI 服務：{exc.reason}") from exc
    except TimeoutError as exc:
        raise AIConnectionError("AI 服務逾時。") from exc
    except OSError as exc:
        raise AIConnectionError(f"連線中斷：{exc}") from exc
    except ValueError as exc:
        raise AIError("AI 服務回應不是有效的 JSON。") from exc


def clean_reply(text, max_chars=40):
    """Strip quoting/wrapping the model sometimes adds, then clamp length."""
    text = (text or "").strip()
    for quote in ('"', "'", "「", "」", "『", "』", "“", "”", "‘", "’"):
        text = text.strip(quote)
    text = " ".join(text.split())
    if max_chars and len(text) > max_chars:
        window = text[:max_chars]
        cut = max((window.rfind(ch) for ch in _BREAKS), default=-1)
        text = window[:cut + 1].rstrip() if cut >= max_chars // 3 else window.rstrip()
    return text


def build_messages(persona, message, history, max_chars, style=None):
    """Assemble the chat payload.

    ``style`` is an optional ``style_profile.Style`` mined from the user's own
    exported history. When present its guide goes into the system prompt. The
    guide is statistical on purpose: the model copies any full sentence it is
    shown, so samples are kept for display only and never sent.
    """
    system = (persona or DEFAULT_PERSONA).strip()
    if style:
        system += "\n\n" + style.guide
    system += (
        f"\n\n只輸出一句可以直接發送的回覆，不要加引號、不要加說明、不要換行。"
        f"長度控制在 {max_chars} 字以內。"
    )
    messages = [{"role": "system", "content": system}]
    for incoming, text in history or ():
        text = " ".join(str(text).split())[:500]
        if text:
            messages.append({"role": "user" if incoming else "assistant", "content": text})
    messages.append({"role": "user", "content": message})
    return messages


def generate_reply(*, base_url, api_key, model, message, persona="",
                   history=None, max_chars=40, timeout=20, post=_post_json,
                   style=None, start_service=None):
    """Ask the API for one reply line. Raises AIError on any failure."""
    if start_service is None:
        start_service = start_local_service
    if not (model or "").strip():
        raise AIError("未設定模型名稱。")
    url = (base_url or "").rstrip("/") + "/chat/completions"
    if not url.startswith(("http://", "https://")):
        raise AIError("API 位址需以 http:// 或 https:// 開頭。")
    # 本機服務（Ollama 等）不需要 API Key；只有遠端服務才要求。
    local = _is_local(base_url)
    if not local and not (api_key or "").strip():
        raise AIError("未設定 API Key。")

    payload = {
        "model": model,
        "messages": build_messages(persona, message, history, max_chars, style),
        "temperature": 0.9,
        "max_tokens": 150,
        "stream": False,
    }
    # Qwen3 這類推理模型預設先輸出大段思考再回答，單次回覆要幾十秒。
    # 實測本機 Ollama：chat_template_kwargs 沒有任何作用（模型照樣把 300 個
    # token 全花在思考上，正文為空），真正有效的是 reasoning_effort="none"，
    # 單次約 0.4～2 秒。不認得這個欄位的服務會忽略它，因此保留無害。
    payload["reasoning_effort"] = "none"

    # 偶爾（尤其模型首次載入）會回傳空內容，重試一次即可，不必讓這則訊息
    # 直接掉到預設回覆。連線被拒絕時若是本機服務，先嘗試拉起再重試。
    last_error = None
    for attempt in range(2):
        try:
            data = post(url, payload, api_key.strip(), timeout)
        except AIConnectionError:
            if attempt == 0 and local and start_service(base_url):
                continue
            raise
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIError("AI 服務回應格式不符預期。") from exc
        reply = clean_reply(content, max_chars)
        if reply:
            return reply
        last_error = AIError("AI 回覆為空。")
    raise last_error
