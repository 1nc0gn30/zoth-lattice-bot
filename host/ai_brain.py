#!/usr/bin/env python3
"""ai_brain.py — Local AI conversational router + hardware intent & tool dispatcher (v2.4).

Routes spoken or typed user prompts for the LAFVIN ESP32-S3 ZOTH Lattice Bot:
  1. Direct hardware/UI intents (field/ramp/tube/sobel/react/pause/volume/
     hands-free VAD/RF survey scan/persona switch).
  2. Real local voice tools (countdown timers, persistent Voice Memory Vault,
     live Linux CPU/RAM/disk/battery telemetry, safe AST math & unit conversions,
     system clock/date).
  3. Explicit agent delegation ("ask hermes ...", "spawn agy ...") -> runs
     the workstation CLI agent via zoth_agents.Registry.
  4. General conversation -> local Ollama (/api/chat) with persona system prompt,
     rolling history, cooperative barge-in cancellation, and sentence-by-sentence
     streaming into Kokoro neural TTS.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

try:
    from host import voice_intent, voice_tools
except ImportError:
    import voice_intent  # type: ignore
    import voice_tools  # type: ignore

OLLAMA_URL = os.environ.get("ZOTH_OLLAMA_URL", "http://127.0.0.1:11434")
DEFAULT_MODEL = os.environ.get("ZOTH_BOT_MODEL", "zoth-fast:latest")
SYSTEM_PROMPT = voice_tools.PERSONAS["zoth"]["prompt"]

# Extended hardware voice commands beyond visual face intents
_VOL_SET_RE = re.compile(r"\b(?:volume|vol)\s*(?:to|at)?\s*(\d{1,3})\b", re.I)
_VOL_UP_RE = re.compile(r"\b(louder|volume up|turn it up|speak up)\b", re.I)
_VOL_DN_RE = re.compile(r"\b(quieter|volume down|turn it down|softer)\b", re.I)
_SCAN_WIFI_RE = re.compile(r"\b(scan\s+wi-?fi|wifi\s+scan|check\s+wi-?fi|rf\s+scan)\b", re.I)
_SCAN_BLE_RE = re.compile(r"\b(scan\s+(?:ble|bluetooth)|bluetooth\s+scan)\b", re.I)
_VAD_ON_RE = re.compile(r"\b(hands[\s-]*free\s+on|auto\s+listen\s+on|enable\s+hands[\s-]*free)\b", re.I)
_VAD_OFF_RE = re.compile(r"\b(hands[\s-]*free\s+off|auto\s+listen\s+off|disable\s+hands[\s-]*free)\b", re.I)
_SPAWN_RE = re.compile(r"\b(?:spawn|ask|tell|run)\s+(hermes|agy)\b[\s:,-]*(.+)", re.I)
_CLEAR_RE = re.compile(r"\b(clear\s+(?:screen|caption|display|chat))\b", re.I)
_TIME_RE = re.compile(r"\b(what(?:'s| is)\s+the\s+time|what\s+time\s+is\s+it|current\s+time)\b", re.I)
_DATE_RE = re.compile(r"\b(what(?:'s| is)\s+(?:today'?s\s+date|the\s+date)|what\s+day\s+is\s+it)\b", re.I)
_STOP_RE = re.compile(r"^\s*(?:stop|quiet|be quiet|silence|shut up|cancel)\b", re.I)

# v2.4 Local tool patterns (personas, timers, memory vault, system telemetry)
_PERSONA_RE = re.compile(
    r"\b(?:switch\s+(?:persona|mode)\s+to|persona|mode|be\s+my|act\s+as)\s+(?:the\s+)?(zoth|core|architect|concierge|ghostbox|coach|focus|brief|tactical)\b"
    r"|\b(architect|concierge|ghostbox|coach|brief)\s+mode\b",
    re.I,
)
_PERSONA_ALIAS = {
    "zoth": "zoth",
    "core": "zoth",
    "architect": "architect",
    "concierge": "concierge",
    "ghostbox": "concierge",
    "coach": "coach",
    "focus": "coach",
    "brief": "brief",
    "tactical": "brief",
}
_TIMER_SET_RE = re.compile(r"\b(?:set|start|create)\s+(?:a\s+)?(?:timer|countdown|alarm)\b|\btimer\s+for\b", re.I)
_TIMER_CHECK_RE = re.compile(r"\b(how\s+much\s+time\s+(?:is\s+)?left|check\s+(?:my\s+)?timers?|active\s+timers?|timer\s+status)\b", re.I)
_TIMER_CANCEL_RE = re.compile(r"\b(cancel|stop|clear|delete)\s+(?:all\s+|the\s+|my\s+)?timers?\b", re.I)
_REMEMBER_RE = re.compile(r"^\s*(?:please\s+)?(?:remember\s+(?:that\s+)?|save\s+(?:a\s+)?note(?:\s+that)?\s+|note\s+that\s+)(.+)", re.I)
_RECALL_RE = re.compile(
    r"\b(?:what\s+do\s+you\s+remember(?:\s+about)?|recall(?:\s+notes?\s+about|\s+about)?|check\s+(?:my\s+)?(?:notes|memory|memories)|list\s+(?:my\s+)?(?:notes|memories))\b[\s:,-]*(.*)",
    re.I,
)
_FORGET_RE = re.compile(r"^\s*(?:please\s+)?forget\s+(?:about\s+|the\s+note\s+about\s+)?(.+)", re.I)
_SYSSTATS_RE = re.compile(
    r"\b(system\s+stats?|system\s+status|cpu\s+(?:and\s+ram|load|usage|temp)|ram\s+usage|memory\s+usage|disk\s+space|battery\s+(?:level|status)|how(?:'s| is)\s+(?:my|the)\s+(?:system|laptop|machine|cpu|battery))\b",
    re.I,
)


def clean_for_speech(text: str) -> str:
    """Strip think tags / markdown / control noise so TTS sounds clean and natural."""
    s = re.sub(r"<think>.*?</think>", " ", text, flags=re.S | re.I)
    s = re.sub(r"```.*?```", " ", s, flags=re.S)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"[*_~#>]+", " ", s)
    s = re.sub(r"\s+([.,!?;:])", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def list_ollama_models(base_url: str = OLLAMA_URL, timeout: float = 2.5) -> List[str]:
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/api/tags", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


class ZothBrain:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        ollama_url: str = OLLAMA_URL,
        max_turns: int = 8,
        persona: str = "zoth",
        memory: Optional[voice_tools.VoiceMemoryVault] = None,
        timers: Optional[voice_tools.TimerManager] = None,
    ):
        self.model = model
        self.ollama_url = ollama_url.rstrip("/")
        self.persona = voice_tools.get_persona(persona)["id"]
        self.memory = memory or voice_tools.VoiceMemoryVault()
        self.timers = timers or voice_tools.TimerManager()
        self._lock = threading.Lock()
        self._history: deque[Dict[str, str]] = deque(maxlen=max_turns * 2)
        self._chat_log: deque[Dict[str, Any]] = deque(maxlen=80)
        self._current_vol = 75

    def set_persona(self, persona_id: str) -> Dict[str, Any]:
        p = voice_tools.get_persona(persona_id)
        with self._lock:
            self.persona = p["id"]
        return p

    def current_persona(self) -> Dict[str, Any]:
        with self._lock:
            return voice_tools.get_persona(self.persona)

    def history(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._chat_log)

    def clear_history(self) -> None:
        with self._lock:
            self._history.clear()
            self._chat_log.clear()

    def _record(self, role: str, text: str, meta: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self._chat_log.append({
                "ts": round(time.time(), 2),
                "role": role,
                "text": text,
                "meta": meta or {},
            })

    def _emit_instant(
        self,
        reply: str,
        route: str,
        *,
        actions: Optional[List[Dict[str, Any]]] = None,
        extra_meta: Optional[Dict[str, Any]] = None,
        on_sentence: Optional[Callable[[str, int], None]] = None,
    ) -> Dict[str, Any]:
        meta = {"route": route, "persona": self.persona}
        if actions:
            meta["actions"] = actions
        if extra_meta:
            meta.update(extra_meta)
        self._record("assistant", reply, meta)
        if on_sentence and reply:
            on_sentence(reply, 0)
        out: Dict[str, Any] = {
            "ok": True,
            "route": route,
            "persona": self.persona,
            "reply": reply,
            "actions": actions or [],
            "streamed": bool(on_sentence and reply),
        }
        if extra_meta:
            out.update(extra_meta)
        return out

    def process(
        self,
        prompt: str,
        *,
        model: Optional[str] = None,
        source: str = "web",
        on_board_cmd: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_spawn_agent: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        on_persona_change: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_sentence: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Process a user utterance or typed prompt -> actions + spoken reply."""
        text = (prompt or "").strip()
        if not text:
            return {"ok": False, "error": "empty prompt", "reply": "", "actions": []}

        self._record("user", text, {"source": source, "persona": self.persona})
        actions: List[Dict[str, Any]] = []

        # 0. Instant stop/cancel
        if _STOP_RE.search(text) and not _TIMER_CANCEL_RE.search(text):
            if on_board_cmd:
                on_board_cmd({"clear": 1})
            self._record("assistant", "Stopped.", {"route": "intent"})
            return {"ok": True, "route": "intent", "reply": "", "actions": [{"clear": 1}]}

        # 0a. Explicit agent delegation ("ask hermes ..." / "spawn agy ...") always wins first
        m_spawn = _SPAWN_RE.search(text)
        if m_spawn and on_spawn_agent:
            agent = m_spawn.group(1).lower()
            task = m_spawn.group(2).strip()
            if task:
                info = on_spawn_agent(agent, task)
                actions.append({"spawn": agent, "task": task, "job": info})
                reply = f"Dispatched {agent} on that task now."
                return self._emit_instant(
                    reply, "agent", actions=actions, extra_meta={"agent": agent}, on_sentence=on_sentence
                )

        # 0b. Clock & Date
        if _TIME_RE.search(text):
            now = datetime.now()
            reply = f"It is {now.strftime('%I:%M %p').lstrip('0')} on {now.strftime('%A, %B')} {now.day}."
            return self._emit_instant(reply, "clock", on_sentence=on_sentence)

        if _DATE_RE.search(text):
            now = datetime.now()
            reply = f"Today is {now.strftime('%A, %B')} {now.day}, {now.year}."
            return self._emit_instant(reply, "clock", on_sentence=on_sentence)

        # 0c. Persona switch via voice ("switch persona to architect", "concierge mode")
        m_per = _PERSONA_RE.search(text)
        if m_per:
            raw_p = (m_per.group(1) or m_per.group(2) or "").lower()
            pid = _PERSONA_ALIAS.get(raw_p)
            if pid:
                p = self.set_persona(pid)
                if on_persona_change:
                    on_persona_change(p)
                elif on_board_cmd:
                    on_board_cmd({"tube": p["tube"], "sfx": "persona"})
                reply = f"Switched to {p['label']} mode."
                return self._emit_instant(
                    reply,
                    "persona",
                    actions=[{"persona": p["id"], "tube": p["tube"], "voice": p["voice"]}],
                    on_sentence=on_sentence,
                )

        # 0d. Live Countdown Timers
        if _TIMER_CANCEL_RE.search(text):
            n = self.timers.cancel_all()
            if on_board_cmd:
                on_board_cmd({"timer_s": 0})
            reply = f"Cancelled {n} active timer{'s' if n != 1 else ''}." if n else "No active timers to cancel."
            return self._emit_instant(reply, "timer", actions=[{"timer_s": 0}], on_sentence=on_sentence)

        if _TIMER_CHECK_RE.search(text):
            active = self.timers.list_active()
            if not active:
                return self._emit_instant("You have no active timers running.", "timer", on_sentence=on_sentence)
            first = active[0]
            reply = f"{first['label']} has {voice_tools.format_duration(first['remaining_s'])} remaining."
            if len(active) > 1:
                reply += f" You have {len(active)} timers running."
            return self._emit_instant(reply, "timer", on_sentence=on_sentence)

        if _TIMER_SET_RE.search(text):
            dur = voice_tools.parse_duration_seconds(text)
            if dur:
                m_lbl = re.search(r"\b(?:for|called|named)\s+(?!\d|a\b|an\b|one\b|two\b|three\b|four\b|five\b|ten\b|fifteen\b|twenty\b|thirty\b)([a-z0-9][a-z0-9 '\-]{1,28})$", text, re.I)
                label = m_lbl.group(1).strip().title() if m_lbl else "Timer"
                item = self.timers.add(dur, label=label)
                nearest = self.timers.nearest_remaining()
                if on_board_cmd and nearest:
                    on_board_cmd({"timer_s": nearest["remaining_s"], "sfx": "coin"})
                reply = f"Set {label} timer for {voice_tools.format_duration(dur)}."
                return self._emit_instant(
                    reply,
                    "timer",
                    actions=[{"timer": item}],
                    on_sentence=on_sentence,
                )

        # 0e. Persistent Voice Memory Vault
        m_rem = _REMEMBER_RE.match(text)
        if m_rem:
            note = m_rem.group(1).strip()
            if note:
                saved = self.memory.add(note, tag=source)
                if on_board_cmd:
                    on_board_cmd({"sfx": "coin"})
                reply = f"Saved to memory: {saved['text']}."
                return self._emit_instant(reply, "memory", actions=[{"memory_saved": saved}], on_sentence=on_sentence)

        m_fgt = _FORGET_RE.match(text)
        if m_fgt:
            q = m_fgt.group(1).strip()
            removed = self.memory.forget_matching(q)
            reply = f"Forgot {removed} matching note{'s' if removed != 1 else ''}." if removed else "No matching memory found."
            return self._emit_instant(reply, "memory", on_sentence=on_sentence)

        m_rec = _RECALL_RE.search(text)
        if m_rec:
            q = (m_rec.group(1) or "").strip()
            hits = self.memory.search(q, limit=3)
            if not hits:
                reply = f"I don't have any saved notes about {q}." if q else "Your voice memory vault is empty."
            elif len(hits) == 1:
                reply = f"You asked me to remember: {hits[0]['text']}."
            else:
                joined = "; ".join(h["text"] for h in hits[:2])
                reply = f"Found {len(hits)} notes. Top notes: {joined}."
            return self._emit_instant(reply, "memory", on_sentence=on_sentence)

        # 0f. Live Workstation System Stats
        if _SYSSTATS_RE.search(text):
            st = voice_tools.get_system_stats()
            return self._emit_instant(st["summary"], "system", extra_meta={"system": st}, on_sentence=on_sentence)

        # 0g. Safe Instant Math & Unit Conversions
        calc_reply = voice_tools.try_quick_calc(text)
        if calc_reply:
            return self._emit_instant(calc_reply, "calc", on_sentence=on_sentence)

        # 2. Direct hardware & visual commands
        hw_cmds: List[Dict[str, Any]] = []
        hw_notes: List[str] = []

        if _CLEAR_RE.search(text):
            hw_cmds.append({"clear": 1})
            hw_notes.append("Screen cleared.")

        m_vol = _VOL_SET_RE.search(text)
        if m_vol:
            v = max(0, min(100, int(m_vol.group(1))))
            self._current_vol = v
            hw_cmds.append({"vol": v})
            hw_notes.append(f"Volume set to {v} percent.")
        elif _VOL_UP_RE.search(text):
            self._current_vol = min(100, self._current_vol + 15)
            hw_cmds.append({"vol": self._current_vol})
            hw_notes.append(f"Volume up to {self._current_vol} percent.")
        elif _VOL_DN_RE.search(text):
            self._current_vol = max(10, self._current_vol - 15)
            hw_cmds.append({"vol": self._current_vol})
            hw_notes.append(f"Volume down to {self._current_vol} percent.")

        if _VAD_ON_RE.search(text):
            hw_cmds.append({"vad": 1})
            hw_notes.append("Hands-free voice mode enabled.")
        elif _VAD_OFF_RE.search(text):
            hw_cmds.append({"vad": 0})
            hw_notes.append("Hands-free voice mode disabled.")

        if _SCAN_WIFI_RE.search(text):
            hw_cmds.append({"scan": "wifi"})
            hw_notes.append("Starting passive Wi-Fi RF survey.")
        elif _SCAN_BLE_RE.search(text):
            hw_cmds.append({"scan": "ble"})
            hw_notes.append("Starting passive Bluetooth survey.")

        is_question = bool(re.match(r"^(what|who|why|how|when|where|explain|tell me about)\b", text.lower()))
        face_intents = [] if is_question else voice_intent.parse_intents(text)
        if face_intents:
            cmd: Dict[str, Any] = {}
            parts = []
            for it in face_intents:
                p, val = it["param"], it["value"]
                cmd[p] = int(val) if p in ("sobel", "react", "paused") else val
                parts.append(f"{p} {val}")
            hw_cmds.append(cmd)
            hw_notes.append("Switched to " + ", ".join(parts) + ".")

        if hw_cmds:
            for c in hw_cmds:
                actions.append(c)
                if on_board_cmd:
                    on_board_cmd(c)
            reply = " ".join(hw_notes)
            return self._emit_instant(reply, "intent", actions=actions, on_sentence=on_sentence)

        # 3. Conversational Ollama chat (persona prompt + relevant voice memory hints + streaming)
        use_model = model or self.model
        if on_sentence is not None:
            reply, err, emitted = self._ask_ollama_stream(text, use_model, on_sentence, cancel_event=cancel_event)
        else:
            reply, err = self._ask_ollama(text, use_model)
            emitted = 0

        if err == "cancelled":
            self._record("assistant", "(interrupted)", {"route": "barge_in", "persona": self.persona})
            return {"ok": True, "route": "barge_in", "reply": "", "actions": [], "streamed": emitted > 0, "cancelled": True}

        if err:
            fallback = "Local brain is unavailable right now, check Ollama."
            self._record("assistant", fallback, {"route": "error", "error": err})
            if on_sentence and emitted == 0 and not (cancel_event and cancel_event.is_set()):
                on_sentence(fallback, 0)
            return {"ok": False, "route": "error", "error": err, "reply": fallback, "actions": [], "streamed": emitted > 0}

        spoken = clean_for_speech(reply)
        self._record("assistant", spoken, {"route": "ollama", "model": use_model, "persona": self.persona})
        return {"ok": True, "route": "ollama", "model": use_model, "persona": self.persona, "reply": spoken, "actions": [], "streamed": emitted > 0}

    def _build_messages(self, user_text: str) -> List[Dict[str, str]]:
        p = self.current_persona()
        sys_prompt = p["prompt"]
        # Attach up to 2 directly relevant local memory notes when matching keywords exist
        rel_mem = self.memory.search(user_text, limit=2)
        if rel_mem:
            notes_txt = " | ".join(m["text"] for m in rel_mem)
            sys_prompt += f" User's saved desk notes (use only if relevant): {notes_txt}"
        with self._lock:
            msgs = [{"role": "system", "content": sys_prompt}]
            msgs.extend(self._history)
            msgs.append({"role": "user", "content": user_text})
            return msgs

    def _ask_ollama_stream(
        self,
        user_text: str,
        model: str,
        on_sentence: Callable[[str, int], None],
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[str, Optional[str], int]:
        """Stream Ollama /api/chat and emit clean sentences as soon as each completes."""
        msgs = self._build_messages(user_text)
        payload = json.dumps({
            "model": model,
            "messages": msgs,
            "stream": True,
            "options": {
                "temperature": 0.65,
                "num_predict": 120,
            },
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.ollama_url}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        full_parts: List[str] = []
        pending = ""
        in_think = False
        emitted = 0
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                for raw_line in r:
                    if cancel_event and cancel_event.is_set():
                        return "", "cancelled", emitted
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    tok = ((chunk.get("message") or {}).get("content") or "")
                    if tok:
                        full_parts.append(tok)
                        pending += tok
                        if "<think>" in pending.lower():
                            in_think = True
                        if in_think:
                            m_end = re.search(r"</think>", pending, re.I)
                            if m_end:
                                pending = pending[m_end.end():]
                                in_think = False
                            else:
                                continue
                        while True:
                            m = re.search(r"^(.{14,}?[.!?])(?:\s+|$)", pending, re.S)
                            if not m:
                                break
                            sent = clean_for_speech(m.group(1))
                            pending = pending[m.end():]
                            if sent:
                                if cancel_event and cancel_event.is_set():
                                    return "", "cancelled", emitted
                                on_sentence(sent, emitted)
                                emitted += 1
                    if chunk.get("done"):
                        break
            if cancel_event and cancel_event.is_set():
                return "", "cancelled", emitted
            tail = clean_for_speech(pending)
            if tail and not in_think:
                on_sentence(tail, emitted)
                emitted += 1
            content = "".join(full_parts).strip()
            if not content:
                return "", "empty response from Ollama", emitted
            with self._lock:
                self._history.append({"role": "user", "content": user_text})
                self._history.append({"role": "assistant", "content": content})
            return content, None, emitted
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            return "", str(e), emitted

    def _ask_ollama(self, user_text: str, model: str) -> tuple[str, Optional[str]]:
        msgs = self._build_messages(user_text)
        payload = json.dumps({
            "model": model,
            "messages": msgs,
            "stream": False,
            "options": {
                "temperature": 0.65,
                "num_predict": 120,
            },
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.ollama_url}/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            content = ((data.get("message") or {}).get("content") or "").strip()
            if not content:
                return "", "empty response from Ollama"
            with self._lock:
                self._history.append({"role": "user", "content": user_text})
                self._history.append({"role": "assistant", "content": content})
            return content, None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            return "", str(e)
