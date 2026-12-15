#!/usr/bin/env python3
"""stt_stdio_worker.py — Persistent local faster-whisper STT worker.

Keeps tiny.en (int8 CPU) warm in RAM so board mic recordings transcribe in <0.5s.
Protocol: one JSON request per stdin line -> one JSON response per stdout line.
"""
from __future__ import annotations

import base64
import json
import sys

import numpy as np
from faster_whisper import WhisperModel  # type: ignore


def main() -> int:
    model_name = sys.argv[1] if len(sys.argv) > 1 else "tiny.en"
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
    except Exception as e:
        print(json.dumps({"ready": False, "error": f"{type(e).__name__}: {e}"}), flush=True)
        return 1

    print(json.dumps({"ready": True, "backend": f"faster-whisper:{model_name}"}), flush=True)

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            pcm = base64.b64decode(req.get("pcm_b64", ""))
            n = len(pcm) // 2
            if n < 3200:  # < 0.2s
                print(json.dumps({"ok": True, "text": ""}), flush=True)
                continue
            arr = np.frombuffer(pcm[: n * 2], dtype="<i2").astype(np.float32) / 32768.0
            arr = arr - float(np.mean(arr))
            orig_rms = float(np.sqrt(np.mean(arr * arr)))
            peak = float(np.max(np.abs(arr)))
            # Gentle software AGC for board ES7210 mic (cap at 12x so quiet room doesn't clip)
            if peak > 0.015:
                gain = min(12.0, 0.78 / peak)
                arr = np.clip(arr * gain, -1.0, 1.0)
            prompt = "Zoth Lattice."
            segs, _ = model.transcribe(
                arr, language="en", beam_size=2, vad_filter=True,
                initial_prompt=prompt,
                condition_on_previous_text=False,
            )
            text = " ".join(s.text.strip() for s in segs).strip()
            if not text and orig_rms >= 0.007:
                segs2, _ = model.transcribe(
                    arr, language="en", beam_size=2, vad_filter=False,
                    initial_prompt=prompt,
                    condition_on_previous_text=False,
                )
                text = " ".join(s.text.strip() for s in segs2).strip()
            print(json.dumps({"ok": True, "text": text}), flush=True)
        except Exception as e:
            print(json.dumps({"ok": False, "text": "", "error": f"{type(e).__name__}: {e}"}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
