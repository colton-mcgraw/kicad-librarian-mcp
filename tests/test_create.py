import pytest

from kicad_librarian import create, fpgen, sexpr
from kicad_librarian.library import LibraryError
from kicad_librarian.symbols import SymbolLib, pin_list
from kicad_librarian.symgen import GRID, build_symbol

NCP1608_PINS = [
    {"number": "1", "name": "FB", "type": "input"},
    {"number": "2", "name": "Control", "type": "output"},
    {"number": "3", "name": "Ct", "type": "passive"},
    {"number": "4", "name": "CS", "type": "input"},
    {"number": "5", "name": "ZCD", "type": "input"},
    {"number": "6", "name": "GND", "type": "power_in"},
    {"number": "7", "name": "DRV", "type": "output"},
    {"number": "8", "name": "VCC", "type": "power_in"},
]


def _on_grid(v):
    return abs(v / GRID - round(v / GRID)) < 1e-6


def test_symbol_layout_and_grid():
    node, summary = build_symbol("NCP1608", NCP1608_PINS)
    assert summary["sides"]["top"] == ["8:VCC"] and summary["sides"]["bottom"] == ["6:GND"]
    assert "1:FB" in summary["sides"]["left"] and "7:DRV" in summary["sides"]["right"]
    for u in sexpr.find_all(node, "symbol"):
        for p in sexpr.find_all(u, "pin"):
            at = sexpr.find(p, "at")
            assert _on_grid(float(at[1])) and _on_grid(float(at[2]))
    assert len(pin_list(node)) == 8
    assert summary["body_mm"][1] <= 12.7  # compact for 8 pins


def test_symbol_validation_errors():
    with pytest.raises(ValueError, match="duplicate"):
        build_symbol("X", [{"number": "1", "name": "A"}, {"number": "1", "name": "B"}])
    with pytest.raises(ValueError, match="unknown type"):
        build_symbol("X", [{"number": "1", "name": "A", "type": "banana"}])
    node, _ = build_symbol("X", [{"number": "1", "name": "A", "type": "i/o"}])
    assert pin_list(node)[0]["type"] == "bidirectional"


def test_create_symbol_writes_and_roundtrips(env):
    lib = env["lib"]
    res = create.create_symbol(lib, "Power", "NCP1608BDR2G-test", NCP1608_PINS, reference="U", value=None,
                               footprint="Power:QFN-16_3x3mm", datasheet="https://x/ds.pdf",
                               description="PFC controller", keywords="pfc",
                               fields={"mpn": "NCP1608BDR2G", "manufacturer": "onsemi"},
                               dry_run=False, overwrite=False)
    assert res["status"] == "created"
    s = SymbolLib.load(env["root"] / "symbols" / "Power.kicad_sym").get("NCP1608BDR2G-test")
    assert s.properties["MPN"] == "NCP1608BDR2G" and s.pin_count == 8
    with pytest.raises(LibraryError, match="already exists"):
        create.create_symbol(lib, "Power", "NCP1608BDR2G-test", NCP1608_PINS, reference="U", value=None,
                             footprint="", datasheet="", description="", keywords="", fields={},
                             dry_run=False, overwrite=False)


def test_create_symbol_new_category_dry_run(env):
    res = create.create_symbol(env["lib"], "Interface", "MAX3485", NCP1608_PINS[:4], reference="U",
                               value=None, footprint="", datasheet="", description="", keywords="",
                               fields={}, dry_run=True, overwrite=False)
    assert res["status"] == "dry_run" and any("Interface" in a for a in res["libraries"])
    assert not (env["root"] / "symbols" / "Interface.kicad_sym").exists()


def _pads(tree):
    return {str(p[1]): p for p in sexpr.find_all(tree, "pad")}


def test_soic8_matches_typical_land_pattern():
    # SOIC-8 150 mil: E=6.0, D=4.9, E1=3.9, L=0.835 (nominal), b=0.42
    name, tree = fpgen.gullwing(8, 1.27, 6.0, 4.9, 3.9, 0.835, 0.42)
    pads = _pads(tree)
    x1, y1 = float(pads["1"][4][1]), float(pads["1"][4][2])
    x8 = float(pads["8"][4][1])
    assert x1 == -x8 and x1 < 0 and y1 < 0      # pin 1 top-left, pin 8 top-right
    assert 2.4 < abs(x1) < 2.75                  # KiCad stock uses 2.475; IPC nominal ~2.58
    assert 1.5 < float(pads["1"][5][1]) < 2.1    # pad length
    gap = 1.27 - float(pads["1"][5][2])
    assert gap >= 0.2


def test_qfn_numbering_ccw_and_ep():
    name, tree = fpgen.nolead(16, 0.5, 3.0, 3.0, 0.4, 0.25, 4, (1.7, 1.7))
    pads = _pads(tree)
    assert len(pads) == 17 and str(pads["17"][3]) == "rect"
    p = {n: (float(v[4][1]), float(v[4][2])) for n, v in pads.items()}
    assert p["1"][0] < 0 and p["5"][1] > 0 and p["9"][0] > 0 and p["13"][1] < 0  # L, B, R, T
    assert p["1"][1] < p["4"][1]        # left side runs top -> bottom
    assert p["5"][0] < p["8"][0]        # bottom runs left -> right


def test_chip_and_header_and_sot23():
    name, tree = fpgen.chip("0603", prefix="R")
    assert name == "R_0603_1608Metric" and len(_pads(tree)) == 2
    name, tree = fpgen.header(10, rows=2)
    pads = _pads(tree)
    assert str(pads["1"][3]) == "rect" and str(pads["2"][2]) == "thru_hole"
    name, tree = fpgen.sot23(5)
    assert sorted(_pads(tree)) == ["1", "2", "3", "4", "5"]


def test_create_footprint_and_model(env):
    lib = env["lib"]
    res = create.create_footprint(lib, "Power", "gullwing",
                                  {"pins": 8, "pitch": 1.27, "span": 6.0, "body_length": 4.9,
                                   "body_width": 3.9, "lead_length": 0.835, "lead_width": 0.42},
                                  name=None, model=None, dry_run=False, overwrite=False)
    assert res["status"] == "created" and len(res["pads"]) == 8
    fp = res["footprint"]
    assert lib.footprint_exists(fp)
    out = create.set_footprint_model(lib, fp, "${KICAD10_3DMODEL_DIR}/Package_SO.3dshapes/SOIC-8.step",
                                     None, [0, 0, 90], True)
    assert out["previous_models"] == []
    text = (env["root"] / "footprints" / "Power.pretty" / (fp.split(":")[1] + ".kicad_mod")).read_text()
    assert "Package_SO.3dshapes/SOIC-8.step" in text and "(xyz 0 0 90)" in text


def test_create_footprint_rejects_bad_params(env):
    with pytest.raises(LibraryError, match="unknown parameter"):
        create.create_footprint(env["lib"], "Power", "chip", {"size": "0603", "pitch": 1},
                                name=None, model=None, dry_run=True, overwrite=False)
