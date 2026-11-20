"""Live board tools, with real kipy objects built from protobufs (no running KiCad)."""

import pytest

pytest.importorskip("kipy")

from kipy.board_types import FootprintInstance  # noqa: E402
from kipy.proto.board import board_types_pb2  # noqa: E402

from kicad_librarian import live  # noqa: E402


def make_fp(ref, value, footprint, fields=None, pads=("1", "2"), dnp=False, exclude=False,
            not_in_sch=False):
    p = board_types_pb2.FootprintInstance()
    p.id.value = f"id-{ref}"
    p.reference_field.text.text.text = ref
    p.value_field.text.text.text = value
    p.datasheet_field.text.text.text = (fields or {}).pop("Datasheet", "~")
    lib, _, name = footprint.rpartition(":")
    p.definition.id.library_nickname = lib
    p.definition.id.entry_name = name
    for k, v in (fields or {}).items():
        f = board_types_pb2.Field()
        f.name = k
        f.text.text.text = v
        p.definition.items.add().Pack(f)
    for n in pads:
        pad = board_types_pb2.Pad()
        pad.number = n
        p.definition.items.add().Pack(pad)
    p.attributes.do_not_populate = dnp
    p.attributes.exclude_from_bill_of_materials = exclude
    p.attributes.not_in_schematic = not_in_sch
    return FootprintInstance(p)


class FakeBoard:
    name = "test.kicad_pcb"

    def __init__(self, fps):
        self.fps = fps
        self.selected = None

    def get_footprints(self):
        return self.fps

    def get_layer_name(self, layer):
        return "F.Cu"

    def clear_selection(self):
        self.selected = []

    def add_to_selection(self, items):
        self.selected = list(items)


@pytest.fixture
def board():
    return FakeBoard([
        make_fp("U1", "TPS62130", "Power:QFN-16_3x3mm",
                {"MPN": "TPS62130RGTR", "Manufacturer": "Texas Instruments"}),
        make_fp("R1", "10k", "Resistor_SMD:R_0603_1608Metric", {"MPN": "RC0603FR-0710KL"}),
        make_fp("R2", "10k", "Resistor_SMD:R_0603_1608Metric",
                {"MPN": "RC0603FR-0710KL", "Manufacturer": "Yageo"}),
        make_fp("R10", "10k", "Resistor_SMD:R_0603_1608Metric",
                {"MPN": "RC0603FR-0710KL", "Manufacturer": "Yageo"}, dnp=True),
        make_fp("U2", "LM358", "Power:QFN-16_3x3mm", {"MPN": "LM358DR", "Manufacturer": "TI"},
                pads=("1", "2", "3")),
        make_fp("C1", "100n", "Capacitor_SMD:C_0402_1005Metric"),
        make_fp("H1", "MountingHole", "MountingHole:MountingHole_3.2mm", not_in_sch=True, pads=()),
    ])


def test_footprint_record(board):
    rec = live.read_board(board)
    u1 = next(r for r in rec if r["reference"] == "U1")
    assert u1["footprint"] == "Power:QFN-16_3x3mm"
    assert u1["fields"] == {"MPN": "TPS62130RGTR", "Manufacturer": "Texas Instruments"}
    assert u1["pads"] == ["1", "2"] and u1["layer"] == "F.Cu" and not u1["dnp"]
    assert [r["reference"] for r in rec] == ["C1", "H1", "R1", "R2", "R10", "U1", "U2"]


def test_filter_refs(board):
    rec = live.read_board(board)
    assert [r["reference"] for r in live.filter_refs(rec, ["r*"])] == ["R1", "R2", "R10"]
    assert [r["reference"] for r in live.filter_refs(rec, ["U1", "C1"])] == ["C1", "U1"]


def test_check_parts(env, board):
    res = live.check_parts(env["lib"], live.read_board(board))
    parts = {p["reference"]: {i["issue"] for i in p["issues"]} for p in res["parts"]}
    assert "H1" not in parts                                    # board-only item skipped
    assert parts["U2"] >= {"pads_differ_from_library", "mpn_not_in_library"}
    assert "missing_fields" in parts["R1"]                      # no manufacturer
    assert parts["C1"] >= {"footprint_not_in_library", "missing_fields"}
    assert "U1" not in parts or parts["U1"] <= {"library_has_newer_fields"}
    assert res["issue_counts"]["missing_fields"] == 2


def test_check_flags_newer_library_fields(env, board):
    lib = env["lib"]
    sl = lib.symbol_lib("Power")
    sl.set_property("10k_0603", "LCSC", "C98220")
    lib.save_symbol_lib(sl)
    res = live.check_parts(lib, live.read_board(board))
    r2 = next(p for p in res["parts"] if p["reference"] == "R2")
    newer = next(i for i in r2["issues"] if i["issue"] == "library_has_newer_fields")
    assert "LCSC" in newer["detail"] and newer["symbol"] == "Power:10k_0603"


def test_bom_and_pricing(env, board):
    cfg = env["cfg"]
    bom = live.bom_lines(live.read_board(board), cfg)
    lines = {tuple(line["references"]): line for line in bom["lines"]}
    assert lines[("R1", "R2")]["quantity"] == 2
    assert lines[("R1", "R2")]["manufacturer"] in ("", "Yageo")
    assert bom["dnp"] == ["R10"] and bom["excluded"] == ["H1"]

    def lookup(pn):
        if pn != "RC0603FR-0710KL":
            return {"part": None}
        return {"part": {"lifecycle": "Active", "offers": [
            {"source": "lcsc", "sku": "C98220", "stock": 1000, "moq": 100,
             "price_breaks": [{"qty": 100, "price": 0.001, "currency": "USD"}]},
            {"source": "mouser", "sku": "603-RC0603FR-0710KL", "stock": 5, "moq": 1,
             "price_breaks": [{"qty": 1, "price": 0.1, "currency": "USD"},
                              {"qty": 10, "price": 0.02, "currency": "USD"}]},
        ]}}

    summary = live.price_lines(bom["lines"], 5, lookup)
    r = lines[("R1", "R2")]["pricing"]
    assert r["status"] == "ok"
    assert r["best"]["source"] == "lcsc" and r["best"]["line_price"] == 0.1  # MOQ 100
    mouser = next(o for o in r["offers"] if o["source"] == "mouser")
    assert mouser["in_stock"] is False and mouser["unit_price"] == 0.02     # needs 10, has 5
    assert lines[("C1",)]["pricing"]["status"] == "no part number"
    assert summary["total_best_price"] == 0.1 and summary["currencies"] == ["USD"]


def test_unit_price_below_first_break():
    assert live.unit_price([{"qty": 10, "price": 0.5}, {"qty": 100, "price": 0.2}], 3) == 0.5
    assert live.unit_price([{"qty": 10, "price": 0.5}, {"qty": 100, "price": 0.2}], 150) == 0.2


def test_select_refs(board):
    res = live.select_refs(board, ["R*", "Q9"])
    assert res["selected"] == ["R1", "R2", "R10"] and res["not_found"] == ["Q9"]
    assert len(board.selected) == 3


def test_connect_without_kicad_gives_setup_advice(monkeypatch, tmp_path):
    from kicad_librarian.library import LibraryError
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc://" + str(tmp_path / "nothing.sock"))
    with pytest.raises(LibraryError, match="Enable IPC API server"):
        live.connect(timeout_ms=300)
