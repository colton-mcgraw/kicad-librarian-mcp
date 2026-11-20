import json
from pathlib import Path

import pytest

from kicad_librarian.config import Config
from kicad_librarian.distributors import base, merge_records, registry
from kicad_librarian.distributors.digikey import DigiKeyClient, parse_product
from kicad_librarian.distributors.lcsc_source import to_record
from kicad_librarian.distributors.mouser import MouserClient, parse_part

FIX = Path(__file__).parent / "fixtures" / "distributors"
MOUSER = json.loads((FIX / "mouser_pn.json").read_text())
DIGIKEY = json.loads((FIX / "digikey_pd.json").read_text())
LCSC_HIT = {"lcsc": "C46220", "mpn": "NCP1608BDR2G", "manufacturer": "", "package": "SOIC-8",
            "description": "-55℃~+125℃ 2.1mA CRM PFCController 软启动、过压保护 SOIC-8 PFC Controllers ROHS",
            "stock": 5240, "price_usd": "1-9:0.3401,10-29:0.3319", "category": "Power Management (PMIC)"}


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for needle, resp in self.responses.items():
            if needle in url:
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise AssertionError(f"unexpected url {url}")


def test_parse_mouser():
    r = parse_part(MOUSER["SearchResults"]["Parts"][0])
    assert r.mpn == "NCP1608BDR2G" and r.manufacturer == "onsemi"
    o = r.offers[0]
    assert o.sku == "863-NCP1608BDR2G" and o.stock == 2345
    assert o.price_breaks[1] == {"qty": 2500, "price": 0.381, "currency": "USD"}
    assert r.parameters["Packaging"] == "Reel, Cut Tape"
    assert r.package == "SOIC-8"


def test_parse_digikey_prefers_cut_tape():
    r = parse_product(DIGIKEY["Product"])
    assert r.offers[0].sku == "NCP1608BDR2GOSCT-ND"
    assert r.category.endswith("PFC (Power Factor Correction)")
    assert "Frequency - Switching" not in r.parameters
    assert r.datasheet.endswith("ncp1608-d.pdf")


def test_lcsc_record_drops_chinese():
    r = to_record(LCSC_HIT)
    assert not any("\u3000" <= ch <= "\u9fff" for ch in r.description)
    assert "PFC" in r.description and "-55°C" in r.description
    assert r.offers[0].price_breaks[0] == {"qty": 1, "price": 0.3401, "currency": "USD"}


def test_merge_prefers_manufacturer_pdf_and_ascii():
    recs = [to_record(LCSC_HIT), parse_part(MOUSER["SearchResults"]["Parts"][0]),
            parse_product(DIGIKEY["Product"])]
    [m] = merge_records(recs)
    assert m.datasheet == "https://www.onsemi.com/pdf/datasheet/ncp1608-d.pdf"
    assert m.manufacturer == "onsemi"
    assert {o.source for o in m.offers} == {"lcsc", "mouser", "digikey"}
    assert m.sources == ["lcsc", "mouser", "digikey"]


def test_price_parsing():
    assert base.to_float("$1,234.56") == 1234.56
    assert base.to_float("0,34 €") == 0.34
    assert base.to_float(None) is None


def test_mouser_client_errors_surface():
    http = FakeHttp({"/search/partnumber": {"Errors": [{"Message": "Invalid unique identifier."}]}})
    with pytest.raises(base.DistributorError, match="Invalid unique identifier"):
        MouserClient("k", http=http).get("X")


def test_mouser_requires_key():
    with pytest.raises(base.DistributorError, match="not configured"):
        MouserClient("")


def test_digikey_token_cached_and_404_is_empty():
    DigiKeyClient._token_cache.clear()
    http = FakeHttp({"oauth2/token": {"access_token": "T", "expires_in": 599},
                     "/productdetails": base.DistributorError("digikey HTTP 404: not found")})
    c = DigiKeyClient("id", "secret", http=http)
    assert c.get("NOPE") == []
    assert c.get("NOPE2") == []
    assert sum("oauth2/token" in u for _, u, _ in http.calls) == 1
    hdrs = http.calls[1][2]["headers"]
    assert hdrs["Authorization"] == "Bearer T" and hdrs["X-DIGIKEY-Client-Id"] == "id"


def _fake_clients(monkeypatch, mouser=True, digikey=True, digikey_error=None):
    class L:
        def get(self, pn):
            return [to_record(LCSC_HIT)] if pn.upper() in ("C46220", "NCP1608BDR2G") else []

        def search(self, q, limit):
            return [to_record(LCSC_HIT)]

    class M:
        def get(self, pn):
            return [parse_part(MOUSER["SearchResults"]["Parts"][0])] if pn == "NCP1608BDR2G" else []

        search = lambda self, q, limit: self.get("NCP1608BDR2G")  # noqa: E731

    class D:
        def get(self, pn):
            if digikey_error:
                raise digikey_error
            return [parse_product(DIGIKEY["Product"])] if pn == "NCP1608BDR2G" else []

        search = lambda self, q, limit: self.get("NCP1608BDR2G")  # noqa: E731

    monkeypatch.setattr(registry, "make_client", lambda cfg, s: {"lcsc": L, "mouser": M, "digikey": D}[s]())
    cfg = Config(mouser_api_key="k" if mouser else None,
                 digikey_client_id="i" if digikey else None, digikey_client_secret="s" if digikey else None)
    return cfg


def test_get_part_by_lcsc_number_fans_out_to_mpn(monkeypatch):
    cfg = _fake_clients(monkeypatch)
    res = registry.get_part(cfg, "C46220")
    part = res["part"]
    assert part["mpn"] == "NCP1608BDR2G"
    assert part["part_ids"] == {"lcsc": "C46220", "mouser": "863-NCP1608BDR2G",
                                "digikey": "NCP1608BDR2GOSCT-ND"}


def test_unconfigured_sources_are_skipped_and_errors_isolated(monkeypatch):
    cfg = _fake_clients(monkeypatch, mouser=False,
                        digikey_error=base.DistributorError("digikey HTTP 401: bad creds"))
    res = registry.get_part(cfg, "NCP1608BDR2G")
    assert res["skipped"] == {"mouser": "not configured"}
    assert "401" in res["errors"]["digikey"]
    assert res["part"]["sources"] == ["lcsc"]


def test_http_cache(tmp_path, monkeypatch):
    import io
    import urllib.request

    calls = []

    class R(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=0):
        calls.append(req.full_url)
        return R(b'{"ok": 1}')

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    h = base.Http("t", tmp_path, 1.0)
    assert h.request("GET", "https://x/y", cache_key="k") == {"ok": 1}
    assert h.request("GET", "https://x/y", cache_key="k") == {"ok": 1}
    assert len(calls) == 1


def test_merge_prefers_digikey_description_and_sets_currency():
    recs = [parse_part(MOUSER["SearchResults"]["Parts"][0]), parse_product(DIGIKEY["Product"], "USD"),
            to_record(LCSC_HIT)]
    [m] = merge_records(recs)
    assert m.description == "PFC IC Critical Conduction (CRM) 8-SOIC"
    dk = [o for o in m.offers if o.source == "digikey"][0]
    assert dk.price_breaks[0]["currency"] == "USD"
