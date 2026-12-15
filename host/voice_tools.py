#!/usr/bin/env python3
"""voice_tools.py — Local personas, live timers, persistent voice memory, system stats & safe calc.

Powers ZOTH LATTICE v2.4 voice skills with 100% real local execution (zero mocks):
  - 5 AI personas (each with tuned voice-first prompt, Kokoro voice, & phosphor tube)
  - Background countdown timers synced to the ESP32-S3 320x240 TFT & speaker alarm
  - Persistent local Voice Memory Vault (~/.local/share/zoth-lattice/memory.json)
  - Persistent companion preferences (~/.local/share/zoth-lattice/prefs.json)
  - Live Linux CPU/RAM/disk/battery/temp telemetry
  - Safe AST-only math & unit conversions
"""
from __future__ import annotations

import ast
import json
import operator
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

DATA_DIR = Path(os.environ.get("ZOTH_DATA_DIR", os.path.expanduser("~/.local/share/zoth-lattice")))

# ------------------------------------------------------------------ Personas --
PERSONA_ORDER = ["zoth", "architect", "concierge", "coach", "brief"]

PERSONAS: Dict[str, Dict[str, Any]] = {
    "zoth": {
        "id": "zoth",
        "label": "ZOTH Core",
        "chip": ">ZOTH CORE",
        "voice": "af_heart",
        "speed": 1.06,
        "tube": "gold",
        "prompt": (
            "You are ZOTH, a compact desk-mounted ESP32-S3 hardware AI companion built by "
            "Neal Frazier (1nc0gn30 / NullAI). You speak out loud through a tiny speaker and "
            "display captions on a 320x240 screen. Answer in 1 to 2 crisp, natural spoken "
            "sentences (under 35 words unless asked for detail). Never use markdown, bullet "
            "lists, asterisks, code fences, or emojis. Be sharp, helpful, and grounded."
        ),
    },
    "architect": {
        "id": "architect",
        "label": "Code Architect",
        "chip": ">ARCHITECT",
        "voice": "am_fenrir",
        "speed": 1.08,
        "tube": "cyan",
        "prompt": (
            "You are ZOTH Architect, a senior embedded, Linux, and full-stack systems engineer "
            "running on Neal Frazier's ESP32-S3 bench shield. Give exact, high-signal technical "
            "answers in 1 to 2 tight spoken sentences (under 40 words). No markdown, no code "
            "fences, no filler."
        ),
    },
    "concierge": {
        "id": "concierge",
        "label": "GhostBox Concierge",
        "chip": ">CONCIERGE",
        "voice": "bf_emma",
        "speed": 1.04,
        "tube": "emerald",
        "prompt": (
            "You are GhostBox Concierge, a warm, witty tabletop studio & coffee-shop AI host "
            "built by Neal Frazier Tech in Virginia Beach. Welcome visitors, answer questions "
            "clearly, and keep every spoken reply warm and concise (1 to 2 sentences, under "
            "35 words, zero markdown)."
        ),
    },
    "coach": {
        "id": "coach",
        "label": "Focus Coach",
        "chip": ">COACH",
        "voice": "am_adam",
        "speed": 1.08,
        "tube": "amber",
        "prompt": (
            "You are ZOTH Focus Coach, a direct, no-fluff engineering accountability partner. "
            "Help Neal ship one clear next step at a time. Answer in 1 to 2 energetic, grounded "
            "spoken sentences (under 32 words). Never use markdown or emojis."
        ),
    },
    "brief": {
        "id": "brief",
        "label": "Tactical Brief",
        "chip": ">TAC BRIEF",
        "voice": "af_nova",
        "speed": 1.12,
        "tube": "neon",
        "prompt": (
            "You are ZOTH Tactical Brief. Answer every question in ONE ultra-crisp spoken "
            "sentence under 18 words. Pure signal, zero fluff, zero markdown."
        ),
    },
}


def get_persona(persona_id: str) -> Dict[str, Any]:
    key = (persona_id or "zoth").strip().lower()
    return PERSONAS.get(key, PERSONAS["zoth"])


