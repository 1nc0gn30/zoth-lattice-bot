"""telemetry.py — laptop → ESP32 lattice mirror.

Samples live laptop state and composes a short (panel-width-safe) caption
line that the Zoth OS board renders in its existing caption chrome via the
NDJSON ``{"say": ...}`` channel. No firmware change needed.

Sources (all optional; missing tools degrade gracefully):
  - active window title : wmctrl/xdotool
  - CPU %               : psutil
  - RAM %               : psutil
"""

from __future__ import annotations

import shutil
import subprocess

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False


def _active_window() -> str:
    """Best-effort title of the focused window."""
    # xdotool is cleaner for the active window; fall back to wmctrl.
    if shutil.which("xdotool"):
        try:
            out = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True, text=True, timeout=1.5,
            ).stdout.strip()
            if out:
                return out
        except (subprocess.SubprocessError, FileNotFoundError, OSError):
            pass
    if shutil.which("wmctrl"):
        try:
            out = subprocess.run(
                ["wmctrl", "-l"], capture_output=True, text=True, timeout=1.5,
            ).stdout.strip()
            # wmctrl marks the active window with a leading '*'
            for line in (out.splitlines() if out else []):
                if line.startswith("*"):
                    parts = line.split(None, 3)
                    return parts[3] if len(parts) > 3 else parts[-1]
        except (subprocess.SubprocessError, FileNotFoundError, OSError):
            pass
    return ""


def sample(max_len: int = 64) -> str:
    """Return a single caption line mirroring laptop state, or '' if empty."""
    chunks: list[str] = []

    win = _active_window().strip()
    if win:
        # Trim titles to the left keeps the WINDOW part readable on the panel.
        win = win if len(win) <= 40 else "…" + win[-(40 - 1):]
        chunks.append(f"Win: {win}")

    if HAS_PSUTIL:
        try:
            cpu = psutil.cpu_percent(interval=None)
            mem = psutil.virtual_memory().percent
            chunks.append(f"CPU {cpu:g}% RAM {mem:g}%")
        except Exception:
            pass

    line = "  |  ".join(chunks).strip()
    if len(line.encode("utf-8", "replace")) > max_len:
        # hard clamp; we accept cutting CPU/RAM before the window title
        line = line[:max_len].rstrip()
    return line


if __name__ == "__main__":
    print(sample())
