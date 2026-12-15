#!/usr/bin/env python3
"""tts_engine.py — Local-first neural TTS producing 16 kHz mono PCM16 for ESP32-S3.

Backends (tried in order):
  1. Local Kokoro v1.0 ONNX persistent worker (sub-second, natural neural voice)
  2. edge-tts + ffmpeg
  3. espeak-ng + ffmpeg (always-available offline fallback)
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import List, Optional, Tuple

SAMPLE_RATE = 16000
HOST_DIR = Path(__file__).resolve().parent
WORKER_SCRIPT = HOST_DIR / "kokoro_stdio_worker.py"

KOKORO_PYTHON_CANDIDATES = [
    os.environ.get("ZOTH_KOKORO_PYTHON", ""),
    os.path.expanduser("~/.local/share/zoth-relay-mobile/venv/bin/python"),
    str(HOST_DIR.parent / ".venv" / "bin" / "python"),
    "/opt/zothos-ai-env/bin/python3",
]


class LocalTTS:
    def __init__(self, default_voice: str = "af_heart"):
        self.default_voice = default_voice
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._kokoro_voices: List[str] = []
        self._kokoro_failed = False

    def _find_kokoro_python(self) -> Optional[str]:
        model = os.environ.get("KOKORO_MODEL", os.path.expanduser("~/.local/share/zoth-tts/kokoro-v1.0.onnx"))
        voices = os.environ.get("KOKORO_VOICES", os.path.expanduser("~/.local/share/zoth-tts/voices-v1.0.bin"))
        if not (os.path.isfile(model) and os.path.isfile(voices)):
            return None
        for py in KOKORO_PYTHON_CANDIDATES:
            if py and os.path.isfile(py) and os.access(py, os.X_OK):
                return py
        return None

    def _ensure_kokoro(self) -> bool:
        if self._kokoro_failed:
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
        py = self._find_kokoro_python()
        if not py or not WORKER_SCRIPT.is_file():
            self._kokoro_failed = True
            return False
        try:
            proc = subprocess.Popen(
                [py, str(WORKER_SCRIPT)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            assert proc.stdout is not None
            ready_line = proc.stdout.readline()
            info = json.loads(ready_line) if ready_line else {}
            if info.get("ready"):
                self._proc = proc
                self._kokoro_voices = info.get("voices", [])
                return True
            proc.terminate()
            self._kokoro_failed = True
            return False
        except Exception:
            self._kokoro_failed = True
            return False

    def status(self) -> dict:
        py = self._find_kokoro_python()
        return {
            "kokoro_available": bool(py) and not self._kokoro_failed,
            "kokoro_warm": self._proc is not None and self._proc.poll() is None,
            "voices": self._kokoro_voices[:24] if self._kokoro_voices else [
                "af_heart", "af_bella", "af_nova", "am_adam", "am_fenrir", "bf_emma", "bm_george"
            ],
            "espeak_available": bool(shutil.which("espeak-ng") or shutil.which("espeak")),
            "ffmpeg_available": bool(shutil.which("ffmpeg")),
        }

    def synthesize_pcm16(
        self,
        text: str,
        voice: Optional[str] = None,
        speed: float = 1.08,
    ) -> Tuple[bytes, str]:
        """Return (pcm16le_16k_mono_bytes, backend_name)."""
        clean = " ".join((text or "").split()).strip()
        if not clean:
            return b"", "empty"
        use_voice = voice or self.default_voice

        # Tier 1: Local Kokoro v1.0 ONNX
        with self._lock:
            if self._ensure_kokoro() and self._proc and self._proc.stdin and self._proc.stdout:
                try:
                    req = json.dumps({"text": clean, "voice": use_voice, "speed": speed}) + "\n"
                    self._proc.stdin.write(req)
                    self._proc.stdin.flush()
                    resp_line = self._proc.stdout.readline()
                    resp = json.loads(resp_line) if resp_line else {}
                    if resp.get("ok") and resp.get("pcm_b64"):
                        return base64.b64decode(resp["pcm_b64"]), f"kokoro:{use_voice}"
                except Exception:
                    try:
                        self._proc.terminate()
                    except Exception:
                        pass
                    self._proc = None

        # Tier 2: espeak-ng + ffmpeg (always-offline guaranteed fallback)
        espeak = shutil.which("espeak-ng") or shutil.which("espeak")
        ffmpeg = shutil.which("ffmpeg")
        if espeak and ffmpeg:
            try:
                p1 = subprocess.run([espeak, "--stdout", "-s", "168", clean], capture_output=True, timeout=15)
                if p1.returncode == 0 and p1.stdout:
                    p2 = subprocess.run(
                        [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"],
                        input=p1.stdout, capture_output=True, timeout=15,
                    )
                    if p2.returncode == 0 and p2.stdout:
                        return p2.stdout, "espeak-ng"
            except Exception:
                pass

        # Tier 3: edge-tts (if network available & espeak missing)
        edge_bin = shutil.which("edge-tts") or "/opt/zothos-ai-env/bin/edge-tts"
        if ffmpeg and os.path.isfile(edge_bin):
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
                mp3_path = tf.name
            try:
                p1 = subprocess.run(
                    [edge_bin, "--voice", "en-US-AriaNeural", "--text", clean, "--write-media", mp3_path],
                    capture_output=True, timeout=20,
                )
                if p1.returncode == 0:
                    p2 = subprocess.run(
                        [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", mp3_path,
                         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"],
                        capture_output=True, timeout=15,
                    )
                    if p2.returncode == 0 and p2.stdout:
                        return p2.stdout, "edge-tts"
            finally:
                try:
                    os.unlink(mp3_path)
                except OSError:
                    pass

        return b"", "none"

    def close(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
            self._proc = None