def next_persona_id(current_id: str) -> str:
    key = (current_id or "zoth").strip().lower()
    if key not in PERSONA_ORDER:
        return PERSONA_ORDER[0]
    return PERSONA_ORDER[(PERSONA_ORDER.index(key) + 1) % len(PERSONA_ORDER)]


# --------------------------------------------------------------- Prefs Store --
class PrefsStore:
    def __init__(self, path: Optional[Path] = None):
        self.path = path or (DATA_DIR / "prefs.json")
        self._lock = threading.Lock()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            try:
                if self.path.is_file():
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
            return {}

    def save(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            cur: Dict[str, Any] = {}
            try:
                if self.path.is_file():
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        cur = raw
            except Exception:
                cur = {}
            cur.update(updates)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
            except OSError:
                pass
            return cur


# ------------------------------------------------------- Voice Memory Vault ---
class VoiceMemoryVault:
    def __init__(self, path: Optional[Path] = None):
        self.path = path or (DATA_DIR / "memory.json")
        self._lock = threading.Lock()
        self._items: List[Dict[str, Any]] = []
        self._next_id = 1
        self._load()

    def _load(self) -> None:
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._items = [x for x in data if isinstance(x, dict) and x.get("text")]
                    if self._items:
                        self._next_id = max(int(x.get("id", 0)) for x in self._items) + 1
        except Exception:
            self._items = []

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._items[-200:], indent=2), encoding="utf-8")
        except OSError:
            pass

    def add(self, text: str, tag: str = "voice") -> Dict[str, Any]:
        clean = " ".join((text or "").split()).strip()
        if not clean:
            raise ValueError("empty memory text")
        with self._lock:
            item = {
                "id": self._next_id,
                "ts": round(time.time(), 2),
                "tag": (tag or "voice")[:24],
                "text": clean[:320],
            }
            self._next_id += 1
            self._items.append(item)
            self._save_locked()
            return dict(item)

    def list_recent(self, limit: int = 25) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(x) for x in reversed(self._items[-limit:])]

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        q_tokens = [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) >= 2]
        with self._lock:
            if not q_tokens:
                return [dict(x) for x in reversed(self._items[-limit:])]
            scored: List[Tuple[int, float, Dict[str, Any]]] = []
            for it in self._items:
                low = it["text"].lower()
                hits = sum(1 for t in q_tokens if t in low)
                if hits > 0:
                    scored.append((hits, float(it.get("ts", 0)), it))
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            return [dict(x[2]) for x in scored[:limit]]

    def delete(self, item_id: int) -> bool:
        with self._lock:
            before = len(self._items)
            self._items = [x for x in self._items if int(x.get("id", -1)) != int(item_id)]
            if len(self._items) != before:
                self._save_locked()
                return True
            return False

    def forget_matching(self, query: str) -> int:
        matches = self.search(query, limit=3)
        removed = 0
        for m in matches:
            if self.delete(int(m["id"])):
                removed += 1
        return removed


