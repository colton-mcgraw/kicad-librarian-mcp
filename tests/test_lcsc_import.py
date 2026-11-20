from pathlib import Path

from kicad_librarian import lcsc

FIX = Path(__file__).parent / "fixtures" / "easyeda"


def test_dry_run_then_import(env):
    lib = env["lib"]
    plan = lcsc.import_part(lib, "6186", dry_run=True, converted_dir=FIX)
    assert plan["status"] == "dry_run"
    assert plan["category"] == "Power"  # "ldo"/"regulator" keywords
    assert plan["symbol"] == "Power:AMS1117-3.3"
    assert not list((env["root"] / "footprints" / "Power.pretty").glob("SOT-223*"))

    res = lcsc.import_part(lib, "C6186", dry_run=False, converted_dir=FIX)
    assert res["status"] == "imported", res
    lib.refresh()
    s = lib.symbol_lib("Power").get("AMS1117-3.3")
    assert s.properties["LCSC"] == "C6186"
    assert "LCSC Part" not in s.properties
    assert s.properties["Footprint"] == "Power:SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR"
    fp = env["root"] / "footprints" / "Power.pretty" / "SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR.kicad_mod"
    text = fp.read_text()
    assert "${MYLIBS}/3dmodels/Power.3dshapes/SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR.wrl" in text
    assert (env["root"] / "3dmodels" / "Power.3dshapes" / "SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR.wrl").exists()
    assert lib.footprint_exists(s.properties["Footprint"])

    again = lcsc.import_part(lib, "C6186", dry_run=True, converted_dir=FIX)
    assert again["status"] == "already_in_library"


def test_needs_category_when_unclear(env):
    lib = env["lib"]
    lib.cfg.categories = {"A": ["regulator"], "B": ["regulator"]}
    res = lcsc.import_part(lib, "C6186", dry_run=True, converted_dir=FIX)
    assert res["status"] == "needs_category"
    assert {s["category"] for s in res["suggestions"]} == {"A", "B"}


def test_search_normalises(monkeypatch):
    monkeypatch.setattr(lcsc, "_get_json", lambda url: {"components": [
        {"lcsc": 6186, "mfr": "AMS1117-3.3", "package": "SOT-223", "stock": 100, "price": 0.1, "is_basic": True}]})
    hits = lcsc.search("ams1117")
    assert hits[0]["lcsc"] == "C6186" and hits[0]["basic_part"] is True
