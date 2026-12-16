#!/usr/bin/env python3
"""usb_bridge.py — Single-owner USB-Serial voice, telemetry, survey & agent bridge (v2.4).

Owns the single reader/writer lock on the ESP32-S3 serial port (921600 baud):
  - Dispatches RF sightings (`type: sight/survey`) to SurveyCollector
  - Tracks live ES8311/ES7210 mic VU level, audio_diag, latency telemetry & board state
  - Reassembles G.711 u-law mic streams -> Whisper STT -> ZothBrain (personas +
    timers + memory vault + system telemetry + Ollama + Hermes/AGY) -> Kokoro TTS
    -> lossless 16-bit PCM streaming to the ESP32-S3 PSRAM ring buffer
  - Instant cooperative Barge-In cancellation from shield buttons OR Web Deck
  - Live clock & countdown timer sync pushed to the 320x240 ST7789 HUD
  - Persists user persona, voice, speed, model, and voice_mode across restarts
"""
from __future__ import annotations

import base64
import json
import logging
import os
import queue
import re
import struct
import threading
import time
import zlib
from collections import deque
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import serial  # type: ignore
except ImportError:
    serial = None  # type: ignore


def lattice_line_is_text(raw: bytes) -> bool:
    """True for lattice NDJSON and boot logs. False for raw ADR-018 CSI bytes.

    CSI frames are binary and may contain 0x0A, so readline() can hand the
    bridge a fragment. Those fragments are dropped. Printable non-JSON lines
    (boot logs) are still returned to the caller.
    """
    if not raw:
        return False
    body = raw.rstrip(b"\r\n")
    if not body.strip(b" \t"):
        return False
    return all(b == 9 or 32 <= b <= 126 for b in body)

try:
    from host import audio_codec_ul, voice_tools, zoth_agents
    from host.ai_brain import ZothBrain, list_ollama_models
    from host.export_manager import ExportManager
    from host.stt_engine import LocalSTT
    from host.tts_engine import LocalTTS
except ImportError:
    import audio_codec_ul  # type: ignore
    import voice_tools  # type: ignore
    import zoth_agents  # type: ignore
    from ai_brain import ZothBrain, list_ollama_models  # type: ignore
    from export_manager import ExportManager  # type: ignore
    from stt_engine import LocalSTT  # type: ignore
    from tts_engine import LocalTTS  # type: ignore

logger = logging.getLogger("zoth_bridge")

_HALLUCINATION_EXACT = {
    "", ".", "..", "...", "you", "you.", "thank you", "thank you.",
    "thanks for watching", "thanks for watching.", "bye", "bye.", "hmm",
    "hmm.", "uh", "um", "oh", "okay", "okay.", "the", "a", "i",
    "zoth lattice", "zoth lattice.",
}
_WAKE_RE = re.compile(
    r"\b(zoth|zoff|soft|zot|bot|hey|computer|switch|scan|volume|hermes|agy|time|date|clear|mute|stop|timer|remember|recall|persona|system)\b",
    re.I,
)


def decode_rle_rgb332_to_png(rle_b64: str, w: int = 160, h: int = 120) -> Optional[bytes]:
    """Decode PackBits-RLE RGB332 framebuffer from ESP32-S3 into lossless 24-bit PNG (pure stdlib)."""
    try:
        raw = base64.b64decode(rle_b64)
    except Exception:
        return None
    total = w * h
    pix = bytearray(total)
    pos = 0
    i = 0
    n = len(raw)
    while i < n and pos < total:
        hdr = raw[i]
        i += 1
        if hdr & 0x80:
            run = hdr & 0x7F
            if i >= n:
                break
            val = raw[i]
            i += 1
            end = min(total, pos + run)
            pix[pos:end] = bytes([val]) * (end - pos)
            pos = end
        else:
            lit = hdr
            end = min(total, pos + lit)
            avail = min(end - pos, n - i)
            pix[pos:pos + avail] = raw[i:i + avail]
            pos += avail
            i += avail

    # Precompute 256-entry RGB332 -> RGB888 LUT for fast scanline packing
    lut = _RGB332_LUT
    rows = bytearray()
    row_stride = w
    for y in range(h):
        rows.append(0)  # PNG filter type 0 (None)
        base = y * row_stride
        for x in range(w):
            rows.extend(lut[pix[base + x]])

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype)
        crc = zlib.crc32(data, crc) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=3)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


_RGB332_LUT: Tuple[bytes, ...] = tuple(
    bytes((
        ((c >> 5) & 0x07) * 255 // 7,
        ((c >> 2) & 0x07) * 255 // 7,
        (c & 0x03) * 255 // 3,
    ))
    for c in range(256)
)