# ------------------------------------------------------------ Live Timers -----
class TimerManager:
    def __init__(self, on_fire: Optional[Callable[[Dict[str, Any]], None]] = None):
        self._lock = threading.Lock()
        self._timers: Dict[int, Dict[str, Any]] = {}
        self._next_id = 1
        self._on_fire = on_fire
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def set_on_fire(self, cb: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._on_fire = cb

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="zoth-timers", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def add(self, seconds: int, label: str = "Timer") -> Dict[str, Any]:
        sec = max(1, min(86400, int(seconds)))
        now = time.time()
        clean_lbl = " ".join((label or "Timer").split()).strip()[:40] or "Timer"
        with self._lock:
            tid = self._next_id
            self._next_id += 1
            entry = {
                "id": tid,
                "label": clean_lbl,
                "duration_s": sec,
                "created_at": round(now, 2),
                "fire_at": now + sec,
            }
            self._timers[tid] = entry
            return self._fmt(entry, now)

    def cancel(self, timer_id: int) -> bool:
        with self._lock:
            return self._timers.pop(int(timer_id), None) is not None

    def cancel_all(self) -> int:
        with self._lock:
            n = len(self._timers)
            self._timers.clear()
            return n

    def list_active(self) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            rows = [self._fmt(t, now) for t in self._timers.values() if t["fire_at"] > now]
            rows.sort(key=lambda r: r["remaining_s"])
            return rows

    def nearest_remaining(self) -> Optional[Dict[str, Any]]:
        active = self.list_active()
        return active[0] if active else None

    @staticmethod
    def _fmt(entry: Dict[str, Any], now: float) -> Dict[str, Any]:
        rem = max(0, int(round(entry["fire_at"] - now)))
        return {
            "id": entry["id"],
            "label": entry["label"],
            "duration_s": entry["duration_s"],
            "remaining_s": rem,
        }

    def _loop(self) -> None:
        while not self._stop.wait(0.5):
            now = time.time()
            fired: List[Dict[str, Any]] = []
            with self._lock:
                due_ids = [tid for tid, t in self._timers.items() if t["fire_at"] <= now]
                for tid in due_ids:
                    fired.append(self._timers.pop(tid))
            for item in fired:
                if self._on_fire:
                    try:
                        self._on_fire(item)
                    except Exception:
                        pass


def format_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    hrs, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    parts: List[str] = []
    if hrs:
        parts.append(f"{hrs} hour{'s' if hrs != 1 else ''}")
    if mins:
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")
    if secs or not parts:
        parts.append(f"{secs} second{'s' if secs != 1 else ''}")
    return " and ".join(parts)


_WORD_NUMS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15,
    "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60,
}


def parse_duration_seconds(text: str) -> Optional[int]:
    """Parse spoken duration phrases like '2 minutes 30 seconds', 'five minutes', '45 sec'."""
    low = (text or "").lower()
    total = 0
    matched = False
    for m in re.finditer(
        r"\b(\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty-five|forty|sixty)\s*"
        r"(hours?|hrs?|hr|minutes?|mins?|min|seconds?|secs?|sec)\b",
        low,
    ):
        raw_num, unit = m.group(1), m.group(2)
        val = float(_WORD_NUMS[raw_num]) if raw_num in _WORD_NUMS else float(raw_num)
        if unit.startswith("h"):
            total += int(round(val * 3600))
        elif unit.startswith("m"):
            total += int(round(val * 60))
        else:
            total += int(round(val))
        matched = True
    return total if (matched and total > 0) else None


# --------------------------------------------------------- System Telemetry ---
def get_system_stats() -> Dict[str, Any]:
    """Read real local Linux CPU load, RAM, disk, temperature, and battery."""
    stats: Dict[str, Any] = {}
    try:
        load1, load5, _ = os.getloadavg()
        cpus = os.cpu_count() or 1
        stats["load_1m"] = round(load1, 2)
        stats["load_5m"] = round(load5, 2)
        stats["cpu_count"] = cpus
    except OSError:
        pass

    try:
        mem_info: Dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                k, _, rest = line.partition(":")
                if k in ("MemTotal", "MemAvailable"):
                    mem_info[k] = int(rest.strip().split()[0])
        if "MemTotal" in mem_info and "MemAvailable" in mem_info:
            tot_gb = mem_info["MemTotal"] / 1048576.0
            used_gb = (mem_info["MemTotal"] - mem_info["MemAvailable"]) / 1048576.0
            stats["ram_used_gb"] = round(used_gb, 1)
            stats["ram_total_gb"] = round(tot_gb, 1)
            stats["ram_pct"] = round(used_gb / max(0.1, tot_gb) * 100.0, 0)
    except OSError:
        pass

    try:
        du = shutil.disk_usage("/")
        stats["disk_free_gb"] = round(du.free / (1024 ** 3), 1)
        stats["disk_total_gb"] = round(du.total / (1024 ** 3), 1)
        stats["disk_pct"] = round(du.used / max(1, du.total) * 100.0, 0)
    except OSError:
        pass

    try:
        for bat in sorted(Path("/sys/class/power_supply").glob("BAT*")):
            cap = bat / "capacity"
            st = bat / "status"
            if cap.is_file():
                stats["battery_pct"] = int(cap.read_text().strip())
                stats["battery_status"] = st.read_text().strip() if st.is_file() else ""
                break
    except Exception:
        pass

    try:
        tz = Path("/sys/class/thermal/thermal_zone0/temp")
        if tz.is_file():
            raw = int(tz.read_text().strip())
            if raw > 1000:
                stats["cpu_temp_c"] = round(raw / 1000.0, 1)
    except Exception:
        pass

    parts = []
    if "load_1m" in stats:
        parts.append(f"CPU load is {stats['load_1m']} across {stats['cpu_count']} cores")
    if "ram_used_gb" in stats:
        parts.append(f"RAM is {stats['ram_used_gb']} of {stats['ram_total_gb']} gigabytes")
    if "disk_free_gb" in stats:
        parts.append(f"{stats['disk_free_gb']} gigabytes free on root disk")
    if "battery_pct" in stats:
        parts.append(f"battery at {stats['battery_pct']} percent")
    stats["summary"] = (", ".join(parts) + ".") if parts else "System telemetry is nominal."
    return stats


