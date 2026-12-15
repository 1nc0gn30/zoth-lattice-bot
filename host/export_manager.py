#!/usr/bin/env python3
"""export_manager.py — 1-click LAFVIN audio, TFT snapshot & bundle exporter (v4.0).

Archives audio bookmarks (.wav), rolling DVR clips (.wav), native 320x240 HD TFT
snapshots (.png), and full session bundles (.png + .wav + .json) to:
  - Optional external drive / archive mount (`ZOTH_PASSPORT_MOUNT` + `ZOTH_PASSPORT_SUBDIR`),
    automatically falling back to local `./exports/` when unset or unmounted.
  - Optional `rclone` cloud remote (`ZOTH_GDRIVE_DEST`, e.g. `gdrive:lafvin-recordings`),
    running as a non-blocking background copy when configured.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger("zoth_export")

DEFAULT_PASSPORT_MOUNT = ""
DEFAULT_PASSPORT_SUBDIR = "lafvin-recordings"
DEFAULT_GDRIVE_DEST = ""

VALID_KINDS = ("snapshot", "bookmark", "dvr", "bundle")
VALID_DESTS = ("passport", "gdrive", "both")

_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_slug(text: str, default: str = "clip") -> str:
    s = _SLUG_RE.sub("_", (text or "").strip()).strip("_")
    return (s[:28] or default).lower()


def _read_env_local(repo_root: str) -> Dict[str, str]:
    """Read optional git-ignored .env.local KEY=VALUE overrides without mutating os.environ."""
    env_path = os.path.join(repo_root, ".env.local")
    out: Dict[str, str] = {}
    if not os.path.isfile(env_path):
        return out
    try:
        with open(env_path, "r", encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    out[k] = v
    except OSError:
        pass
    return out


class ExportManager:
    """Thread-safe exporter for local/external drive archive + optional rclone cloud sync."""

    def __init__(
        self,
        passport_mount: Optional[str] = None,
        passport_subdir: Optional[str] = None,
        gdrive_dest: Optional[str] = None,
        fallback_dir: Optional[str] = None,
    ) -> None:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        local_env = _read_env_local(repo_root)

        def _cfg(*keys: str, default: str) -> str:
            for k in keys:
                val = os.environ.get(k)
                if val is not None and val.strip():
                    return val.strip()
            for k in keys:
                val = local_env.get(k)
                if val:
                    return val.strip()
            return default

        self.passport_mount = (
            passport_mount.strip()
            if passport_mount is not None
            else _cfg("ZOTH_EXPORT_MOUNT", "ZOTH_PASSPORT_MOUNT", default=DEFAULT_PASSPORT_MOUNT)
        )
        self.passport_subdir = (
            passport_subdir.strip()
            if passport_subdir is not None
            else _cfg("ZOTH_EXPORT_SUBDIR", "ZOTH_PASSPORT_SUBDIR", default=DEFAULT_PASSPORT_SUBDIR)
        )
        self.gdrive_dest = (
            gdrive_dest.strip()
            if gdrive_dest is not None
            else _cfg("ZOTH_RCLONE_DEST", "ZOTH_GDRIVE_DEST", default=DEFAULT_GDRIVE_DEST)
        )
        self.fallback_dir = fallback_dir or os.path.join(repo_root, "exports")

        self._lock = threading.Lock()
        self._jobs: deque[Dict[str, Any]] = deque(maxlen=24)
        self._next_id = 1
        self._rclone_checked_ts = 0.0
        self._rclone_bin: Optional[str] = None
        self._rclone_remote_ok = False
        self._rclone_remote_name = (self.gdrive_dest.split(":", 1)[0] + ":") if ":" in self.gdrive_dest else ""

    @property
    def passport_dir(self) -> str:
        if not self.passport_mount:
            return self.fallback_dir
        return os.path.join(self.passport_mount, self.passport_subdir)

    def _check_rclone(self, force: bool = False) -> tuple[bool, Optional[str]]:
        now = time.time()
        if not force and (now - self._rclone_checked_ts) < 60.0:
            return self._rclone_remote_ok, self._rclone_bin
        rbin = shutil.which("rclone")
        ok = False
        if rbin and self._rclone_remote_name:
            try:
                res = subprocess.run(
                    [rbin, "listremotes"],
                    capture_output=True,
                    text=True,
                    timeout=4,
                    check=False,
                )
                remotes = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
                ok = self._rclone_remote_name in remotes
            except Exception:
                ok = False
        self._rclone_bin = rbin
        self._rclone_remote_ok = ok
        self._rclone_checked_ts = now
        return ok, rbin

    def storage_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        mounted = bool(self.passport_mount) and os.path.isdir(self.passport_mount) and os.access(self.passport_mount, os.W_OK)
        free_gb = 0.0
        total_gb = 0.0
        file_count = 0
        if mounted:
            try:
                du = shutil.disk_usage(self.passport_mount)
                free_gb = round(du.free / (1024 ** 3), 1)
                total_gb = round(du.total / (1024 ** 3), 1)
            except OSError:
                pass
            if os.path.isdir(self.passport_dir):
                try:
                    file_count = sum(1 for n in os.listdir(self.passport_dir) if not n.startswith("."))
                except OSError:
                    pass
        rclone_ok, rclone_bin = self._check_rclone(force=force_refresh)
        return {
            "passport_mounted": mounted,
            "passport_mount": self.passport_mount,
            "passport_dir": self.passport_dir,
            "passport_free_gb": free_gb,
            "passport_total_gb": total_gb,
            "passport_files": file_count,
            "gdrive_ready": rclone_ok,
            "gdrive_dest": self.gdrive_dest,
            "rclone_remote": self._rclone_remote_name,
            "rclone_available": bool(rclone_bin),
        }

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(j) for j in reversed(self._jobs)]

    def snapshot(self) -> Dict[str, Any]:
        return {
            "storage": self.storage_status(force_refresh=False),
            "jobs": self.list_jobs(),
        }

    def _resolve_target_dir(self, want_passport: bool) -> tuple[str, bool, bool]:
        """Return (local_dir, is_external_mount, used_fallback)."""
        if want_passport and self.passport_mount and os.path.isdir(self.passport_mount) and os.access(self.passport_mount, os.W_OK):
            os.makedirs(self.passport_dir, exist_ok=True)
            return self.passport_dir, True, False
        os.makedirs(self.fallback_dir, exist_ok=True)
        return self.fallback_dir, False, want_passport

    def export_item(
        self,
        *,
        kind: str,
        dest: str = "both",
        bridge: Any,
        bookmark_id: Optional[int] = None,
        seconds: int = 30,
        label: str = "",
    ) -> Dict[str, Any]:
        k = (kind or "").strip().lower()
        d = (dest or "both").strip().lower()
        if k not in VALID_KINDS:
            return {"ok": False, "error": f"Invalid export kind: {k}"}
        if d not in VALID_DESTS:
            return {"ok": False, "error": f"Invalid export destination: {d}"}

        want_passport = d in ("passport", "both")
        want_gdrive = d in ("gdrive", "both")
        local_dir, on_passport, used_fallback = self._resolve_target_dir(want_passport)

        now = time.time()
        stamp = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
        slug = _safe_slug(label, default=k)
        written_paths: List[str] = []
        total_bytes = 0

        # 1) Gather TFT Snapshot PNG if requested
        if k in ("snapshot", "bundle"):
            bridge.ensure_mirror_active()
            png, seq, ts = bridge.screen_hub.latest()
            if bridge.connected() and (png is None or (now - ts) > 1.5):
                bridge.send_json({"snap": 1})
                png2, _ = bridge.screen_hub.wait_next(seq, timeout=1.4)
                if png2 is not None:
                    png = png2
            if png is None:
                if k == "snapshot":
                    return {"ok": False, "error": "No TFT frame captured yet"}
            else:
                png_name = f"zoth_{k}_{stamp}_{slug}.png"
                png_path = os.path.join(local_dir, png_name)
                with open(png_path, "wb") as f:
                    f.write(png)
                written_paths.append(png_path)
                total_bytes += len(png)

        # 2) Gather Audio WAV if requested
        if k in ("bookmark", "dvr", "bundle"):
            wav_bytes: Optional[bytes] = None
            if k == "bookmark" and bookmark_id is not None:
                wav_bytes = bridge.audio_hub.get_bookmark_wav(int(bookmark_id))
                if wav_bytes is None:
                    return {"ok": False, "error": f"Bookmark #{bookmark_id} not found"}
            else:
                sec = max(2, min(45, int(seconds)))
                wav_bytes = bridge.audio_hub.get_clip_wav(seconds=sec)
            wav_name = f"zoth_{k}_{stamp}_{slug}.wav"
            wav_path = os.path.join(local_dir, wav_name)
            with open(wav_path, "wb") as f:
                f.write(wav_bytes)
            written_paths.append(wav_path)
            total_bytes += len(wav_bytes)

        # 3) Write structured telemetry / caption sidecar JSON
        snap = bridge.snapshot()
        meta_obj = {
            "exported_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "kind": k,
            "label": label or k,
            "files": [os.path.basename(p) for p in written_paths],
            "board": snap.get("board", {}),
            "monitor": snap.get("monitor", {}),
            "live_captions": snap.get("live_captions", [])[:15],
            "chat_tail": snap.get("chat", [])[-8:],
        }
        meta_name = f"zoth_{k}_{stamp}_{slug}.json"
        meta_path = os.path.join(local_dir, meta_name)
        meta_bytes = (json.dumps(meta_obj, indent=2) + "\n").encode("utf-8")
        with open(meta_path, "wb") as f:
            f.write(meta_bytes)
        written_paths.append(meta_path)
        total_bytes += len(meta_bytes)

        rclone_ok, rclone_bin = self._check_rclone(force=False)
        gdrive_state = "skipped"
        gdrive_err = ""
        if want_gdrive:
            if rclone_ok and rclone_bin:
                gdrive_state = "uploading"
            else:
                gdrive_state = "unavailable"
                gdrive_err = (
                    f"rclone remote {self._rclone_remote_name} not configured"
                    if self._rclone_remote_name
                    else "set ZOTH_GDRIVE_DEST (rclone remote) to enable cloud sync"
                )

        with self._lock:
            jid = self._next_id
            self._next_id += 1
            job: Dict[str, Any] = {
                "id": jid,
                "ts": round(now, 2),
                "time_str": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
                "kind": k,
                "dest": d,
                "label": (label or k.title())[:60],
                "files": [os.path.basename(p) for p in written_paths],
                "local_dir": local_dir,
                "passport_ok": on_passport,
                "fallback": used_fallback,
                "gdrive_dest": self.gdrive_dest if want_gdrive else "",
                "gdrive_state": gdrive_state,
                "gdrive_error": gdrive_err,
                "bytes": total_bytes,
            }
            self._jobs.append(job)

        bridge_log = getattr(bridge, "_serial_log", None)
        if bridge_log is not None:
            where = "Passport" if on_passport else "Local"
            bridge_log.append(
                f"[EXPORT #{jid}] {k} -> {where} ({len(written_paths)} files, {round(total_bytes/1024, 1)} KB)"
            )

        if want_gdrive and rclone_ok and rclone_bin:
            threading.Thread(
                target=self._upload_worker,
                args=(jid, list(written_paths), rclone_bin, d == "gdrive", bridge_log),
                name=f"zoth-rclone-{jid}",
                daemon=True,
            ).start()

        return {"ok": True, "job": dict(job), "storage": self.storage_status(force_refresh=False)}

    def _upload_worker(
        self,
        jid: int,
        paths: List[str],
        rclone_bin: str,
        cleanup_local: bool,
        bridge_log: Any,
    ) -> None:
        err_msg = ""
        if paths:
            src_dir = os.path.dirname(paths[0])
            names = "\n".join(os.path.basename(p) for p in paths) + "\n"
            try:
                res = subprocess.run(
                    [
                        rclone_bin,
                        "copy",
                        "--retries", "2",
                        "--low-level-retries", "3",
                        "--contimeout", "10s",
                        "--timeout", "30s",
                        "--files-from-raw", "-",
                        src_dir,
                        self.gdrive_dest,
                    ],
                    input=names,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                if res.returncode != 0:
                    err_msg = (res.stderr or res.stdout or f"rclone exit {res.returncode}").strip()[:180]
            except Exception as e:
                err_msg = str(e)[:180]

        if cleanup_local and not err_msg:
            for p in paths:
                try:
                    os.remove(p)
                except OSError:
                    pass

        with self._lock:
            for j in self._jobs:
                if j["id"] == jid:
                    j["gdrive_state"] = "error" if err_msg else "done"
                    j["gdrive_error"] = err_msg
                    break

        if bridge_log is not None:
            if err_msg:
                bridge_log.append(f"[GDRIVE #{jid}] upload error: {err_msg}")
            else:
                bridge_log.append(f"[GDRIVE #{jid}] synced {len(paths)} files -> {self.gdrive_dest}")
