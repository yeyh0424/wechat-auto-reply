"""把 voice_wav 下的 wav 用 faster-whisper 转成文字。"""
from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

TARGET_SR = 16000  # whisper 要求 16kHz


def read_wav_16k(path: Path) -> tuple[np.ndarray, float]:
    """读 wav（silk 解码出来是 24kHz int16），线性重采样到 16kHz float32。"""
    with wave.open(str(path)) as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        raw = w.readframes(w.getnframes())
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    secs = len(audio) / sr if sr else 0.0
    if sr != TARGET_SR and len(audio):
        n = int(round(len(audio) * TARGET_SR / sr))
        audio = np.interp(np.linspace(0, len(audio) - 1, n),
                          np.arange(len(audio)), audio).astype(np.float32)
    return audio, secs


def main() -> int:
    wavdir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("voice_wav")
    model_name = sys.argv[2] if len(sys.argv) > 2 else "large-v3"
    out = Path(sys.argv[3]) if len(sys.argv) > 3 else Path("voice_text.json")

    device = "cpu"
    if "--cuda" in sys.argv:
        try:
            import ctranslate2
            if ctranslate2.get_supported_compute_types("cuda"):
                device = "cuda"
        except Exception:  # noqa: BLE001
            device = "cpu"

    print(f"加载模型 {model_name} (device={device}) ...", flush=True)
    model = WhisperModel(model_name, device=device, compute_type="float16" if device == "cuda" else "int8")

    results = []
    files = sorted(wavdir.glob("*.wav"))
    for i, f in enumerate(files, 1):
        audio, secs = read_wav_16k(f)
        try:
            segments, info = model.transcribe(
                audio, language="zh", beam_size=5,
                vad_filter=True,
                initial_prompt="以下是普通话的对话内容。",
            )
            text = "".join(s.text for s in segments).strip()
        except Exception as exc:  # noqa: BLE001
            print(f"[{i}/{len(files)}] {f.name} 失败: {exc}", flush=True)
            results.append({"file": f.name, "secs": round(secs, 2), "text": "", "error": str(exc)})
            continue
        print(f"[{i}/{len(files)}] {f.name} {secs:.1f}s: {text}", flush=True)
        results.append({"file": f.name, "secs": round(secs, 2), "text": text})

    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已写出", out.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
