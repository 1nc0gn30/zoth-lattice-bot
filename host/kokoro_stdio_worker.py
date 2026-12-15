#!/usr/bin/env python3
"""kokoro_stdio_worker.py — Persistent local Kokoro v1.0 ONNX TTS worker.

Spawned by host/tts_engine.py using the venv that carries kokoro_onnx.
Keeps the ONNX session hot in RAM so spoken replies synthesize in ~0.3-0.7s.
Protocol: one JSON request per stdin line -> one JSON response per stdout line.
"""
from __future__ import annotations

import base64
import json
import os
import sys

import numpy as np
import onnxruntime as ort

ort.set_default_logger_severity(3)
from kokoro_onnx import Kokoro  # type: ignore

DEFAULT_MODEL = os.path.expanduser("~/.local/share/zoth-tts/kokoro-v1.0.onnx")
DEFAULT_VOICES = os.path.expanduser("~/.local/share/zoth-tts/voices-v1.0.bin")
TARGET_SR = 16000


def _build_lpf_24k_to_16k(numtaps: int = 63) -> np.ndarray:
    """63-tap Blackman-windowed sinc LPF at 7.2 kHz for 48 kHz intermediate rate."""
    fc = 7200.0 / 48000.0  # Nyquist of 16 kHz is 8 kHz; 7.2 kHz gives clean guard band
    n = np.arange(numtaps, dtype=np.float64) - (numtaps - 1) / 2.0
    h = np.sinc(2.0 * fc * n) * np.blackman(numtaps)
    h /= np.sum(h)
    return (h * 2.0).astype(np.float32)  # *2 compensates for 2x zero-insertion gain


_LPF_48K = _build_lpf_24k_to_16k(63)


def resample_to_16k_int16(samples: np.ndarray, src_sr: int) -> bytes:
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return b""

    # Remove DC offset
    x = x - float(np.mean(x))

    # Anti-aliased resampling to 16,000 Hz
    if src_sr == 24000:
        # Exact rational 2/3 polyphase resample: 24 kHz -> 48 kHz (x2) -> LPF -> 16 kHz (/3)
        up = np.zeros(x.size * 2, dtype=np.float32)
        up[::2] = x
        filt = np.convolve(up, _LPF_48K, mode="same")
        x = filt[::3].astype(np.float32)
    elif src_sr != TARGET_SR:
        n_out = max(1, int(round(x.size * (TARGET_SR / float(src_sr)))))
        xp = np.linspace(0.0, 1.0, x.size, dtype=np.float64)
        xq = np.linspace(0.0, 1.0, n_out, dtype=np.float64)
        x = np.interp(xq, xp, x).astype(np.float32)

    # Zero-phase 110 Hz high-pass filter so tiny 1-inch shield speaker never slaps/buzzes on bass
    if x.size >= 64:
        spec = np.fft.rfft(x)
        freqs = np.fft.rfftfreq(x.size, d=1.0 / TARGET_SR)
        # Smooth raised-cosine roll-off below 115 Hz
        hp = np.clip((freqs - 70.0) / 55.0, 0.0, 1.0)
        hp = 0.5 - 0.5 * np.cos(np.pi * hp)
        x = np.fft.irfft(spec * hp, n=x.size).astype(np.float32)

    # Trim dead silence padding, then normalize cleanly with soft-knee limiting (zero clipping)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak > 1e-4:
        x = x * (0.64 / peak)
        x = np.tanh(x * 1.15) / np.tanh(1.15) * 0.68

    # 6 ms click-free linear fade-in & fade-out at utterance boundaries
    fade = min(96, x.size // 4)
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        x[:fade] *= ramp
        x[-fade:] *= ramp[::-1]

    x = np.clip(x, -0.95, 0.95)
    pcm = (x * 32767.0).astype("<i2")
    return pcm.tobytes()


def main() -> int:
    model_path = os.environ.get("KOKORO_MODEL", DEFAULT_MODEL)
    voices_path = os.environ.get("KOKORO_VOICES", DEFAULT_VOICES)
    if not os.path.isfile(model_path) or not os.path.isfile(voices_path):
        print(json.dumps({"ready": False, "error": "kokoro model/voices missing"}), flush=True)
        return 1

    kokoro = Kokoro(model_path, voices_path)
    voice_ids = sorted(np.load(voices_path).files)
    print(json.dumps({"ready": True, "voices": voice_ids}), flush=True)

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            text = str(req.get("text", "")).strip()
            voice = str(req.get("voice", "af_heart"))
            speed = float(req.get("speed", 1.08))
            if voice not in voice_ids:
                voice = "af_heart" if "af_heart" in voice_ids else voice_ids[0]
            lang = "en-gb" if voice.startswith(("bf_", "bm_")) else "en-us"
            if not text:
                print(json.dumps({"ok": False, "error": "empty text"}), flush=True)
                continue
            audio, sr = kokoro.create(text, voice=voice, speed=speed, lang=lang)
            pcm = resample_to_16k_int16(audio, int(sr))
            b64 = base64.b64encode(pcm).decode("ascii")
            print(json.dumps({"ok": True, "samples": len(pcm) // 2, "sr": TARGET_SR, "pcm_b64": b64}), flush=True)
        except Exception as e:
            print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