class AudioMonitorHub:
    """Thread-safe 16 kHz PCM16 live listen-in fan-out hub + rolling DVR & clip bookmarks."""

    def __init__(self, sr: int = 16000, dvr_seconds: int = 45):
        self.sr = sr
        self._max_dvr_bytes = sr * 2 * dvr_seconds
        self._lock = threading.Lock()
        self._subs: Dict[int, "queue.Queue[bytes]"] = {}
        self._next_id = 1
        self._dvr: deque[bytes] = deque()
        self._dvr_bytes = 0
        self._chunks_in = 0
        self._last_rx_ts = 0.0
        self._bookmarks: deque[Dict[str, Any]] = deque(maxlen=12)
        self._bookmark_wavs: Dict[int, bytes] = {}
        self._next_bm_id = 1

    def subscribe(self) -> Tuple[int, "queue.Queue[bytes]"]:
        q: "queue.Queue[bytes]" = queue.Queue(maxsize=64)
        with self._lock:
            cid = self._next_id
            self._next_id += 1
            self._subs[cid] = q
            return cid, q

    def unsubscribe(self, cid: int) -> int:
        with self._lock:
            self._subs.pop(cid, None)
            return len(self._subs)

    def listener_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def record_dvr_only(self, pcm: bytes) -> None:
        """Append PCM16 to rolling DVR without fanning out to live listeners (prevents intercom echo)."""
        if not pcm:
            return
        with self._lock:
            self._dvr.append(pcm)
            self._dvr_bytes += len(pcm)
            while self._dvr_bytes > self._max_dvr_bytes and self._dvr:
                dropped = self._dvr.popleft()
                self._dvr_bytes -= len(dropped)

    def publish_pcm16(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            self._chunks_in += 1
            self._last_rx_ts = time.time()
            self._dvr.append(pcm)
            self._dvr_bytes += len(pcm)
            while self._dvr_bytes > self._max_dvr_bytes and self._dvr:
                dropped = self._dvr.popleft()
                self._dvr_bytes -= len(dropped)
            subs = list(self._subs.values())
        for q in subs:
            try:
                q.put_nowait(pcm)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(pcm)
                except queue.Full:
                    pass

    def get_clip_wav(self, seconds: int = 30) -> bytes:
        want = max(1, min(60, int(seconds))) * self.sr * 2
        with self._lock:
            buf = b"".join(self._dvr)
        if len(buf) > want:
            buf = buf[-want:]
        return audio_codec_ul.pcm16_to_wav_bytes(buf, self.sr)

    def save_bookmark(
        self,
        label: str = "Clip",
        seconds: int = 15,
        pcm_override: Optional[bytes] = None,
    ) -> Dict[str, Any]:
        if pcm_override is not None:
            buf = pcm_override
        else:
            want = max(1, min(45, int(seconds))) * self.sr * 2
            with self._lock:
                buf = b"".join(self._dvr)
            if len(buf) > want:
                buf = buf[-want:]
        wav = audio_codec_ul.pcm16_to_wav_bytes(buf, self.sr)
        rms = round(audio_codec_ul.pcm16_rms(buf), 4) if buf else 0.0
        dur_s = round(len(buf) / float(self.sr * 2), 1)
        now = time.time()
        with self._lock:
            bid = self._next_bm_id
            self._next_bm_id += 1
            if len(self._bookmarks) == self._bookmarks.maxlen:
                oldest = self._bookmarks[0]["id"]
                self._bookmark_wavs.pop(oldest, None)
            meta = {
                "id": bid,
                "ts": round(now, 2),
                "time_str": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
                "label": (label or "Clip")[:80],
                "duration_s": dur_s,
                "size_bytes": len(wav),
                "rms": rms,
                "url": f"/api/audio/bookmark/{bid}.wav",
            }
            self._bookmarks.append(meta)
            self._bookmark_wavs[bid] = wav
        return meta

    def list_bookmarks(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(reversed(self._bookmarks))

    def get_bookmark_wav(self, bid: int) -> Optional[bytes]:
        with self._lock:
            return self._bookmark_wavs.get(bid)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "listeners": len(self._subs),
                "dvr_sec": round(self._dvr_bytes / float(self.sr * 2), 1),
                "chunks": self._chunks_in,
                "active": (time.time() - self._last_rx_ts) < 2.0,
                "bookmarks": len(self._bookmarks),
            }


class ScreenMirrorHub:
    """Holds latest real ESP32-S3 TFT PNG frame and notifies MJPEG / PNG viewers."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._png: Optional[bytes] = None
        self._seq = 0
        self._ts = 0.0
        self._dims: Tuple[int, int] = (0, 0)
        self._last_viewer_ts = 0.0
        self._viewers = 0

    def update(self, png_bytes: bytes, w: int = 0, h: int = 0) -> None:
        with self._cond:
            self._png = png_bytes
            self._seq += 1
            self._ts = time.time()
            if w and h:
                self._dims = (w, h)
            self._cond.notify_all()

    def note_viewer(self) -> None:
        with self._cond:
            self._last_viewer_ts = time.time()

    def add_stream_viewer(self) -> int:
        with self._cond:
            self._viewers += 1
            self._last_viewer_ts = time.time()
            return self._viewers

    def remove_stream_viewer(self) -> int:
        with self._cond:
            self._viewers = max(0, self._viewers - 1)
            return self._viewers

    def has_recent_viewer(self, grace_s: float = 10.0) -> bool:
        with self._cond:
            return self._viewers > 0 or (time.time() - self._last_viewer_ts) < grace_s

    def latest(self) -> Tuple[Optional[bytes], int, float]:
        with self._cond:
            self._last_viewer_ts = time.time()
            return self._png, self._seq, self._ts

    def wait_next(self, last_seq: int, timeout: float = 1.5) -> Tuple[Optional[bytes], int]:
        with self._cond:
            self._last_viewer_ts = time.time()
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._png, self._seq

    def stats(self) -> Dict[str, Any]:
        with self._cond:
            return {
                "has_frame": self._png is not None,
                "seq": self._seq,
                "age_s": round(time.time() - self._ts, 2) if self._ts else None,
                "viewers": self._viewers,
                "dims": list(self._dims),
            }


class USBCompanionBridge:
    def __init__(
        self,
        serial_conn: Any,
        collector: Optional[Any] = None,
        brain: Optional[ZothBrain] = None,
        tts: Optional[LocalTTS] = None,
        stt: Optional[LocalSTT] = None,
        prefs: Optional[voice_tools.PrefsStore] = None,
        watch_serial: bool = False,
    ):
        self._ser = serial_conn
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.collector = collector
        self.prefs = prefs or voice_tools.PrefsStore()
        saved = self.prefs.load()

        init_persona = str(saved.get("persona", "zoth"))
        init_model = str(saved.get("model", "")) or None
        self.brain = brain or ZothBrain(persona=init_persona)
        if init_model and brain is None:
            self.brain.model = init_model
        self.brain.timers.set_on_fire(self._on_timer_fired)

        self.tts = tts or LocalTTS()
        self.stt = stt or LocalSTT()

        self._started = False
        self._stop = threading.Event()
        self._cancel_speak = threading.Event()

        self._board_state: Dict[str, Any] = {
            "app": "ZOTH LATTICE",
            "ver": "v3.3",
            "ip": "USB",
            "ssid": "",
            "es7210": "41",
            "floor": 0.005,
            "temp_c": 0.0,
            "uptime_s": 0,
            "underruns": 0,
            "hud": "lattice",
            "bright": 100,
            "field": "sigil",
            "ramp": "ascii",
            "tube": voice_tools.get_persona(init_persona)["tube"],
            "sobel": True,
            "react": True,
            "paused": False,
            "vol": 75,
            "vad": True,
            "vad_thresh": 11,
            "mode": 0,
            "audio": False,
            "fps": 0.0,
            "caption": "",
            "caption_is_reply": True,
            "chip": voice_tools.get_persona(init_persona)["chip"],
            "menu_open": False,
            "menu_page": "main",
            "menu_cursor": 0,
            "wifi_pick": None,
            "mon": False,
            "mon_passive": False,
            "mirror": False,
            "hd": True,
            "stealth": False,
            "muted": False,
        }
        self.audio_hub = AudioMonitorHub(sr=16000, dvr_seconds=45)
        self.screen_hub = ScreenMirrorHub()
        self.exporter = ExportManager()
        self._mon_pinned = False
        self._mon_passive = False
        self._mirror_active_sent = False
        self._live_captions_on = False
        self._live_captions_stop = threading.Event()
        self._live_captions_thread: Optional[threading.Thread] = None
        self._live_captions: deque[Dict[str, Any]] = deque(maxlen=40)
        self._next_cap_id = 1
        self._live_level: Dict[str, Any] = {
            "rms": 0.0,
            "floor": 0.008,
            "level": 0.0,
            "zcr": 0.0,
            "state": "silence",
            "react": True,
            "mode": 0,
            "vad": False,
            "speaking": False,
            "ts": 0.0,
        }
        self._level_history: deque[Dict[str, Any]] = deque(maxlen=90)
        self._audio_diag: Dict[str, Any] = {}
        self._serial_log: deque[str] = deque(maxlen=80)
        self._last_metrics: Dict[str, Any] = {
            "stt_ms": 0,
            "ttfa_ms": 0,
            "tts_ms": 0,
            "total_ms": 0,
            "route": "idle",
        }

        # Active board mic recording buffer
        self._mic_active = False
        self._mic_ulaw = bytearray()
        self._mic_sr = 16000
        self._mic_trigger = "web"
        self._last_mic_wav_path = "/tmp/zoth_last_mic.wav"
        self._last_chip_sent = ""
        self._last_clock_sent = ""
        self._voice_name = str(saved.get("voice") or voice_tools.get_persona(init_persona)["voice"])
        self._voice_speed = max(0.85, min(1.35, float(saved.get("voice_speed", 1.08))))
        self._voice_mode = str(saved.get("voice_mode", "open"))
        if self._voice_mode not in ("open", "wake", "ptt"):
            self._voice_mode = "open"
        self._last_reply_ts = 0.0
        self._speak_lock = threading.Lock()
        self._port_hint = getattr(serial_conn, "port", None) if serial_conn else ("/dev/ttyUSB0" if watch_serial else None)
        self._baud_hint = getattr(serial_conn, "baudrate", 921600) if serial_conn else 921600
        self._watch_serial = bool(watch_serial or serial_conn is not None)

    # ------------------------------------------------------------------ I/O --
    def connected(self) -> bool:
        return self._ser is not None and bool(getattr(self._ser, "is_open", False))

    def send_json(self, obj: Dict[str, Any]) -> bool:
        if not self.connected():
            return False
        raw = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                self._ser.write(raw)
                self._ser.flush()
                return True
            except Exception as e:
                logger.error("Serial write error: %s", e)
                return False

    # ---------------------------------------------------------------- start --
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.brain.timers.start()
        if self.connected() or (self._watch_serial and serial is not None):
            threading.Thread(target=self._reader_loop, name="zoth-usb-rx", daemon=True).start()
            threading.Thread(target=self._chip_loop, name="zoth-chip-sync", daemon=True).start()
            if self.connected():
                threading.Timer(0.6, lambda: self.send_json({"status": 1})).start()
                threading.Timer(1.0, lambda: self.send_json({"diag": "audio"})).start()
                threading.Timer(1.3, self._sync_board_context).start()
            threading.Thread(target=self._prewarm_voice_workers, name="zoth-prewarm", daemon=True).start()

    def _prewarm_voice_workers(self) -> None:
        try:
            self.tts._ensure_kokoro()
        except Exception:
            pass
        try:
            self.stt.warmup()
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()
        self._live_captions_stop.set()
        self._cancel_speak.set()
        self.brain.timers.stop()
        self.tts.close()
        self.stt.close()

    def _sync_clock_to_board(self) -> None:
        clk = datetime.now().strftime("%I:%M%p").lstrip("0").replace("AM", "A").replace("PM", "P")
        if clk != self._last_clock_sent and self.connected():
            self._last_clock_sent = clk
            self.send_json({"clock": clk})

    def _sync_host_stats_to_board(self) -> None:
        if not self.connected():
            return
        st = voice_tools.get_system_stats()
        parts = []
        if "load_1m" in st:
            parts.append(f"L{st['load_1m']}")
        if "ram_used_gb" in st:
            parts.append(f"RAM {st['ram_used_gb']}/{st['ram_total_gb']}G")
        if "disk_free_gb" in st:
            parts.append(f"DSK {st['disk_free_gb']}G")
        if "battery_pct" in st:
            parts.append(f"BAT {st['battery_pct']}%")
        if parts:
            self.send_json({"host_stats": " ".join(parts)[:88]})

    def _sync_board_context(self) -> None:
        if not self.connected():
            return
        self._sync_clock_to_board()
        self.send_json({"persona": self.brain.persona})
        self.send_json({"vmode": self._voice_mode})
        self._sync_host_stats_to_board()
        for item in self.brain.history()[-8:]:
            k = "hist_u" if item.get("role") == "user" else "hist_a"
            txt = str(item.get("text", "")).strip()[:200]
            if txt:
                self.send_json({k: txt})

    def menu_control(self, *, menu: Optional[str] = None, nav: Optional[str] = None) -> Dict[str, Any]:
        cmd: Dict[str, Any] = {}
        if menu:
            cmd["menu"] = str(menu).strip().lower()
        if nav:
            cmd["nav"] = str(nav).strip().lower()
        sent = self.send_json(cmd) if cmd else False
        return {"ok": sent, "cmd": cmd}

    def _save_prefs(self) -> None:
        self.prefs.save({
            "persona": self.brain.persona,
            "voice": self._voice_name,
            "voice_speed": round(self._voice_speed, 2),
            "voice_mode": self._voice_mode,
            "model": self.brain.model,
        })

    def set_voice_mode(self, mode: str) -> str:
        m = (mode or "open").strip().lower()
        if m not in ("open", "wake", "ptt"):
            m = "open"
        self._voice_mode = m
        want_vad = 0 if m == "ptt" else 1
        self.send_json({"vad": want_vad})
        self.send_json({"vmode": m})
        with self._state_lock:
            self._board_state["vad"] = bool(want_vad)
            self._serial_log.append(f"[VOICE] mode -> {m.upper()}")
        self._save_prefs()
        return m

    def set_voice_speed(self, speed: float) -> float:
        self._voice_speed = round(max(0.85, min(1.35, float(speed))), 2)
        self._save_prefs()
        return self._voice_speed

    def set_persona(self, persona_id: str, *, announce: bool = False) -> Dict[str, Any]:
        p = self.brain.set_persona(persona_id)
        self._apply_persona_to_board(p)
        self._save_prefs()
        if announce and self.connected():
            threading.Thread(
                target=self.speak_text,
                args=(f"{p['label']} ready.", p["voice"]),
                daemon=True,
            ).start()
        return p

    def cycle_persona(self, *, announce: bool = True) -> Dict[str, Any]:
        nxt = voice_tools.next_persona_id(self.brain.persona)
        return self.set_persona(nxt, announce=announce)

    def _apply_persona_to_board(self, p: Dict[str, Any]) -> None:
        self._voice_name = p["voice"]
        self._voice_speed = float(p.get("speed", 1.08))
        self._last_chip_sent = p["chip"]
        with self._state_lock:
            self._board_state["tube"] = p["tube"]
            self._board_state["chip"] = p["chip"]
            self._serial_log.append(f"[PERSONA] -> {p['label']} ({p['voice']} / {p['tube']})")
        self.send_json({"tube": p["tube"], "chip": p["chip"], "chip_col": "cyan", "sfx": "persona"})
        self.send_json({"persona": p["id"]})

    def barge_in(self, reason: str = "web") -> Dict[str, Any]:
        """Immediately abort in-flight Ollama/Kokoro speech streaming and silence ESP32."""
        self._cancel_speak.set()
        self.send_json({"stop_spk": 1})
        with self._state_lock:
            self._board_state["mode"] = 0
            self._serial_log.append(f"[BARGE-IN:{reason}] speech interrupted")
        return {"ok": True, "interrupted": True, "reason": reason}

    def _on_timer_fired(self, item: Dict[str, Any]) -> None:
        lbl = item.get("label", "Timer")
        with self._state_lock:
            self._serial_log.append(f"[TIMER DONE] {lbl}")
        nxt = self.brain.timers.nearest_remaining()
        self.send_json({"timer_s": nxt["remaining_s"] if nxt else 0, "sfx": "alarm"})
        if self.connected():
            time.sleep(0.55)
            self.speak_text(f"Timer complete: {lbl}.", voice=self._voice_name)

    def _try_reconnect(self) -> None:
        if serial is None or not self._port_hint:
            return
        # Strictly target LAFVIN CP2102 UART ports only — never touch /dev/ttyACM* boards.
        candidates = [
            self._port_hint,
            "/dev/serial/by-id/usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0",
            "/dev/ttyUSB0",
            "/dev/ttyUSB1",
        ]
        seen = set()
        for cand in candidates:
            if not cand or cand in seen or not os.path.exists(cand):
                continue
            seen.add(cand)
            try:
                new_ser = serial.Serial(cand, self._baud_hint, timeout=0.5)
                self._ser = new_ser
                self._port_hint = cand
                with self._state_lock:
                    self._serial_log.append(f"[USB] reconnected to {cand} @ {self._baud_hint}")
                self.send_json({"status": 1})
                self.send_json({"diag": "audio"})
                threading.Timer(0.5, self._sync_board_context).start()
                return
            except Exception:
                continue

    def _reader_loop(self) -> None:
        while not self._stop.is_set():
            if not self.connected():
                time.sleep(1.5)
                self._try_reconnect()
                continue
            try:
                raw = self._ser.readline()
            except Exception as e:
                logger.warning("Serial read error (will auto-reconnect): %s", e)
                with self._state_lock:
                    self._serial_log.append(f"[USB] disconnected ({e}) — watching for replug")
                try:
                    self._ser.close()
                except Exception:
                    pass
                time.sleep(1.5)
                continue
            if not raw or not lattice_line_is_text(raw):
                continue
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if not line.startswith("{"):
                with self._state_lock:
                    self._serial_log.append(line[:200])
                continue
            self._handle_ndjson(line)

    def _handle_ndjson(self, line: str) -> None:
        try:
            obj = json.loads(line)
        except Exception:
            return
        if not isinstance(obj, dict):
            return

        t = obj.get("type")
        if t == "level":
            obj["ts"] = round(time.time(), 2)
            with self._state_lock:
                self._live_level = obj
                self._level_history.append({
                    "rms": float(obj.get("rms", 0.0)),
                    "floor": float(obj.get("floor", 0.008)),
                    "level": float(obj.get("level", 0.0)),
                    "speaking": bool(obj.get("speaking", False)),
                })
                if "floor" in obj:
                    self._board_state["floor"] = obj["floor"]
                if "mode" in obj:
                    self._board_state["mode"] = obj["mode"]
                if "vad" in obj:
                    self._board_state["vad"] = obj["vad"]
            return

        if t == "barge_in":
            self._cancel_speak.set()
            btn = str(obj.get("btn", "hw"))
            with self._state_lock:
                self._serial_log.append(f"[BARGE-IN:{btn.upper()}] hardware interrupt")
            return

        if t == "persona_next":
            threading.Thread(target=self.cycle_persona, kwargs={"announce": True}, daemon=True).start()
            return

        if t == "menu_state":
            with self._state_lock:
                self._board_state["menu_open"] = bool(obj.get("open", False))
                if "page" in obj:
                    self._board_state["menu_page"] = str(obj["page"])
                if "cursor" in obj:
                    self._board_state["menu_cursor"] = int(obj["cursor"])
            return

        if t == "wifi_pick":
            ssid = str(obj.get("ssid", "")).strip()
            if ssid:
                with self._state_lock:
                    self._board_state["wifi_pick"] = {
                        "ssid": ssid,
                        "enc": str(obj.get("enc", "wpa2")),
                        "ts": round(time.time(), 2),
                    }
                    self._serial_log.append(f"[WIFI] Shield picked SSID={ssid!r} — enter key in Web Deck")
            return

        if t == "menu_action":
            self._handle_menu_action(obj)
            return

        if t in ("sight", "survey"):
            if self.collector:
                self.collector._ingest(line)
            if t == "survey":
                with self._state_lock:
                    self._serial_log.append(line[:200])
            return

        if t == "audio_diag":
            with self._state_lock:
                self._audio_diag = obj
                self._serial_log.append(line[:200])
            return

        if t == "spk_stats":
            with self._state_lock:
                self._board_state["last_spk_stats"] = obj
                self._serial_log.append(
                    f"[SPK] rx={obj.get('rx_samples')} bad={obj.get('rx_bad')} "
                    f"underruns={obj.get('underruns')} peak={obj.get('peak_buf')}"
                )
            return

        if t == "m":
            b64 = obj.get("d", "")
            if b64:
                try:
                    ulaw = base64.b64decode(b64)
                    pcm = audio_codec_ul.ulaw_decode_to_pcm16(ulaw)
                    self.audio_hub.publish_pcm16(pcm)
                except Exception:
                    pass
            return

        if t == "fb":
            rle = obj.get("rle", "")
            w = int(obj.get("w", 160))
            h = int(obj.get("h", 120))
            if rle and 16 <= w <= 320 and 16 <= h <= 240:
                png = decode_rle_rgb332_to_png(rle, w=w, h=h)
                if png:
                    self.screen_hub.update(png, w=w, h=h)
            return

        if t == "csi":
            with self._state_lock:
                self._board_state["csi"] = obj.get("state") == "on"
                if "csi_mode" in obj:
                    self._board_state["csi_mode"] = obj.get("csi_mode")
                if "channel" in obj:
                    self._board_state["csi_ch"] = obj.get("channel")
                if "hz" in obj:
                    self._board_state["csi_hz"] = obj.get("hz")
                if "frames" in obj:
                    self._board_state["csi_frames"] = obj.get("frames")
                self._serial_log.append(line[:200])
            return

        if t in ("status", "face", "pong", "boot", "wifi"):
            with self._state_lock:
                for k in ("app", "ver", "ip", "ssid", "es7210", "floor", "temp_c",
                          "uptime_s", "underruns", "heap", "psram", "audio", "hud",
                          "bright", "field", "ramp", "tube", "sobel", "react", "paused", "vol",
                          "mic_gain", "vad", "vad_thresh", "mode", "fps", "menu_open",
                          "menu_page", "mon", "mon_passive", "mirror", "hd", "stealth",
                          "muted", "csi", "csi_mode", "csi_ch", "csi_hz", "csi_frames"):
                    if k in obj:
                        self._board_state[k] = obj[k]
                if t != "status":
                    self._serial_log.append(line[:200])
            if t == "boot":
                threading.Timer(0.8, self._sync_board_context).start()
            return

        if t == "mic_start":
            self._mic_active = True
            self._mic_ulaw = bytearray()
            self._mic_sr = int(obj.get("sr", 16000))
            self._mic_trigger = str(obj.get("trigger", "web"))
            with self._state_lock:
                self._serial_log.append(f"[MIC:{self._mic_trigger.upper()}] recording started")
            return

        if t == "mic_data" and self._mic_active:
            b64 = obj.get("b64", "")
            if b64:
                try:
                    ulaw = base64.b64decode(b64)
                    self._mic_ulaw.extend(ulaw)
                    if self.audio_hub.listener_count() > 0 or self._live_captions_on:
                        self.audio_hub.publish_pcm16(audio_codec_ul.ulaw_decode_to_pcm16(ulaw))
                except Exception:
                    pass
            return

        if t == "mic_end":
            self._mic_active = False
            ulaw_copy = bytes(self._mic_ulaw)
            sr = self._mic_sr
            reason = str(obj.get("reason", ""))
            trigger = str(obj.get("trigger", self._mic_trigger))
            with self._state_lock:
                self._serial_log.append(
                    f"[MIC:{trigger.upper()}] ended ({len(ulaw_copy)} samples, {reason})"
                )
            if reason == "cancelled":
                self.send_json({"mode": "idle"})
                return
            threading.Thread(
                target=self._process_mic_utterance,
                args=(ulaw_copy, sr, trigger),
                name="zoth-voice-turn",
                daemon=True,
            ).start()
            return

        if t == "spawn_req":
            agent = str(obj.get("agent", "hermes")).lower()
            task = str(obj.get("task", "")).strip()
            if task:
                threading.Thread(
                    target=self._spawn_agent_job,
                    args=(agent, task),
                    daemon=True,
                ).start()
            return

        with self._state_lock:
            self._serial_log.append(line[:200])

    def _handle_menu_action(self, obj: Dict[str, Any]) -> None:
        act = str(obj.get("action", "")).strip().lower()
        val = str(obj.get("value", "")).strip()
        with self._state_lock:
            self._serial_log.append(f"[MENU] action={act}" + (f" val={val}" if val else ""))

        if act == "persona" and val:
            p = self.brain.set_persona(val)
            self._voice_name = p["voice"]
            self._voice_speed = float(p.get("speed", 1.08))
            self._last_chip_sent = p["chip"]
            with self._state_lock:
                self._board_state["tube"] = p["tube"]
                self._board_state["chip"] = p["chip"]
            self._save_prefs()
        elif act == "voice_mode" and val in ("open", "wake", "ptt"):
            self._voice_mode = val
            self._save_prefs()
        elif act == "test_speak":
            threading.Thread(
                target=self.speak_text,
                args=("Zoth Lattice version 3.2 online. Scope, cockpit, and telepresence ready.", self._voice_name),
                daemon=True,
            ).start()
        elif act == "replay":
            txt = str(obj.get("text", "")).strip()
            if txt:
                threading.Thread(target=self.speak_text, args=(txt, self._voice_name), daemon=True).start()
        elif act == "clear_history":
            self.brain.clear_history()
        elif act == "clear_survey":
            if self.collector:
                self.collector.clear()
        elif act == "timer_add":
            secs = max(1, min(86400, int(obj.get("seconds", 60))))
            self.brain.timers.add(secs, label="Shield Timer")
        elif act == "timer_cancel":
            self.brain.timers.cancel_all()
        elif act == "system_stats":
            st = voice_tools.get_system_stats()
            self._sync_host_stats_to_board()
            threading.Thread(target=self.speak_text, args=(st["summary"], self._voice_name), daemon=True).start()

    # ------------------------------------------------------------ voice AI --
    def _is_ambient_hallucination(self, text: str, rms: float, trigger: str) -> bool:
        norm = re.sub(r"\s+", " ", (text or "").strip().lower())
        if norm in _HALLUCINATION_EXACT:
            return True
        if trigger == "vad" and rms < 0.009 and len(norm.split()) <= 2:
            return True
        return False

    def _process_mic_utterance(self, ulaw_bytes: bytes, sr: int, trigger: str = "web") -> None:
        pcm = audio_codec_ul.ulaw_decode_to_pcm16(ulaw_bytes)
        rms = audio_codec_ul.pcm16_rms(pcm)
        try:
            with open(self._last_mic_wav_path, "wb") as f:
                f.write(audio_codec_ul.pcm16_to_wav_bytes(pcm, sr))
        except OSError:
            pass

        min_bytes = int(sr * 2 * 0.45)
        if len(pcm) < min_bytes or rms < 0.003:
            if trigger == "vad":
                self.send_json({"mode": "idle"})
            else:
                self.send_json({"mode": "idle", "reply": "NO SPEECH DETECTED", "sfx": "error"})
            return

        self.send_json({"mode": "think", "reply": "TRANSCRIBING..."})
        t_stt = time.time()
        stt_res = self.stt.transcribe_pcm16(pcm, sr=sr)
        stt_ms = round((time.time() - t_stt) * 1000)
        transcript = (stt_res.get("text") or "").strip()
        with self._state_lock:
            self._serial_log.append(f"[STT:{trigger}:{rms:.4f}:{stt_ms}ms] {transcript!r}")

        if not transcript or self._is_ambient_hallucination(transcript, rms, trigger):
            if trigger == "vad":
                self.send_json({"mode": "idle"})
            else:
                err = stt_res.get("error")
                msg = "STT OFFLINE" if err else "DID NOT CATCH THAT"
                self._set_caption(msg, is_reply=True)
                self.send_json({"mode": "idle", "reply": msg, "sfx": "error"})
            return

        if trigger == "vad" and self._voice_mode == "wake":
            in_followup = (time.time() - self._last_reply_ts) < 20.0
            if not in_followup and not _WAKE_RE.search(transcript):
                with self._state_lock:
                    self._serial_log.append(f"[WAKE] ignored (say 'Zoth'): {transcript!r}")
                self.send_json({"mode": "idle"})
                return

        self._set_caption(transcript[:96], is_reply=False)
        self.send_json({"say": transcript[:96], "mode": "think"})
        res = self._run_brain_and_speak(
            transcript,
            source=f"board_{trigger}",
            voice=self._voice_name,
            speak=True,
            stt_ms=stt_ms,
        )
        if res.get("reply"):
            self._last_reply_ts = time.time()

    def _run_brain_and_speak(
        self,
        prompt: str,
        *,
        source: str = "web",
        model: Optional[str] = None,
        voice: Optional[str] = None,
        speak: bool = True,
        stt_ms: int = 0,
    ) -> Dict[str, Any]:
        """Run ZothBrain with streaming sentence-by-sentence Kokoro TTS + cooperative barge-in."""
        t_turn0 = time.time()
        tts_stats: Dict[str, Any] = {
            "spoken": False,
            "sentences": 0,
            "duration_s": 0.0,
            "chunks": 0,
            "synth_ms": 0,
            "ttfa_ms": 0,
        }
        stream_started = False

        def on_sentence(sentence: str, idx: int) -> None:
            nonlocal stream_started
            if self._cancel_speak.is_set() or not speak or not self.connected() or not sentence.strip():
                return
            # Read self._voice_name dynamically so persona switches immediately use the new voice!
            use_voice = voice if (voice and idx == 0 and self._voice_name == voice) else self._voice_name
            if not stream_started:
                tts_stats["ttfa_ms"] = round((time.time() - t_turn0) * 1000)
            info = self._stream_sentence(sentence, voice=use_voice, first=(not stream_started))
            if info.get("spoken"):
                stream_started = True
                tts_stats["spoken"] = True
                tts_stats["engine"] = info.get("engine")
                tts_stats["sentences"] += 1
                tts_stats["duration_s"] = round(tts_stats["duration_s"] + float(info.get("duration_s", 0)), 2)
                tts_stats["chunks"] += int(info.get("chunks", 0))
                tts_stats["synth_ms"] += int(info.get("synth_ms", 0))

        with self._speak_lock:
            self._cancel_speak.clear()
            res = self.brain.process(
                prompt,
                model=model,
                source=source,
                on_board_cmd=self.send_json,
                on_spawn_agent=self._spawn_agent_job,
                on_persona_change=self._apply_persona_to_board,
                on_sentence=on_sentence if (speak and self.connected()) else None,
                cancel_event=self._cancel_speak,
            )
            if stream_started and not self._cancel_speak.is_set():
                self.send_json({"spk_end": 1})
            elif res.get("reply") and not self._cancel_speak.is_set():
                self._set_caption(res["reply"][:220], is_reply=True)
                if self.connected():
                    self.send_json({"reply": res["reply"][:220], "mode": "idle"})
            elif self.connected() and not self._cancel_speak.is_set():
                self.send_json({"mode": "idle"})

        total_ms = round((time.time() - t_turn0) * 1000)
        with self._state_lock:
            self._last_metrics = {
                "stt_ms": stt_ms,
                "ttfa_ms": tts_stats["ttfa_ms"],
                "tts_ms": tts_stats["synth_ms"],
                "total_ms": total_ms,
                "route": res.get("route", "unknown"),
            }
            if res.get("reply"):
                self._serial_log.append(f"[AI:{res.get('route')}:{total_ms}ms] {res['reply'][:110]}")
        res["tts"] = tts_stats
        res["metrics"] = dict(self._last_metrics)
        return res

    def _stream_sentence(self, text: str, *, voice: str, first: bool) -> Dict[str, Any]:
        """Synthesize one sentence via Kokoro and stream lossless 16-bit PCM to ESP32."""
        if self._cancel_speak.is_set():
            return {"spoken": False, "cancelled": True}
        self._set_caption(text[:220], is_reply=True)
        t0 = time.time()
        pcm, engine = self.tts.synthesize_pcm16(text, voice=voice, speed=self._voice_speed)
        synth_ms = round((time.time() - t0) * 1000)
        if not pcm or self._cancel_speak.is_set():
            return {"spoken": False, "engine": engine, "cancelled": self._cancel_speak.is_set()}
        chunks = audio_codec_ul.pcm16_b64_chunks(pcm, chunk_samples=320)
        dur_s = round(len(pcm) / 32000.0, 2)
        if first:
            self.send_json({"spk_start": 1, "caption": text[:220]})
        else:
            self.send_json({"spk_more": 1, "caption": text[:220]})
        time.sleep(0.045)

        t_stream0 = time.time()
        with self._write_lock:
            if not self.connected() or self._cancel_speak.is_set():
                return {"spoken": False, "engine": engine, "cancelled": self._cancel_speak.is_set()}
            try:
                for idx, (n_samp, b64) in enumerate(chunks):
                    if self._cancel_speak.is_set():
                        self._ser.write(b'{"stop_spk":1}\n')
                        self._ser.flush()
                        return {"spoken": False, "engine": engine, "cancelled": True}
                    line = (json.dumps({"p": b64, "n": n_samp}, separators=(",", ":")) + "\n").encode("utf-8")
                    self._ser.write(line)
                    if self.audio_hub.listener_count() > 0:
                        try:
                            self.audio_hub.publish_pcm16(base64.b64decode(b64))
                        except Exception:
                            pass
                    target = t_stream0 + (idx + 1) * 0.0175
                    rem = target - time.time()
                    if rem > 0.001:
                        time.sleep(rem)
                self._ser.flush()
            except Exception as e:
                logger.error("Serial PCM stream error: %s", e)
                return {"spoken": False, "engine": engine, "error": str(e)}

        with self._state_lock:
            self._serial_log.append(f"[TTS:{engine}] {dur_s}s PCM16 ({synth_ms}ms) -> {len(chunks)} chunks")
        return {
            "spoken": True,
            "engine": engine,
            "duration_s": dur_s,
            "synth_ms": synth_ms,
            "chunks": len(chunks),
        }

    def _set_caption(self, text: str, *, is_reply: bool) -> None:
        with self._state_lock:
            self._board_state["caption"] = text
            self._board_state["caption_is_reply"] = is_reply

    def process_browser_audio(
        self,
        ulaw_b64: str,
        *,
        sr: int = 16000,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        speak: bool = True,
    ) -> Dict[str, Any]:
        """Transcribe browser-captured G.711 u-law audio, route through brain, speak on board."""
        try:
            ulaw_bytes = base64.b64decode(ulaw_b64)
        except Exception as e:
            return {"ok": False, "error": f"invalid base64 audio: {e}"}

        pcm = audio_codec_ul.ulaw_decode_to_pcm16(ulaw_bytes)
        rms = audio_codec_ul.pcm16_rms(pcm)
        try:
            with open(self._last_mic_wav_path, "wb") as f:
                f.write(audio_codec_ul.pcm16_to_wav_bytes(pcm, sr))
        except OSError:
            pass

        if len(pcm) < 3200 or rms < 0.0015:
            return {"ok": False, "error": "no speech detected", "rms": round(rms, 4)}

        self.send_json({"mode": "think", "reply": "TRANSCRIBING..."})
        t_stt = time.time()
        stt_res = self.stt.transcribe_pcm16(pcm, sr=sr)
        stt_ms = round((time.time() - t_stt) * 1000)
        transcript = (stt_res.get("text") or "").strip()
        with self._state_lock:
            self._serial_log.append(f"[WEB-STT:{stt_res.get('backend')}:{stt_ms}ms] {transcript!r}")

        if not transcript:
            self.send_json({"mode": "idle", "reply": "DID NOT CATCH THAT"})
            return {"ok": False, "error": stt_res.get("error") or "empty transcript", "stt": stt_res}

        res = self._run_brain_and_speak(
            transcript,
            source="browser_mic",
            model=model,
            voice=voice or self._voice_name,
            speak=speak,
            stt_ms=stt_ms,
        )
        res["transcript"] = transcript
        res["stt"] = stt_res
        return res

    def set_board_wifi(self, ssid: str, password: str = "") -> bool:
        ok = self.send_json({"wifi_ssid": ssid, "wifi_pass": password})
        with self._state_lock:
            self._serial_log.append(f"[WIFI] provisioning SSID={ssid!r} (credentials redacted)")
        return ok

    def clear_board_wifi(self) -> bool:
        ok = self.send_json({"wifi_clear": 1})
        with self._state_lock:
            self._board_state["ssid"] = ""
            self._board_state["ip"] = "USB"
            self._serial_log.append("[WIFI] cleared NVS credentials")
        return ok

    def ask_and_speak(
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        speak: bool = True,
    ) -> Dict[str, Any]:
        """Web/API prompt -> streaming ZothBrain -> Kokoro reply on board."""
        if voice:
            self._voice_name = voice
        self._set_caption(prompt[:96], is_reply=False)
        self.send_json({"say": prompt[:96], "mode": "think"})
        res = self._run_brain_and_speak(
            prompt,
            source="web",
            model=model,
            voice=voice or self._voice_name,
            speak=speak,
        )
        if res.get("reply"):
            self._last_reply_ts = time.time()
        return res

    def speak_text(self, text: str, voice: Optional[str] = None) -> Dict[str, Any]:
        """Synthesize text via local Kokoro TTS and stream lossless 16-bit PCM to ESP32."""
        use_voice = voice or self._voice_name
        with self._speak_lock:
            self._cancel_speak.clear()
            info = self._stream_sentence(text, voice=use_voice, first=True)
            if info.get("spoken") and not self._cancel_speak.is_set():
                self.send_json({"spk_end": 1})
            elif not self._cancel_speak.is_set():
                self.send_json({"reply": text[:220], "mode": "idle"})
            return info

    # ---------------------------------------------------- v3.0 live stream --
    def subscribe_live_audio(self) -> Tuple[int, "queue.Queue[bytes]"]:
        cid, q = self.audio_hub.subscribe()
        if self.connected() and not self._board_state.get("mon"):
            self.send_json({"mon": 1, "passive": 1 if self._mon_passive else 0})
            with self._state_lock:
                self._board_state["mon"] = True
                self._serial_log.append("[LISTEN-IN] Live ES7210 monitor stream ON")
        return cid, q

    def unsubscribe_live_audio(self, cid: int) -> None:
        rem = self.audio_hub.unsubscribe(cid)
        if rem == 0 and not self._mon_pinned and self.connected():
            self.send_json({"mon": 0})
            with self._state_lock:
                self._board_state["mon"] = False
                self._serial_log.append("[LISTEN-IN] Live monitor stream OFF (0 listeners)")

    def set_monitor_mode(self, enabled: Optional[bool] = None, passive: Optional[bool] = None) -> Dict[str, Any]:
        if passive is not None:
            self._mon_passive = bool(passive)
        if enabled is not None:
            self._mon_pinned = bool(enabled)
        want_on = self._mon_pinned or (self.audio_hub.listener_count() > 0)
        cmd: Dict[str, Any] = {"mon": 1 if want_on else 0, "passive": 1 if self._mon_passive else 0}
        sent = self.send_json(cmd)
        with self._state_lock:
            self._board_state["mon"] = want_on
            self._board_state["mon_passive"] = self._mon_passive
        return {"ok": True, "sent": sent, "mon": want_on, "passive": self._mon_passive}

    def ensure_mirror_active(self) -> None:
        self.screen_hub.note_viewer()
        if self.connected() and not self._mirror_active_sent:
            self._mirror_active_sent = True
            self.send_json({"mirror": 1})
            with self._state_lock:
                self._board_state["mirror"] = True

    def apply_profile(self, profile_id: str) -> Dict[str, Any]:
        """Apply a one-tap hardware + audio + HUD operating profile to the LAFVIN board."""
        pid = (profile_id or "").strip().lower()
        profiles: Dict[str, Dict[str, Any]] = {
            "desk": {
                "label": "Desk AI",
                "cmds": [{"hud": "lattice"}, {"bright": 100}, {"vol": 75}, {"mic_gain": 228}, {"vad": 1}, {"vad_thresh": 11}, {"stealth": 0}, {"mute": 0}],
                "mon_enabled": None,
                "mon_passive": False,
            },
            "stealth": {
                "label": "Stealth Listen-In",
                "cmds": [{"hud": "scope"}, {"mic_gain": 255}, {"vad": 0}, {"mute": 1}, {"stealth": 1}],
                "mon_enabled": True,
                "mon_passive": True,
            },
            "night": {
                "label": "Night Clock",
                "cmds": [{"hud": "clock"}, {"tube": "amber"}, {"bright": 40}, {"vol": 35}, {"mic_gain": 235}, {"vad": 1}, {"vad_thresh": 10}, {"stealth": 0}, {"mute": 0}],
                "mon_enabled": False,
                "mon_passive": False,
            },
            "loud": {
                "label": "Loud Room",
                "cmds": [{"hud": "cockpit"}, {"bright": 100}, {"vol": 92}, {"mic_gain": 175}, {"vad": 1}, {"vad_thresh": 22}, {"stealth": 0}, {"mute": 0}],
                "mon_enabled": False,
                "mon_passive": False,
            },
        }
        spec = profiles.get(pid)
        if not spec:
            return {"ok": False, "error": f"Unknown profile: {pid}"}
        for c in spec["cmds"]:
            self.send_json(c)
        if spec["mon_enabled"] is not None or spec["mon_passive"]:
            self.set_monitor_mode(enabled=spec["mon_enabled"], passive=spec["mon_passive"])
        else:
            self.set_monitor_mode(passive=False)
        self.send_json({"status": 1})
        with self._state_lock:
            self._serial_log.append(f"[PROFILE] applied {spec['label']} ({pid})")
        return {"ok": True, "profile": pid, "label": spec["label"]}

    def send_remote_button(self, btn: str) -> Dict[str, Any]:
        allowed = {"up", "down", "select", "menu", "back", "ptt", "barge", "silence"}
        b = (btn or "").strip().lower()
        if b not in allowed:
            return {"ok": False, "error": f"Unknown button: {b}"}
        if b in ("barge", "silence"):
            self._cancel_speak.set()
        sent = self.send_json({"btn": b})
        with self._state_lock:
            self._serial_log.append(f"[REMOTE] btn={b}")
        return {"ok": True, "sent": sent, "btn": b}

    def set_live_captions(self, enabled: bool) -> Dict[str, Any]:
        want = bool(enabled)
        if want == self._live_captions_on:
            return {"ok": True, "enabled": self._live_captions_on}
        if want:
            self._live_captions_on = True
            self._live_captions_stop.clear()
            t = threading.Thread(
                target=self._live_captions_worker,
                name="zoth-live-captions",
                daemon=True,
            )
            self._live_captions_thread = t
            t.start()
            with self._state_lock:
                self._serial_log.append("[CAPTIONS] Live room Whisper auto-transcription ON")
        else:
            self._live_captions_on = False
            self._live_captions_stop.set()
            with self._state_lock:
                self._serial_log.append("[CAPTIONS] Live room auto-transcription OFF")
        return {"ok": True, "enabled": self._live_captions_on}

    def _live_captions_worker(self) -> None:
        cid, q = self.subscribe_live_audio()
        seg = bytearray()
        speaking = False
        last_voice_ts = 0.0
        seg_start_ts = 0.0
        max_bytes = 16000 * 2 * 8  # cap utterance at 8s
        min_bytes = int(16000 * 2 * 0.55)
        try:
            while not self._stop.is_set() and not self._live_captions_stop.is_set():
                try:
                    chunk = q.get(timeout=0.35)
                except queue.Empty:
                    if speaking and (time.time() - last_voice_ts) >= 0.9:
                        self._flush_live_caption(bytes(seg))
                        seg.clear()
                        speaking = False
                    continue
                if not chunk:
                    continue
                # Skip while board TTS is speaking so we don't caption our own replies
                if self._board_state.get("mode") == 3:
                    continue
                rms = audio_codec_ul.pcm16_rms(chunk)
                floor = float(self._board_state.get("floor", 0.006) or 0.006)
                thresh = max(0.010, floor * 2.45)
                now = time.time()
                if rms >= thresh:
                    if not speaking:
                        speaking = True
                        seg_start_ts = now
                    last_voice_ts = now
                    seg.extend(chunk)
                elif speaking:
                    seg.extend(chunk)
                    if (now - last_voice_ts) >= 0.85:
                        if len(seg) >= min_bytes:
                            self._flush_live_caption(bytes(seg))
                        seg.clear()
                        speaking = False
                if speaking and (len(seg) >= max_bytes or (now - seg_start_ts) >= 8.0):
                    self._flush_live_caption(bytes(seg))
                    seg.clear()
                    speaking = False
        finally:
            self.unsubscribe_live_audio(cid)

    def _flush_live_caption(self, pcm: bytes) -> None:
        if len(pcm) < 16000:  # <0.5s
            return
        rms = audio_codec_ul.pcm16_rms(pcm)
        if rms < 0.006:
            return
        res = self.stt.transcribe_pcm16(pcm, sr=16000)
        text = (res.get("text") or "").strip()
        if not text or self._is_ambient_hallucination(text, rms, "vad"):
            return
        bm = self.audio_hub.save_bookmark(label=f"Heard: {text[:48]}", pcm_override=pcm)
        now = time.time()
        with self._state_lock:
            item = {
                "id": self._next_cap_id,
                "ts": round(now, 2),
                "time_str": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
                "text": text,
                "rms": round(rms, 4),
                "duration_s": round(len(pcm) / 32000.0, 1),
                "clip_id": bm["id"],
                "clip_url": bm["url"],
            }
            self._next_cap_id += 1
            self._live_captions.append(item)
            self._serial_log.append(f"[LIVE-CAP {item['time_str']}] {text[:110]}")

    def stream_intercom_audio(self, ulaw_b64: str, sr: int = 16000) -> Dict[str, Any]:
        """Play phone-captured voice directly through the LAFVIN ES8311 speaker (zero STT/TTS)."""
        try:
            ulaw_bytes = base64.b64decode(ulaw_b64)
        except Exception as e:
            return {"ok": False, "error": f"invalid base64 audio: {e}"}
        pcm = audio_codec_ul.ulaw_decode_to_pcm16(ulaw_bytes)
        if len(pcm) < 640:
            return {"ok": False, "error": "intercom clip too short"}
        if not self.connected():
            return {"ok": False, "error": "board serial offline"}

        # Soft peak normalization so quiet phone mics come out loud & clear on ES8311
        n_samp = len(pcm) // 2
        samples = list(struct.unpack(f"<{n_samp}h", pcm))
        peak = max((abs(s) for s in samples), default=1)
        if 80 < peak < 24000:
            gain = min(4.0, 24000.0 / float(peak))
            samples = [max(-32767, min(32767, int(s * gain))) for s in samples]
            pcm = struct.pack(f"<{n_samp}h", *samples)

        chunks = audio_codec_ul.pcm16_b64_chunks(pcm, chunk_samples=320)
        dur_s = round(len(pcm) / float(sr * 2), 2)
        self.audio_hub.record_dvr_only(pcm)
        with self._speak_lock:
            self._cancel_speak.clear()
            self.send_json({"spk_start": 1, "caption": "PHONE INTERCOM LIVE"})
            time.sleep(0.04)
            t0 = time.time()
            with self._write_lock:
                try:
                    for idx, (ns, b64) in enumerate(chunks):
                        if self._cancel_speak.is_set() or not self.connected():
                            break
                        line = (json.dumps({"p": b64, "n": ns}, separators=(",", ":")) + "\n").encode("utf-8")
                        self._ser.write(line)
                        target = t0 + (idx + 1) * 0.0175
                        rem = target - time.time()
                        if rem > 0.001:
                            time.sleep(rem)
                    self._ser.flush()
                except Exception as e:
                    return {"ok": False, "error": str(e)}
            if not self._cancel_speak.is_set():
                self.send_json({"spk_end": 1})
        with self._state_lock:
            self._serial_log.append(f"[INTERCOM] played {dur_s}s phone voice on board speaker")
        return {"ok": True, "duration_s": dur_s, "chunks": len(chunks)}

    # ------------------------------------------------------------ agents ----
    def _spawn_agent_job(self, agent: str, task: str) -> Dict[str, Any]:
        name = agent.lower().strip()
        if name not in zoth_agents.AGENTS:
            return {"ok": False, "error": f"unknown agent {name}"}
        try:
            job = zoth_agents.REG.start(name, task, {})
            self.send_json({"chip": f">{name.upper()} RUN 0S", "chip_col": "orange"})
            threading.Thread(target=self._watch_job, args=(job,), daemon=True).start()
            return {"ok": True, **job.info()}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _watch_job(self, job: Any) -> None:
        while job.state == "running":
            time.sleep(1.0)
        tail = job.tail(1)
        last = tail[0] if tail else job.state
        summary = f"{job.name} finished: {last[:90]}"
        self.send_json({
            "chip": f">{job.name.upper()} DONE",
            "chip_col": "green" if job.state == "done" else "red",
        })
        if self.connected():
            self.speak_text(summary, voice=self._voice_name)

    def _chip_loop(self) -> None:
        ticks = 0
        while not self._stop.is_set():
            time.sleep(2.0)
            ticks += 1
            if not self.connected():
                continue
            if ticks % 4 == 0 and not self._mic_active:
                self.send_json({"status": 1})
            if self._mirror_active_sent and not self.screen_hub.has_recent_viewer(grace_s=12.0):
                self._mirror_active_sent = False
                self.send_json({"mirror": 0})
                with self._state_lock:
                    self._board_state["mirror"] = False
            if ticks % 15 == 0 and not self._mic_active:
                self._sync_clock_to_board()
                self._sync_host_stats_to_board()
            jobs = zoth_agents.REG.all()
            if jobs:
                j = jobs[-1]
                st = j.state.upper()
                if j.state == "running":
                    chip = f">{j.name.upper()} RUN {int(j.elapsed())}S"
                    col = "orange"
                elif j.state == "done":
                    tail = (j.tail(1)[0][:10] if j.tail(1) else "OK").upper()
                    chip = f">{j.name.upper()} {tail}"
                    col = "green"
                else:
                    chip = f">{j.name.upper()} {st}"
                    col = "red"
            else:
                chip = self.brain.current_persona()["chip"]
                col = "cyan"
            if chip != self._last_chip_sent:
                self._last_chip_sent = chip
                with self._state_lock:
                    self._board_state["chip"] = chip
                self.send_json({"chip": chip, "chip_col": col})

    # ------------------------------------------------------------ snapshot --
    def snapshot(self) -> Dict[str, Any]:
        with self._state_lock:
            return {
                "connected": self.connected(),
                "port": getattr(self._ser, "port", None) if self._ser else None,
                "board": dict(self._board_state),
                "level": dict(self._live_level),
                "level_history": list(self._level_history),
                "audio_diag": dict(self._audio_diag),
                "recording": self._mic_active,
                "voice": self._voice_name,
                "voice_speed": self._voice_speed,
                "voice_mode": self._voice_mode,
                "persona": self.brain.persona,
                "personas": [
                    {
                        "id": voice_tools.PERSONAS[k]["id"],
                        "label": voice_tools.PERSONAS[k]["label"],
                        "voice": voice_tools.PERSONAS[k]["voice"],
                        "tube": voice_tools.PERSONAS[k]["tube"],
                    }
                    for k in voice_tools.PERSONA_ORDER
                ],
                "timers": self.brain.timers.list_active(),
                "memories": self.brain.memory.list_recent(20),
                "metrics": dict(self._last_metrics),
                "model": self.brain.model,
                "ollama_models": list_ollama_models(),
                "tts": self.tts.status(),
                "stt": self.stt.status(),
                "agents": [j.info() for j in zoth_agents.REG.all()[-8:]],
                "chat": self.brain.history(),
                "serial_log": list(self._serial_log)[-25:],
                "monitor": self.audio_hub.stats(),
                "screen": self.screen_hub.stats(),
                "live_captions_on": self._live_captions_on,
                "live_captions": list(reversed(self._live_captions)),
                "bookmarks": self.audio_hub.list_bookmarks(),
                "exports": self.exporter.snapshot(),
            }
