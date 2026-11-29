"""`python -m kicad_librarian setup`."""

import json
import sys
import tomllib

import pytest

from kicad_librarian import installer
from kicad_librarian.config import load_config
from kicad_librarian.library import Librarian


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A machine where KiCad and Claude Desktop have run once and nothing else is set up."""
    kicad = tmp_path / "kicad" / "10.0"
    kicad.mkdir(parents=True)
    stock = tmp_path / "stock" / "symbols"
    stock.mkdir(parents=True)
    (stock / "Sensor.kicad_sym").write_text('(kicad_symbol_lib (version 20241209) (generator "t"))\n')
    (kicad / "sym-lib-table").write_text(
        '(sym_lib_table\n  (version 7)\n  (lib (name "Sensor")(type "KiCad")'
        '(uri "${KICAD10_SYMBOL_DIR}/Sensor.kicad_sym")(options "")(descr "stock"))\n)\n')
    (kicad / "fp-lib-table").write_text("(fp_lib_table\n  (version 7)\n)\n")
    (kicad / "kicad_common.json").write_text(json.dumps(
        {"environment": {"vars": {"KICAD_3RD_PARTY": "/somewhere"}}, "appearance": {"icon_theme": 1}}))
    claude = tmp_path / "Claude" / "claude_desktop_config.json"
    claude.parent.mkdir()
    claude.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "preferences": {"a": 1}}))

    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad"))
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(stock))
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    monkeypatch.delenv("MY_LIBS", raising=False)
    monkeypatch.setattr(installer, "kicad_running", lambda: False)
    monkeypatch.setattr(installer, "claude_config_paths", lambda: [claude])
    return {"tmp": tmp_path, "kicad": kicad, "claude": claude, "root": tmp_path / "libs",
            "config": tmp_path / "cfg" / "config.toml"}


def _run(box, *extra):
    return installer.main(["--yes", "--library-root", str(box["root"]), *extra])


def _files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_fresh_setup_does_everything(box):
    assert _run(box, "--categories", "Power,Connectors") == 0

    cfg = tomllib.loads(box["config"].read_text(encoding="utf-8"))
    assert cfg["library_root"] == box["root"].as_posix() and cfg["library_root_var"] == "MY_LIBS"
    assert "@" not in box["config"].read_text(encoding="utf-8")
    for sub in ("symbols", "footprints", "3dmodels"):
        assert (box["root"] / sub).is_dir()

    common = json.loads((box["kicad"] / "kicad_common.json").read_text())
    assert common["environment"]["vars"] == {"KICAD_3RD_PARTY": "/somewhere", "MY_LIBS": str(box["root"])}
    assert common["appearance"] == {"icon_theme": 1}

    sym = (box["kicad"] / "sym-lib-table").read_text()
    assert "${MY_LIBS}/symbols/Power.kicad_sym" in sym and '"Sensor"' in sym
    assert "${MY_LIBS}/footprints/Connectors.pretty" in (box["kicad"] / "fp-lib-table").read_text()
    lib = Librarian(load_config())
    assert [e.nickname for e in lib.user_entries("symbol")] == ["Power", "Connectors"]
    assert all(e.path.exists() for e in lib.user_entries("symbol") + lib.user_entries("footprint"))

    claude = json.loads(box["claude"].read_text())
    assert claude["mcpServers"]["kicad-librarian"] == {"command": sys.executable, "args": ["-m", "kicad_librarian"]}
    assert claude["mcpServers"]["other"] == {"command": "x"} and claude["preferences"] == {"a": 1}

    backups = {p.name for p in (box["config"].parent / ".librarian-backups").rglob("*") if p.is_file()}
    assert backups == {"kicad_common.json", "claude_desktop_config.json"}


def test_second_run_changes_nothing(box, capsys):
    assert _run(box) == 0
    before = _files(box["tmp"])
    assert _run(box) == 0
    assert "Nothing to do" in capsys.readouterr().out
    assert _files(box["tmp"]) == before
    # and without --library-root it keeps the folder from the config
    assert installer.main(["--yes"]) == 0
    assert _files(box["tmp"]) == before


def test_default_categories_skip_nothing_and_avoid_stock_names(box):
    assert _run(box) == 0
    lib = Librarian(load_config())
    names = {e.nickname for e in lib.user_entries("symbol")}
    assert names == set(load_config().categories) and "Sensors" in names


def test_dry_run_writes_nothing(box, capsys):
    before = _files(box["tmp"])
    assert _run(box, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "define KiCad path variable MY_LIBS" in out and "Claude Desktop config" in out
    assert _files(box["tmp"]) == before and not box["root"].exists()


@pytest.mark.parametrize("breakage, message", [
    ("kicad_running", "KiCad is running"),
    ("no_kicad_settings", "Start KiCad once"),
    ("bad_claude_json", "not valid JSON"),
    ("var_taken", "already points at"),
    ("stock_name", "stock libraries"),
])
def test_a_failed_check_leaves_everything_untouched(box, monkeypatch, capsys, breakage, message):
    extra = []
    if breakage == "kicad_running":
        monkeypatch.setattr(installer, "kicad_running", lambda: True)
    elif breakage == "no_kicad_settings":
        (box["kicad"] / "fp-lib-table").unlink()
    elif breakage == "bad_claude_json":
        box["claude"].write_text('{"mcpServers": {')
    elif breakage == "var_taken":
        (box["kicad"] / "kicad_common.json").write_text(json.dumps(
            {"environment": {"vars": {"MY_LIBS": str(box["tmp"] / "elsewhere")}}}))
    elif breakage == "stock_name":
        extra = ["--categories", "Sensor"]
    before = _files(box["tmp"])
    assert _run(box, *extra) == 1
    assert message in capsys.readouterr().err
    assert _files(box["tmp"]) == before and not box["root"].exists()


def test_existing_config_is_kept_and_only_completed(box):
    box["config"].parent.mkdir()
    box["config"].write_text('# mine\n[mouser]\napi_key = "secret"\n')
    assert _run(box, "--categories", "none") == 0
    text = box["config"].read_text()
    assert "# mine" in text and 'api_key = "secret"' in text
    cfg = load_config()
    assert cfg.library_root == box["root"] and cfg.library_root_var == "MY_LIBS"
    assert cfg.mouser_api_key == "secret"

    other = box["tmp"] / "other-libs"
    assert installer.main(["--yes", "--library-root", str(other)]) == 1
    assert not other.exists()


def test_existing_libraries_are_registered(box):
    (box["root"] / "symbols").mkdir(parents=True)
    (box["root"] / "symbols" / "Old_Stuff.kicad_sym").write_text(
        '(kicad_symbol_lib (version 20241209) (generator "t"))\n')
    assert _run(box, "--categories", "none") == 0
    assert "${MY_LIBS}/symbols/Old_Stuff.kicad_sym" in (box["kicad"] / "sym-lib-table").read_text()


def test_claude_entry_is_updated_and_keeps_env_and_reload(box):
    box["claude"].write_text(json.dumps({"mcpServers": {"kicad-librarian": {
        "command": "old.exe", "args": ["-m", "kicad_librarian", "--reload"], "env": {"MOUSER_API_KEY": "k"}}}}))
    assert _run(box, "--no-kicad") == 0
    entry = json.loads(box["claude"].read_text())["mcpServers"]["kicad-librarian"]
    assert entry == {"command": sys.executable, "args": ["-m", "kicad_librarian", "--reload"],
                     "env": {"MOUSER_API_KEY": "k"}}
    assert (box["kicad"] / "sym-lib-table").read_text().count("(lib ") == 1  # --no-kicad


def test_no_claude_desktop_prints_the_snippet(box, monkeypatch, capsys):
    monkeypatch.setattr(installer, "claude_config_paths", lambda: [])
    assert _run(box, "--categories", "none") == 0
    out = capsys.readouterr().out
    assert "wasn't found" in out and '"kicad-librarian"' in out


def test_claude_config_file_is_created_when_missing(box):
    box["claude"].unlink()
    assert _run(box, "--no-kicad") == 0
    assert list(json.loads(box["claude"].read_text())["mcpServers"]) == ["kicad-librarian"]


def test_claude_config_locations(tmp_path, monkeypatch):
    roaming, local = tmp_path / "Roaming", tmp_path / "Local"
    store = local / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    name = "claude_desktop_config.json"
    assert installer.claude_config_paths() == []                    # not installed
    store.mkdir(parents=True)
    assert installer.claude_config_paths() == [store / name]        # Store build, no file yet
    (roaming / "Claude").mkdir(parents=True)
    assert installer.claude_config_paths() == [roaming / "Claude" / name]
    (store / name).write_text("{}")
    assert installer.claude_config_paths() == [store / name]        # the copy that exists wins
    (roaming / "Claude" / name).write_text("{}")
    assert installer.claude_config_paths() == [roaming / "Claude" / name, store / name]

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert installer.claude_config_paths() == []
    (tmp_path / "xdg" / "Claude").mkdir(parents=True)
    assert installer.claude_config_paths() == [tmp_path / "xdg" / "Claude" / name]


def test_setup_subcommand_is_routed(box, monkeypatch):
    from kicad_librarian import server

    monkeypatch.setattr(sys, "argv", ["kicad-librarian-mcp", "setup", "--yes", "--dry-run",
                                      "--library-root", str(box["root"])])
    monkeypatch.setattr(server.mcp, "run", lambda: pytest.fail("server started"))
    with pytest.raises(SystemExit) as ei:
        server.main()
    assert ei.value.code == 0


# ------------------------------------------------------------------ standalone executable

@pytest.fixture
def standalone(box, monkeypatch):
    """Pretend to be the release executable, freshly downloaded."""
    from kicad_librarian import runtime

    download = box["tmp"] / "Downloads" / "kicad-librarian-windows-x64.exe"
    download.parent.mkdir()
    download.write_bytes(b"program v1")
    target = box["tmp"] / "apps" / "kicad-librarian" / "bin" / "kicad-librarian.exe"
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(runtime, "app_install_path", lambda: target)
    monkeypatch.setattr(sys, "executable", str(download))
    return {**box, "download": download, "target": target}


def test_standalone_installs_itself_and_registers_the_copy(standalone, capsys):
    s = standalone
    assert _run(s, "--no-kicad") == 0
    assert s["target"].read_bytes() == b"program v1"
    entry = json.loads(s["claude"].read_text())["mcpServers"]["kicad-librarian"]
    assert entry == {"command": str(s["target"]), "args": ["--serve"]}

    capsys.readouterr()
    assert _run(s, "--no-kicad") == 0
    assert "Nothing to do" in capsys.readouterr().out

    s["download"].write_bytes(b"program v2")            # a newer download updates the copy
    assert _run(s, "--no-kicad", "--dry-run") == 0
    assert "update the program" in capsys.readouterr().out and s["target"].read_bytes() == b"program v1"
    assert _run(s, "--no-kicad") == 0
    assert s["target"].read_bytes() == b"program v2"


def test_standalone_runs_modules_through_itself(monkeypatch):
    from kicad_librarian import runtime, server

    assert runtime.module_cmd("easyeda2kicad") == [sys.executable, "-m", "easyeda2kicad"]
    monkeypatch.setattr(runtime, "FROZEN", True)
    assert runtime.module_cmd("easyeda2kicad") == [sys.executable, "--run-module", "easyeda2kicad"]

    seen = []
    monkeypatch.setattr(runtime, "run_module", lambda mod, argv: seen.append((mod, argv)) or 0)
    monkeypatch.setattr(sys, "argv", ["kicad-librarian", "--run-module", "easyeda2kicad", "--lcsc_id", "C1"])
    with pytest.raises(SystemExit) as ei:
        server.main()
    assert ei.value.code == 0 and seen == [("easyeda2kicad", ["--lcsc_id", "C1"])]


def test_selftest_and_version(monkeypatch, capsys):
    from kicad_librarian import __version__, runtime, server

    assert runtime.selftest() == 0
    monkeypatch.setattr(sys, "argv", ["kicad-librarian", "--version"])
    server.main()
    assert __version__ in capsys.readouterr().out
