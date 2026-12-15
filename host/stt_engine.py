#!/usr/bin/env python3
"""stt_engine.py — Local Speech-to-Text for ESP32-S3 board mic recordings.

Uses faster-whisper (tiny.en, int8 CPU, already cached in HuggingFace hub cache)
either in-process or via a persistent helper worker from the repo's `.venv`,
keeping transcription latency under ~0.5s with zero cloud dependency.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

SAMPLE_RATE = 16000
HOST_DIR = Path(__file__).resolve().parent
REPO_DIR = HOST_DIR.parent
STT_WORKER = HOST_DIR / "stt_stdio_worker.py"

STT_PYTHON_CANDIDATES = [
    os.environ.get("ZOTH_STT_PYTHON", ""),
    str(REPO_DIR / ".venv" / "bin" / "python"),
    "/opt/zothos-ai-env/bin/python3",
    sys.executable,
]


class LocalSTT:
    def __init__(self, model_name: str = "tiny.en"):
        self.model_name = model_name
        self._lock = threading.Lock()
        self._inproc_model: Any = None
        self._proc: Optional[subprocess.Popen] = None
        self._backend: str = "uninitialized"
        self._failed = False

    def _try_inproc(self) -> bool:
        if self._inproc_model is not None:
            return True
        try:
            from faster_whisper import WhisperModel  # type: ignore
            self._inproc_model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
            self._backend = f"faster-whisper:{self.model_name}"
            return True
        except Exception:
            return False

    def _ensure_worker(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        if not STT_WORKER.is_file():
            return False
        for py in STT_PYTHON_CANDIDATES:
            if not (py and os.path.isfile(py) and os.access(py, os.X_OK)):
                continue
            try:
                proc = subprocess.Popen(
                    [py, str(STT_WORKER), self.model_name],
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
                    self._backend = info.get("backend", f"faster-whisper:{self.model_name}")
                    return True
                proc.terminate()
            except Exception:
                pass
        return False

    def status(self) -> Dict[str, Any]:
        return {
            "ready": (self._inproc_model is not None) or (self._proc is not None and self._proc.poll() is None),
            "backend": self._backend,
            "model": self.model_name,
            "venv_present": (REPO_DIR / ".venv" / "bin" / "python").is_file(),
        }

    def warmup(self) -> bool:
        with self._lock:
            if self._try_inproc():
                return True
            return self._ensure_worker()

    def close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    def transcribe_pcm16(self, pcm_bytes: bytes, sr: int = SAMPLE_RATE) -> Dict[str, Any]:
        if len(pcm_bytes) < sr:  # < 0.5 s
            return {"ok": True, "text": "", "backend": self._backend, "note": "too_short"}

        with self._lock:
            if self._try_inproc():
                import numpy as np
                n = len(pcm_bytes) // 2
                arr = np.frombuffer(pcm_bytes[: n * 2], dtype="<i2").astype(np.float32) / 32768.0
                arr = arr - float(np.mean(arr))
                orig_rms = float(np.sqrt(np.mean(arr * arr)))
                peak = float(np.max(np.abs(arr)))
                if peak > 0.015:
                    arr = np.clip(arr * min(12.0, 0.78 / peak), -1.0, 1.0)
                prompt = "Zoth Lattice."
                segs, _ = self._inproc_model.transcribe(
                    arr, language="en", beam_size=2, vad_filter=True,
                    initial_prompt=prompt,
                    condition_on_previous_text=False,
                )
                text = " ".join(s.text.strip() for s in segs).strip()
                if not text and orig_rms >= 0.007:
                    segs2, _ = self._inproc_model.transcribe(
                        arr, language="en", beam_size=2, vad_filter=False,
                        initial_prompt=prompt,
                        condition_on_previous_text=False,
                    )
                    text = " ".join(s.text.strip() for s in segs2).strip()
                return {"ok": True, "text": text, "backend": self._backend}

            if self._ensure_worker() and self._proc and self._proc.stdin and self._proc.stdout:
                try:
                    req = json.dumps({"pcm_b64": base64.b64encode(pcm_bytes).decode("ascii"), "sr": sr}) + "\n"
                    self._proc.stdin.write(req)
                    self._proc.stdin.flush()
                    resp_line = self._proc.stdout.readline()
                    resp = json.loads(resp_line) if resp_line else {}
                    resp.setdefault("backend", self._backend)
                    return resp
                except Exception as e:
                    try:
                        self._proc.terminate()
                    except Exception:
                        pass
                    self._proc = None
                    return {"ok": False, "text": "", "error": str(e), "backend": "worker_error"}

        return {
            "ok": False,
            "text": "",
            "error": "No local STT engine found (install faster-whisper in .venv)",
            "backend": "none",
        }