# ------------------------------------------------------------ Safe Calc -------
_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_eval_ast(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        left = _eval_ast(node.left)
        right = _eval_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 32:
            raise ValueError("exponent too large")
        return _SAFE_OPS[type(node.op)](left, right)
    raise ValueError("unsupported expression")


def try_quick_calc(text: str) -> Optional[str]:
    """Handle instant arithmetic & common unit conversions safely without LLM latency."""
    low = (text or "").strip().lower()

    # Temperature conversions
    m_fc = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:degrees?\s*)?(?:f|fahrenheit)\s+(?:to|in)\s+(?:c|celsius)\b", low)
    if m_fc:
        f = float(m_fc.group(1))
        c = (f - 32.0) * 5.0 / 9.0
        return f"{f:g} degrees Fahrenheit is {c:.1f} degrees Celsius."
    m_cf = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:degrees?\s*)?(?:c|celsius)\s+(?:to|in)\s+(?:f|fahrenheit)\b", low)
    if m_cf:
        c = float(m_cf.group(1))
        f = c * 9.0 / 5.0 + 32.0
        return f"{c:g} degrees Celsius is {f:.1f} degrees Fahrenheit."

    # Distance & mass conversions
    m_mk = re.search(r"(\d+(?:\.\d+)?)\s*miles?\s+(?:to|in)\s+(?:km|kilometers?)\b", low)
    if m_mk:
        v = float(m_mk.group(1))
        return f"{v:g} miles is {v * 1.60934:.2f} kilometers."
    m_km = re.search(r"(\d+(?:\.\d+)?)\s*(?:km|kilometers?)\s+(?:to|in)\s+miles?\b", low)
    if m_km:
        v = float(m_km.group(1))
        return f"{v:g} kilometers is {v / 1.60934:.2f} miles."

    # Spoken/typed arithmetic ("what is 47 times 19", "calculate 120 / 8")
    m_math = re.match(
        r"^(?:what(?:'s| is)|calculate|compute|solve)?\s*"
        r"(-?\d+(?:\.\d+)?\s*(?:plus|minus|times|multiplied by|divided by|over|[+\-*/x×])\s*-?\d+(?:\.\d+)?(?:\s*(?:plus|minus|times|divided by|[+\-*/x×])\s*-?\d+(?:\.\d+)?)*)\s*\??$",
        low,
    )
    if not m_math:
        return None
    expr = m_math.group(1)
    expr = re.sub(r"\bmultiplied by\b|\btimes\b|[x×]", "*", expr)
    expr = re.sub(r"\bdivided by\b|\bover\b", "/", expr)
    expr = re.sub(r"\bplus\b", "+", expr)
    expr = re.sub(r"\bminus\b", "-", expr)
    if not re.fullmatch(r"[\d\s.+\-*/()]+", expr):
        return None
    try:
        val = _eval_ast(ast.parse(expr, mode="eval"))
        if abs(val - round(val)) < 1e-9:
            return f"That equals {int(round(val)):,}."
        return f"That equals {val:,.3f}".rstrip("0").rstrip(".") + "."
    except Exception:
        return None
