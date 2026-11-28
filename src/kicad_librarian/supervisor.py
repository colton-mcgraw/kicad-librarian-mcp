"""Hot reload for development: run the MCP server as a child process and restart it
when the code changes.

Off by default; start the server with ``--reload`` or KICAD_LIBRARIAN_RELOAD=1. It is
meant for a source checkout you are editing. On an installed copy it could restart
into files that ``pip`` is still half-way through replacing.

Claude Desktop starts the server once and keeps it for the whole session, so
after an edit the old code would keep running until Desktop is fully quit. This
supervisor sits between Desktop and the real server:

* it passes the newline-delimited JSON-RPC messages through unchanged;
* before forwarding each request it checks the package's ``.py`` files, and if
  any changed (and nothing is in flight) it starts a fresh server process,
  replays the ``initialize`` handshake to it, and tells the client the tool
  list changed (``notifications/tools/list_changed``);
* if the server process dies, it is restarted on the next request.

Changes to this file itself still need a full restart of Claude Desktop.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
_SUP_PREFIX = "__librarian_supervisor_"


def snapshot(root: Path = PKG_DIR) -> dict[str, float]:
    """mtime of every .py file in the package (the supervisor itself excluded)."""
    out = {}
    for p in root.rglob("*.py"):
        if p.name == "supervisor.py" or "__pycache__" in p.parts:
            continue
        try:
            out[str(p)] = p.stat().st_mtime
        except OSError:
            pass
    return out


def _log(msg: str) -> None:
    print(f"[kicad-librarian supervisor] {msg}", file=sys.stderr, flush=True)


class Supervisor:
    def __init__(self, child_cmd: list[str], stdin=None, stdout=None, watch_root: Path = PKG_DIR):
        self.child_cmd = child_cmd
        self.stdin = stdin or sys.stdin.buffer
        self.stdout = stdout or sys.stdout.buffer
        self.watch_root = watch_root
        self.out_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.child: subprocess.Popen | None = None
        self.generation = 0
        self.pending: set = set()           # request ids sent to the child, not yet answered
        self.init_request: dict | None = None
        self.initialized_sent = False
        self.files = snapshot(watch_root)
        self._handshake = threading.Event()
        self._handshake_id = None

    # ------------------------------------------------------------ output
    def send_client(self, msg: dict | bytes) -> None:
        data = msg if isinstance(msg, bytes) else json.dumps(msg).encode()
        with self.out_lock:
            self.stdout.write(data.rstrip(b"\r\n") + b"\n")
            self.stdout.flush()

    def send_child(self, msg: dict | bytes) -> None:
        data = msg if isinstance(msg, bytes) else json.dumps(msg).encode()
        assert self.child is not None and self.child.stdin is not None
        self.child.stdin.write(data.rstrip(b"\r\n") + b"\n")
        self.child.stdin.flush()

    # ------------------------------------------------------------ child process
    def start_child(self) -> None:
        self.generation += 1
        env = dict(os.environ, KICAD_LIBRARIAN_GENERATION=str(self.generation))
        self.child = subprocess.Popen(self.child_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      env=env)
        threading.Thread(target=self._pump_child, args=(self.child,), daemon=True).start()

    def stop_child(self) -> None:
        c, self.child = self.child, None
        if c is None:
            return
        try:
            c.stdin.close()
        except OSError:
            pass
        try:
            c.wait(timeout=3)
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait()

    def _pump_child(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.send_client(line)
                continue
            mid = msg.get("id") if isinstance(msg, dict) else None
            is_response = isinstance(msg, dict) and "method" not in msg and mid is not None
            if is_response and isinstance(mid, str) and mid.startswith(_SUP_PREFIX):
                if mid == self._handshake_id:
                    self._handshake.set()
                continue
            if is_response:
                with self.state_lock:
                    self.pending.discard(_key(mid))
                if self.init_request is not None and mid == self.init_request.get("id"):
                    msg = _advertise_list_changed(msg)
            self.send_client(msg)
        # Child exited: fail whatever it still owed the client.
        if proc is self.child:
            with self.state_lock:
                owed, self.pending = self.pending, set()
            for k in owed:
                self.send_client({"jsonrpc": "2.0", "id": k[1],
                                  "error": {"code": -32603, "message": "kicad-librarian server exited; retry"}})

    def restart(self, reason: str) -> None:
        _log(f"restarting server ({reason})")
        self.stop_child()
        self.start_child()
        if self.init_request is None:
            return
        self._handshake.clear()
        self._handshake_id = f"{_SUP_PREFIX}init_{self.generation}"
        self.send_child(dict(self.init_request, id=self._handshake_id))
        if not self._handshake.wait(timeout=30):
            _log("new server did not answer initialize within 30 s")
        if self.initialized_sent:
            self.send_child({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.send_client({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    def _maybe_restart(self) -> None:
        if self.child is not None and self.child.poll() is not None:
            self.files = snapshot(self.watch_root)
            self.restart("server process exited")
            return
        with self.state_lock:
            busy = bool(self.pending)
        if busy:
            return
        now = snapshot(self.watch_root)
        if now != self.files:
            self.files = now
            self.restart("code changed")

    # ------------------------------------------------------------ main loop
    def run(self) -> int:
        self.start_child()
        try:
            for line in self.stdin:
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    self.send_child(line)
                    continue
                if isinstance(msg, dict):
                    method = msg.get("method")
                    if method == "initialize":
                        self.init_request = msg
                    elif method == "notifications/initialized":
                        self.initialized_sent = True
                    elif method is not None and "id" in msg and self.init_request is not None:
                        self._maybe_restart()
                    if method is not None and "id" in msg:
                        with self.state_lock:
                            self.pending.add(_key(msg["id"]))
                try:
                    self.send_child(line)
                except (OSError, ValueError):
                    self.restart("server pipe closed")
                    self.send_child(line)
        finally:
            self.stop_child()
        return 0


def _key(mid):
    return (type(mid).__name__, mid)


def _advertise_list_changed(resp: dict) -> dict:
    caps = (resp.get("result") or {}).get("capabilities")
    if isinstance(caps, dict):
        tools = caps.setdefault("tools", {})
        if isinstance(tools, dict):
            tools["listChanged"] = True
    return resp


def run_supervised() -> int:
    cmd = [sys.executable, "-m", "kicad_librarian.server", "--serve"]
    return Supervisor(cmd).run()
