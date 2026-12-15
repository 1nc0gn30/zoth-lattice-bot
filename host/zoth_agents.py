#!/usr/bin/env python3
"""zoth_agents.py — let the ZOTH lattice bot spawn and watch real agents.

The board is a console, not a computer.  It asks this workstation service to
start a job and then renders the job's state on its own panel.  Two agents are
wired up, both driven non-interactively so the board's log stays parseable:

    hermes   ->  hermes -z "<task>"          (one-shot, prints only the answer)
    agy      ->  agy -p "<task>"             (Antigravity CLI, print mode)

Nothing here reads, writes or echoes credentials.  This service starts
processes as the user who runs it, which is the whole point — and also means
it is an RCE-equivalent surface: it therefore binds 127.0.0.1 by default and
REFUSES a non-loopback bind unless a token is configured (--token or
ZOTH_AGENT_TOKEN).  Put it on the LAN only when you mean to.

Endpoints (all GET, all token-gated when a token is set):
    /health                     service + agent binary paths
    /agents                     JSON: job list
    /spawn?name=hermes&task=..  start a job            -> {id, name}
    /log?id=3&tail=40           JSON: recent output lines
    /kill?id=3                  stop a job
    /board                      PLAIN TEXT, the compact digest the ESP32 reads

Run
    python3 zoth_agents.py --port 8787
    python3 zoth_agents.py --host 0.0.0.0 --token "$ZOTH_AGENT_TOKEN"
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG_LINES = 400          # per-job ring buffer
DEFAULT_TASK_TIMEOUT = 600

# name -> (binary candidates, argv builder).  argv builders are verified against
# the real CLIs: `hermes --help` documents -z/--oneshot, `agy --help` documents
# -p/--print.  Do not add a flag here without checking it there first.
AGENTS = {
    "hermes": {
        "bins": ["hermes"],
        "argv": lambda task, o: ["hermes", "-z", task] +
                                (["--in", o["cwd"]] if o.get("cwd") else []),
    },
    "agy": {
        "bins": ["agy", "antigravity", "agy-cli"],
        "argv": lambda task, o: ["agy", "-p", task, "--output-format", "text"] +
                                (["--mode", o["mode"]] if o.get("mode") else []) +
                                (["--agent", o["agent"]] if o.get("agent") else []),
    },
}


def resolve_tool(names: list[str]) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


class Job:
    __slots__ = ("id", "name", "task", "proc", "state", "started", "ended",
                 "lines", "_lock")

    def __init__(self, jid: int, name: str, task: str, proc):
        self.id = jid
        self.name = name
        self.task = task
        self.proc = proc
        self.state = "running"
        self.started = time.time()
        self.ended: float | None = None
        self.lines: deque[str] = deque(maxlen=LOG_LINES)
        self._lock = threading.Lock()

    def add(self, text: str):
        text = text.rstrip("\n")
        if not text:
            return
        with self._lock:
            # keep the board's digest short: one line = one entry
            for ln in text.split("\n"):
                self.lines.append(ln[:200])

    def tail(self, n: int) -> list[str]:
        with self._lock:
            return list(self.lines)[-n:]

    def elapsed(self) -> float:
        return (self.ended or time.time()) - self.started

    def info(self) -> dict:
        last = self.tail(1)
        return {
            "id": self.id,
            "name": self.name,
            "state": self.state,
            "pid": self.proc.pid,
            "elapsed": round(self.elapsed(), 1),
            "exit": self.proc.returncode,
            "last": last[0] if last else "",
        }


class Registry:
    def __init__(self):
        self._jobs: dict[int, Job] = {}
        self._next = 1
        self._lock = threading.Lock()

    def start(self, name: str, task: str, opts: dict) -> Job:
        spec = AGENTS[name]
        binary = resolve_tool(spec["bins"])
        if not binary:
            raise RuntimeError(f"{name}: no binary on PATH (tried {spec['bins']})")
        argv = spec["argv"](task, opts)
        argv[0] = binary
        env = dict(os.environ)
        env["ZOTH_SPAWNED_BY"] = "zoth-lattice-bot"   # so the child can tell
        try:
            proc = subprocess.Popen(
                argv, cwd=opts.get("cwd") or None, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1,
                start_new_session=True,   # its own group: kill hits the tree
            )
        except OSError as e:
            raise RuntimeError(f"{name}: spawn failed: {e}") from e

        with self._lock:
            jid = self._next
            self._next += 1
            job = Job(jid, name, task, proc)
            self._jobs[jid] = job

        threading.Thread(target=self._reap, args=(job,), daemon=True).start()
        return job

    def _reap(self, job: Job):
        assert job.proc.stdout is not None
        for line in job.proc.stdout:
            job.add(line)
        code = job.proc.wait()
        job.ended = time.time()
        if job.state == "running":
            job.state = "done" if code == 0 else "failed"

    def get(self, jid: int) -> Job:
        with self._lock:
            return self._jobs[jid]

    def all(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    def kill(self, jid: int) -> Job:
        job = self.get(jid)
        if job and job.state == "running":
            job.state = "killed"
            try:
                os.killpg(os.getpgid(job.proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                job.proc.terminate()
            threading.Timer(5.0, self._hard_kill, args=(job,)).start()
        return job

    @staticmethod
    def _hard_kill(job: Job):
        if job.proc.poll() is None:
            try:
                os.killpg(os.getpgid(job.proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


REG = Registry()


class Handler(BaseHTTPRequestHandler):
    server_version = "zoth-agents/1.0"
    token: str | None = None

    # -- helpers ------------------------------------------------------------
    def _send(self, body: str, code: int = 200, ctype="text/plain; charset=utf-8"):
        raw = body.encode("utf-8", "replace")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, obj, code: int = 200):
        self._send(json.dumps(obj), code, "application/json")

    def log_message(self, fmt, *a):     # keep the console readable
        return

    def _authed(self, q: dict) -> bool:
        if not self.token:
            return True
        got = (q.get("token", [""])[0]
               or self.headers.get("X-Zoth-Token", ""))
        return got == self.token

    # -- routes -------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path.rstrip("/") or "/"

        if path == "/health":
            self._json({
                "ok": True,
                "token_required": bool(self.token),
                "tools": {n: resolve_tool(s["bins"]) for n, s in AGENTS.items()},
                "jobs": len(REG.all()),
            })
            return

        if not self._authed(q):
            self._json({"error": "unauthorized"}, 401)
            return

        try:
            if path == "/agents":
                self._json({"jobs": [j.info() for j in REG.all()]})
            elif path == "/spawn":
                self._spawn(q)
            elif path == "/log":
                self._log(q)
            elif path == "/kill":
                self._kill(q)
            elif path == "/board":
                self._board()
            elif path == "/":
                self._send(__doc__.split("Endpoints")[0].strip())
            else:
                self._json({"error": "not found", "path": path}, 404)
        except Exception as e:                      # never 500 the board
            self._json({"error": f"{type(e).__name__}: {e}"}, 400)

    def _spawn(self, q):
        name = q.get("name", [""])[0].strip().lower()
        task = q.get("task", [""])[0].strip()
        if name not in AGENTS:
            raise ValueError(f"unknown agent {name!r}; known: {list(AGENTS)}")
        if not task:
            raise ValueError("missing task")
        opts = {k: q.get(k, [""])[0] or None for k in ("cwd", "mode", "agent")}
        job = REG.start(name, task, opts)
        self._json({"id": job.id, "name": job.name, "state": job.state,
                    "pid": job.proc.pid})

    def _log(self, q):
        jid = int(q.get("id", ["0"])[0])
        job = REG.get(jid)
        if not job:
            self._json({"error": f"no job {jid}"}, 404)
            return
        n = int(q.get("tail", ["40"])[0])
        self._json({"id": job.id, "name": job.name, "state": job.state,
                    "elapsed": round(job.elapsed(), 1), "lines": job.tail(n)})

    def _kill(self, q):
        jid = int(q.get("id", ["0"])[0])
        job = REG.kill(jid)
        self._json({"id": jid, "state": job.state if job else "gone"})

    def _board(self):
        """Plain-text digest: the ESP32 parses lines, not JSON.

        AGENT <id> <name> <state> <elapsed_s> <one-line last output>
        """
        out = ["HOST ok"]
        for n, s in AGENTS.items():
            out.append(f"TOOL {n} {'yes' if resolve_tool(s['bins']) else 'no'}")
        for j in REG.all()[-4:]:
            out.append(f"AGENT {j.id} {j.name} {j.state} {int(j.elapsed())} "
                       f"{j.tail(1)[0][:60] if j.tail(1) else ''}")
        self._send("\n".join(out) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--token", default=os.environ.get("ZOTH_AGENT_TOKEN"),
                    help="require ?token= on every call (env ZOTH_AGENT_TOKEN)")
    ap.add_argument("--allow-anon", action="store_true",
                    help="permit a non-loopback bind with no token (dangerous)")
    args = ap.parse_args(argv)

    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    if not loopback and not args.token and not args.allow_anon:
        print("refusing to bind %s with no token; pass --token or --allow-anon"
              % args.host, file=__import__("sys").stderr)
        return 2

    Handler.token = args.token
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    shown = {n: resolve_tool(s["bins"]) or "MISSING" for n, s in AGENTS.items()}
    print(f"zoth-agents on http://{args.host}:{args.port}  "
          f"auth={'token' if args.token else 'none'}")
    for n, p in shown.items():
        print(f"  {n:<7} {p}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
