"""The MCP tool layer: registration, hints, and calls through the SDK's argument validation."""

import asyncio
import hashlib
import inspect
import json
import re
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kicad_librarian import server

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")

READ_ONLY = {
    "library_status", "list_libraries", "search_library", "find_part", "get_symbol",
    "classify_part", "audit_libraries", "validate_library", "match_part",
    "search_lcsc", "search_parts", "get_part", "fetch_datasheet",
    "board_status", "board_parts", "check_board", "board_bom",
    "list_profiles", "get_profile", "compare_project",
}
NETWORK = {"search_lcsc", "search_parts", "get_part", "fetch_datasheet", "board_bom",
           "import_from_lcsc", "enrich_symbol"}


def _tools():
    return {t.name: t for t in asyncio.run(server.mcp.list_tools())}


def _call(tool_name, /, **args):
    res = asyncio.run(server.mcp.call_tool(tool_name, args))
    assert not res.is_error, res
    out = res.structured_content
    if out is None:  # plain dict results come back as JSON text
        return json.loads(res.content[0].text)
    return out["result"] if set(out) == {"result"} else out


def _tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def srv(env, tmp_path, monkeypatch):
    """The `env` libraries, reached the way the server reaches them: through a config file."""
    cfg = tmp_path / "cfg" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text(f'library_root = "{env["root"].as_posix()}"\nlibrary_root_var = "MYLIBS"\n')
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(cfg))
    for var in ("MOUSER_API_KEY", "DIGIKEY_CLIENT_ID", "DIGIKEY_CLIENT_SECRET"):
        monkeypatch.delenv(var, raising=False)
    return env


def test_every_tool_has_hints_and_is_documented():
    tools = _tools()
    assert len(tools) >= 35
    for name, t in tools.items():
        a = t.annotations
        assert a is not None and a.read_only_hint is not None, f"{name}: use @tool(...) hints"
        assert a.read_only_hint == (name in READ_ONLY), name
        assert a.open_world_hint == (name in NETWORK), name
        if a.read_only_hint:
            assert a.destructive_hint is False, name
        assert t.description and len(t.description) > 20, name
        assert f"`{name}`" in README, f"{name} is missing from the README tool table"


def test_tools_that_can_write_are_not_read_only():
    tools = _tools()
    for name in tools:
        params = inspect.signature(getattr(server, name)).parameters
        if {"dry_run", "overwrite"} & set(params):
            assert not tools[name].annotations.read_only_hint, name
        if "overwrite" in params:
            assert tools[name].annotations.destructive_hint, name


def test_readme_table_lists_only_real_tools():
    rows = re.findall(r"^\| (`[^|]+) \|", README, flags=re.M)
    listed = {n for row in rows for n in re.findall(r"`(\w+)`", row)}
    assert listed == set(_tools())


def test_read_only_tools_run_and_change_nothing(srv):
    def state():  # kicad-cli, when installed, drops its own settings files in the config dir
        tables = {k: v for k, v in _tree(srv["cfg_dir"]).items() if k.endswith("-lib-table")}
        return _tree(srv["root"]), tables

    before = state()

    st = _call("library_status")
    assert st["writes_enabled"] and st["user_symbol_libraries"] == ["Power"]
    assert st["distributors"]["mouser"] is False

    assert [e["nickname"] for e in _call("list_libraries", kind="symbol")] == ["Power"]
    assert {e["nickname"] for e in _call("list_libraries", kind="symbol", scope="all")} == {"Power", "Device"}
    assert _call("search_library", query="TPS62130")[0]["name"] == "TPS62130"
    assert _call("search_library", query="QFN", kind="footprint")
    sym = _call("get_symbol", lib_id="Power:TPS62130")
    assert sym["pin_list"] and "all_properties" in sym
    assert _call("classify_part", description="buck regulator")[0]["category"] == "Power"
    assert _call("audit_libraries")
    assert _call("match_part", mpn="NO-SUCH-PART-123")["verdict"] == "not_found"
    assert _call("validate_library", library="Power")["ok"] is not False  # None without kicad-cli
    assert len(_call("list_profiles")) >= 4
    assert _call("get_profile", name="jlcpcb-2layer")["board"]["copper_layers"] == 2

    assert state() == before


def test_dry_run_is_the_default_for_generators(srv):
    before = _tree(srv["root"])
    pins = [{"number": "1", "name": "VIN", "type": "power_in"},
            {"number": "2", "name": "GND", "type": "power_in"},
            {"number": "3", "name": "OUT", "type": "output"}]
    assert _call("create_symbol", library="Power", name="TEST123", pins=pins)["status"] == "dry_run"
    fp = _call("create_footprint", library="Power", package="chip", params={"size": "0603"})
    assert fp["status"] == "dry_run"
    assert _call("register_libraries")["status"] == "dry_run"
    assert _call("enrich_symbol", lib_id="Power:TPS62130")  # no distributor reachable: still no write
    assert _tree(srv["root"]) == before


def test_write_flow_through_the_tools(srv):
    root = srv["root"]
    res = _call("update_symbol_fields", lib_id="Power:TPS62130",
                fields={"mpn": "TPS62130RGTR", "manufacturer": "Texas Instruments"})
    assert set(res["changes"]) == {"MPN", "Manufacturer"}
    assert _call("find_part", mpn="tps62130-rgtr")[0]["matched_on"] == "mpn"
    assert any((root / ".librarian-backups").rglob("Power.kicad_sym"))

    made = _call("create_category_library", category="Test_Cat")
    assert (root / "symbols" / "Test_Cat.kicad_sym").exists()
    assert "kicad_note" in made
    assert _call("move_symbol", lib_id="Power:TPS62130", target_library="Test_Cat")["status"] == "moved"
    assert _call("get_symbol", lib_id="Test_Cat:TPS62130")["all_properties"]["MPN"] == "TPS62130RGTR"
    with pytest.raises(ToolError, match="not found"):
        _call("get_symbol", lib_id="Power:TPS62130")


def test_errors_are_readable(srv):
    with pytest.raises(ToolError, match="expected 'Library:Name'"):
        _call("get_symbol", lib_id="nope")
    with pytest.raises(ToolError, match="lib_id"):
        _call("get_symbol", wrong_argument=1)
    with pytest.raises(ToolError, match="letters, digits"):
        _call("create_category_library", category="bad name!")


def test_without_a_config_writes_are_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad"))
    st = _call("library_status")
    assert st["config_exists"] is False and st["writes_enabled"] is False
    with pytest.raises(ToolError, match="library_root"):
        _call("create_category_library", category="Power")


@pytest.mark.parametrize("argv, env_value, supervised", [
    ([], None, False),
    (["--reload"], None, True),
    ([], "1", True),
    ([], "0", False),
    (["--reload", "--serve"], None, False),   # what the supervisor runs as its child
])
def test_hot_reload_is_opt_in(monkeypatch, argv, env_value, supervised):
    from kicad_librarian import supervisor

    ran = []
    monkeypatch.setattr(server.mcp, "run", lambda: ran.append("direct"))
    monkeypatch.setattr(supervisor, "run_supervised", lambda: ran.append("supervised") or 0)
    monkeypatch.setattr(sys, "argv", ["kicad-librarian-mcp", *argv])
    monkeypatch.delenv("KICAD_LIBRARIAN_RELOAD", raising=False)
    if env_value is not None:
        monkeypatch.setenv("KICAD_LIBRARIAN_RELOAD", env_value)
    try:
        server.main()
    except SystemExit:
        pass
    assert ran == ["supervised" if supervised else "direct"]
