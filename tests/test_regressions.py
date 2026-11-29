"""Regressions found on a real Windows install."""
from pathlib import Path

import pytest

from kicad_librarian import lcsc
from kicad_librarian.library import Librarian

FIX = Path(__file__).parent / "fixtures" / "easyeda"


def test_undefined_root_var_still_resolves_and_imports(env, monkeypatch):
    # library_root_var set in config but not defined in KiCad / environment
    monkeypatch.delenv("MYLIBS")
    lib = Librarian(env["cfg"])
    power = lib.entry("symbol", "Power")
    assert power.path.exists() and lib.is_writable(power)

    res = lcsc.import_part(lib, "C6186", category="Regulators", dry_run=False, converted_dir=FIX)
    assert res["status"] == "imported", res
    table = (env["cfg_dir"] / "sym-lib-table").read_text()
    # new rows use absolute paths, because KiCad couldn't resolve ${MYLIBS}
    assert "${MYLIBS}/symbols/Regulators" not in table
    assert (env["root"] / "symbols" / "Regulators.kicad_sym").as_posix() in table
    lib.refresh()
    assert lib.symbol_lib("Regulators").get("AMS1117-3.3") is not None


def test_nested_table_rows_are_followed(env):
    nested = env["root"] / "nested-sym-lib-table"
    nested.write_text(
        '(sym_lib_table (version 7)\n'
        f'  (lib (name "Inner")(type "KiCad")(uri "{(env["root"] / "symbols" / "Power.kicad_sym").as_posix()}")(options "")(descr "")))\n'
    )
    t = env["cfg_dir"] / "sym-lib-table"
    t.write_text(t.read_text().rstrip().rstrip(")") +
                 f'\n  (lib (name "KiCad")(type "Table")(uri "{nested.as_posix()}")(options "")(descr ""))\n)\n')
    lib = Librarian(env["cfg"])
    names = [e.nickname for e in lib.entries if e.kind == "symbol"]
    assert "Inner" in names and "KiCad" not in names


def test_crash_message_reaches_client():
    from mcp.server.mcpserver.exceptions import ToolError

    from kicad_librarian.server import mcp, tool

    @tool
    def boom_tool() -> dict:
        """test"""
        raise UnicodeEncodeError("charmap", "安", 0, 1, "character maps to <undefined>")

    mcp.remove_tool("boom_tool")  # keep the real tool list clean for other tests
    with pytest.raises(ToolError) as ei:
        boom_tool()
    assert "UnicodeEncodeError" in str(ei.value)


def test_clean_manufacturer():
    assert lcsc.clean_manufacturer("onsemi(安森美)") == "onsemi"
    assert lcsc.clean_manufacturer("TI（德州仪器）") == "TI"
    assert lcsc.clean_manufacturer("AMS(Advanced Monolithic Systems)") == "AMS(Advanced Monolithic Systems)"
