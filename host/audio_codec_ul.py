#!/usr/bin/env python3
"""audio_codec_ul.py — ITU-T G.711 u-law + PCM16/WAV utilities matching AudioCodecUl.h.

Provides bit-exact encode/decode compatibility with the ESP32-S3 firmware's
USB-Serial bidirectional voice channel (~21.3 KB/s base64 @ 16 kHz mono).
"""
from __future__ import annotations

import base64
import io
import math
import struct
import wave

SAMPLE_RATE = 16000


def _build_decode_table() -> list[int]:
    tbl = [0] * 256
    for u in range(256):
        inv = (~u) & 0xFF
        sign = inv & 0x80
        exponent = (inv >> 4) & 0x07
        mantissa = inv & 0x0F
        sample = ((mantissa << 3) + 0x84) << exponent
        sample -= 0x84
        tbl[u] = -sample if sign else sample
    return tbl


_ULAW_DEC = _build_decode_table()


def ulaw_encode_sample(pcm: int) -> int:
    bias = 0x84
    clip = 32635
    sign = 0x80 if pcm < 0 else 0x00
    sample = -pcm if pcm < 0 else pcm
    if sample > clip:
        sample = clip
    sample += bias

    exponent = 7
    mask = 0x4000
    while (sample & mask) == 0 and exponent > 0:
        exponent -= 1
        mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


def ulaw_encode_pcm16(pcm_bytes: bytes) -> bytes:
    n = len(pcm_bytes) // 2
    if n == 0:
        return b""
    samples = struct.unpack(f"<{n}h", pcm_bytes[: n * 2])
    return bytes(ulaw_encode_sample(s) for s in samples)


def ulaw_decode_to_pcm16(ulaw_bytes: bytes) -> bytes:
    if not ulaw_bytes:
        return b""
    tbl = _ULAW_DEC
    out = [tbl[b] for b in ulaw_bytes]
    return struct.pack(f"<{len(out)}h", *out)


def ulaw_b64_chunks(pcm_bytes: bytes, chunk_samples: int = 480) -> list[str]:
    """Encode 16 kHz mono PCM16 into base64 u-law chunks (~30 ms each)."""
    ulaw = ulaw_encode_pcm16(pcm_bytes)
    chunks: list[str] = []
    for i in range(0, len(ulaw), chunk_samples):
        chunks.append(base64.b64encode(ulaw[i : i + chunk_samples]).decode("ascii"))
    return chunks


def pcm16_b64_chunks(pcm_bytes: bytes, chunk_samples: int = 320) -> list[tuple[int, str]]:
    """Split lossless 16 kHz mono PCM16LE into (n_samples, base64) chunks (20 ms each)."""
    n_bytes = (len(pcm_bytes) // 2) * 2
    step = chunk_samples * 2
    chunks: list[tuple[int, str]] = []
    for i in range(0, n_bytes, step):
        seg = pcm_bytes[i : i + step]
        if seg:
            chunks.append((len(seg) // 2, base64.b64encode(seg).decode("ascii")))
    return chunks


def pcm16_rms(pcm_bytes: bytes) -> float:
    n = len(pcm_bytes) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm_bytes[: n * 2])
    acc = sum(s * s for s in samples)
    return math.sqrt(acc / n) / 32768.0


def pcm16_to_wav_bytes(pcm_bytes: bytes, sr: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()
