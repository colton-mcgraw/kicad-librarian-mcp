import pytest

from kicad_librarian import parts
from kicad_librarian.distributors.digikey import parse_product
from kicad_librarian.distributors.lcsc_source import to_record
from kicad_librarian.distributors.base import merge_records

from test_distributors import DIGIKEY, LCSC_HIT


def test_match_part_exact_and_variant(env):
    lib = env["lib"]
    r = parts.match_part(lib, mpn="TPS62130RGTR")
    assert r["verdict"] == "in_library" and r["exact"][0]["name"] == "TPS62130"
    r = parts.match_part(lib, mpn="TPS62130RGTT")  # reel-size variant
    assert r["verdict"] == "possible_variant"
    assert r["similar"][0]["name"] == "TPS62130"
    r = parts.match_part(lib, lcsc="C98220")
    assert r["exact"][0]["matched_on"] == ["lcsc"]
    assert parts.match_part(lib, mpn="STM32F103C8T6")["verdict"] == "not_found"


def _part():
    [m] = merge_records([to_record(LCSC_HIT), parse_product(DIGIKEY["Product"])])
    d = m.as_dict()
    d["mpn"] = "TPS62130RGTR"  # pretend it's the TI part for the fixture symbol
    return d


def test_enrich_fills_only_empty_fields(env):
    lib = env["lib"]
    res = parts.enrich_symbol(lib, "Power:TPS62130", part=_part(), dry_run=True)
    ch = res["changes"]
    assert ch["Manufacturer"]["to"] == "onsemi"
    assert ch["LCSC"]["to"] == "C46220"
    assert ch["DigiKey"]["to"] == "NCP1608BDR2GOSCT-ND"
    assert "Description" not in ch and "Datasheet" not in ch  # already set on the symbol
    assert "MPN" not in ch

    res = parts.enrich_symbol(lib, "Power:TPS62130", part=_part(), dry_run=False)
    assert res["status"] == "updated"
    s = lib.symbol_lib("Power").get("TPS62130")
    assert s.properties["DigiKey"] == "NCP1608BDR2GOSCT-ND"


def test_enrich_replaces_placeholder_datasheet(env):
    lib = env["lib"]
    sl = lib.symbol_lib("Power")
    sl.set_property("10k_0603", "Datasheet", "https://lcsc.com/product-detail/x_C98220.html")
    lib.save_symbol_lib(sl)
    res = parts.enrich_symbol(lib, "Power:10k_0603", part=_part(), dry_run=True)
    assert res["changes"]["Datasheet"]["to"].endswith("ncp1608-d.pdf")


def test_enrich_not_found(env, monkeypatch):
    monkeypatch.setattr(parts, "get_part", lambda cfg, pn, src=None: {"part": None, "errors": {}, "skipped": {}})
    assert parts.enrich_symbol(env["lib"], "Power:TPS62130")["status"] == "not_found"


def test_pdf_text(tmp_path):
    from pypdf import PdfWriter

    w = PdfWriter()
    for _ in range(3):
        w.add_blank_page(width=72, height=72)
    p = tmp_path / "x.pdf"
    with open(p, "wb") as f:
        w.write(f)
    out = parts.read_pdf_text(p, "2-9")
    assert out["page_count"] == 3 and out["pages_returned"] == [2, 3]


def test_download_rejects_html(tmp_path, monkeypatch):
    import io
    import urllib.request

    class R(io.BytesIO):
        headers = {"Content-Type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=0: R(b'<html><a href="/doc/ds.pdf">pdf</a></html>'))
    with pytest.raises(Exception, match="did not return a PDF.*ds.pdf"):
        parts.download_pdf("https://example.com/page", tmp_path)
