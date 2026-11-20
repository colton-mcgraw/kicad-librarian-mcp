"""Hot reload supervisor and library-table repair."""

import json
import os
import queue
import sys
import threading
import time

from kicad_librarian.library import RESTART_NOTE
from kicad_librarian.supervisor import Supervisor


class _Pipe:
    """Line-oriented in-memory pipe usable as the supervisor's stdin/stdout."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue()

    # stdin side
    def __iter__(self):
        while True:
            line = self.q.get()
            if line is None:
                return
            yield line

    # stdout side
    def write(self, data: bytes):
        for line in data.splitlines():
            self.q.put(line)

    def flush(self):
        pass


def _read(out: _Pipe, want_id=None, timeout=60):
    """Messages until the response with want_id arrives (returns all of them)."""
    msgs, end = [], time.time() + timeout
    while time.time() < end:
        try:
            line = out.q.get(timeout=1)
        except queue.Empty:
            continue
        m = json.loads(line)
        msgs.append(m)
        if want_id is not None and m.get("id") == want_id:
            return msgs
    raise AssertionError(f"no response {want_id}; got {msgs}")


def test_supervisor_restarts_server_on_code_change(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad"))
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(tmp_path / "none.toml"))
    watched = tmp_path / "pkg"
    watched.mkdir()
    (watched / "mod.py").write_text("x = 1\n")
    stdin, stdout = _Pipe(), _Pipe()
    sup = Supervisor([sys.executable, "-m", "kicad_librarian.server", "--serve"],
                     stdin=stdin, stdout=stdout, watch_root=watched)
    t = threading.Thread(target=sup.run, daemon=True)
    t.start()
    send = lambda m: stdin.q.put(json.dumps(m).encode() + b"\n")  # noqa: E731
    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"}}})
        init = _read(stdout, 1)[-1]
        assert init["result"]["capabilities"]["tools"]["listChanged"] is True
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in _read(stdout, 2)[-1]["result"]["tools"]}
        assert {"create_symbol", "register_libraries", "library_status"} <= names
        first_pid = sup.child.pid

        st = (watched / "mod.py").stat()
        os.utime(watched / "mod.py", (st.st_atime, st.st_mtime + 5))
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        msgs = _read(stdout, 3)
        assert {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"} in msgs
        assert msgs[-1]["result"]["tools"]
        assert sup.child.pid != first_pid
        assert sup.generation == 2

        # nothing changed: same process keeps serving
        send({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        _read(stdout, 4)
        assert sup.generation == 2
    finally:
        stdin.q.put(None)
        t.join(timeout=10)


def test_unregistered_libraries_are_reported_and_registered(env):
    lib, root = env["lib"], env["root"]
    (root / "symbols" / "Sensors.kicad_sym").write_text("(kicad_symbol_lib (version 20241209))\n")
    (root / "footprints" / "Sensors.pretty").mkdir()
    missing = lib.unregistered_libraries()
    assert {(m["kind"], m["nickname"]) for m in missing} == {("symbol", "Sensors"), ("footprint", "Sensors")}

    dry = lib.register_libraries(dry_run=True)
    assert dry["status"] == "dry_run" and len(dry["actions"]) == 2
    assert lib.find_entry("symbol", "Sensors") is None

    res = lib.register_libraries(dry_run=False)
    assert res["kicad_note"] == RESTART_NOTE
    assert lib.unregistered_libraries() == []
    assert "${MYLIBS}/symbols/Sensors.kicad_sym" in (env["cfg_dir"] / "sym-lib-table").read_text()


def test_new_category_library_carries_restart_note(env):
    res = env["lib"].ensure_category_libs("Memory")
    assert res["kicad_note"] == RESTART_NOTE
    again = env["lib"].ensure_category_libs("Memory")
    assert "kicad_note" not in again


def test_category_name_clashing_with_stock_library_is_refused(env):
    import pytest
    from kicad_librarian.library import LibraryError
    with pytest.raises(LibraryError, match="stock"):
        env["lib"].ensure_category_libs("Device", dry_run=True)


def test_empty_footprint_library_validates(env, tmp_path):
    from kicad_librarian import kicad_cli
    fake = tmp_path / "kicad-cli"
    fake.write_text("")
    env["cfg"].kicad_cli = str(fake)
    empty = env["root"] / "footprints" / "Empty.pretty"
    empty.mkdir()
    orig = kicad_cli.find_kicad_cli
    try:
        kicad_cli.find_kicad_cli = lambda cfg: str(fake)
        res = kicad_cli.check_footprint_lib(env["cfg"], empty)
    finally:
        kicad_cli.find_kicad_cli = orig
    assert res["ok"] is True and "empty" in res["message"]
