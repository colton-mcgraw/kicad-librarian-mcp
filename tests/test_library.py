from kicad_librarian.audit import audit
from kicad_librarian.classify import classify, confident
from kicad_librarian.config import DEFAULT_CATEGORIES
from kicad_librarian.search import search_symbols


def test_entries_and_writability(env):
    lib = env["lib"]
    names = {(e.kind, e.nickname): e for e in lib.entries}
    assert lib.is_writable(names[("symbol", "Power")])
    assert not lib.is_writable(names[("symbol", "Device")])
    assert [e.nickname for e in lib.user_entries("symbol")] == ["Power"]


def test_symbols_and_fields(env):
    lib = env["lib"]
    syms = {s.name: s for s in lib.iter_symbols()}
    assert set(syms) == {"TPS62130", "10k_0603"}
    assert syms["TPS62130"].pin_count == 2
    assert syms["10k_0603"].get_field("lcsc", lib.cfg) == "C98220"  # via alias "LCSC Part"
    assert syms["TPS62130"].get_field("manufacturer", lib.cfg) == ""


def test_search(env):
    hits = search_symbols(env["lib"], "buck 3A")
    assert hits and hits[0]["name"] == "TPS62130"
    assert search_symbols(env["lib"], "C98220")[0]["name"] == "10k_0603"
    assert search_symbols(env["lib"], "nonexistentthing") == []


def test_find_by_field_normalises(env):
    assert env["lib"].find_by_field("mpn", "rc0603fr 0710kl")


def test_update_fields_with_backup(env):
    lib = env["lib"]
    sl = lib.symbol_lib("Power")
    assert sl.set_property("TPS62130", "Manufacturer", "Texas Instruments") == "added"
    assert sl.set_property("TPS62130", "MPN", "TPS62130RGTR") == "unchanged"
    lib.save_symbol_lib(sl)
    again = lib.symbol_lib("Power").get("TPS62130")
    assert again.properties["Manufacturer"] == "Texas Instruments"
    backups = list((env["root"] / ".librarian-backups").rglob("Power.kicad_sym"))
    assert len(backups) == 1
    # new property cloned from the hidden Footprint/Datasheet style
    text = (env["root"] / "symbols" / "Power.kicad_sym").read_text()
    assert '(property "Manufacturer" "Texas Instruments"' in text


def test_refuses_stock_writes(env):
    import pytest
    from kicad_librarian.library import LibraryError
    lib = env["lib"]
    with pytest.raises(LibraryError):
        lib.require_writable(lib.entry("symbol", "Device"))


def test_audit(env):
    rep = audit(env["lib"])
    types = {(i["type"], i.get("symbol")) for i in rep["issues"]}
    assert ("missing_fields", "Power:TPS62130") in types
    assert ("no_distributor_id", "Power:TPS62130") in types
    assert ("footprint_library_missing", "Power:10k_0603") in types
    assert ("no_datasheet", "Power:10k_0603") in types
    assert ("footprint_missing", "Power:TPS62130") not in types


def test_classify():
    r = classify(DEFAULT_CATEGORIES, description="Resistor 10k 1% 0603", reference="R")
    assert r[0]["category"] == "Resistors" and confident(r)
    r = classify(DEFAULT_CATEGORIES, description="3A buck converter", distributor_category="DC-DC Converters")
    assert r[0]["category"] == "Power"


def test_create_category_library(env):
    lib = env["lib"]
    res = lib.ensure_category_libs("Connectors")
    assert (env["root"] / "symbols" / "Connectors.kicad_sym").exists()
    assert (env["root"] / "footprints" / "Connectors.pretty").is_dir()
    table = (env["cfg_dir"] / "sym-lib-table").read_text()
    assert "${MYLIBS}/symbols/Connectors.kicad_sym" in table
    assert lib.entry("symbol", "Connectors")
    assert len(res["actions"]) == 4
