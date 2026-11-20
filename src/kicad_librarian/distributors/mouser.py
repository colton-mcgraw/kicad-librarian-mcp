"""Mouser Search API (https://www.mouser.com/api-search/).

Auth: one Search API key, sent as the ``apiKey`` query parameter.
Limits: 30 calls/minute, 1,000/day, 50 results per call.
"""

from __future__ import annotations

from urllib.parse import quote

from .base import DistributorError, Http, Offer, PartRecord, to_float, to_int

API = "https://api.mouser.com/api/v1"


class MouserClient:
    source = "mouser"

    def __init__(self, api_key: str, cache_dir=None, cache_hours: float = 24.0, http: Http | None = None):
        if not api_key:
            raise DistributorError("Mouser API key not configured ([mouser] api_key or MOUSER_API_KEY)")
        self.api_key = api_key
        self.http = http or Http("mouser", cache_dir, cache_hours, min_interval=2.0)

    def _post(self, path: str, body: dict, cache_key: str) -> dict:
        url = f"{API}{path}?apiKey={quote(self.api_key)}"
        data = self.http.request("POST", url, body=body, cache_key=cache_key)
        errors = data.get("Errors") or []
        if errors:
            msg = "; ".join(str(e.get("Message", e)) for e in errors if e)
            raise DistributorError(f"Mouser: {msg}")
        return data

    def search(self, keyword: str, limit: int = 10) -> list[PartRecord]:
        body = {"SearchByKeywordRequest": {
            "keyword": keyword, "records": max(1, min(limit, 50)), "startingRecord": 0,
            "searchOptions": "", "searchWithYourSignUpLanguage": ""}}
        data = self._post("/search/keyword", body, f"kw:{keyword}:{limit}")
        return [parse_part(p) for p in (data.get("SearchResults") or {}).get("Parts") or []]

    def get(self, part_number: str) -> list[PartRecord]:
        """Exact lookup by manufacturer or Mouser part number."""
        body = {"SearchByPartRequest": {"mouserPartNumber": part_number, "partSearchOptions": "Exact"}}
        data = self._post("/search/partnumber", body, f"pn:{part_number}")
        return [parse_part(p) for p in (data.get("SearchResults") or {}).get("Parts") or []]


def parse_part(p: dict) -> PartRecord:
    breaks = []
    for b in p.get("PriceBreaks") or []:
        price = to_float(b.get("Price"))
        if price is not None:
            breaks.append({"qty": to_int(b.get("Quantity")), "price": price,
                           "currency": b.get("Currency", "")})
    params = {}
    for a in p.get("ProductAttributes") or []:
        name, val = a.get("AttributeName"), a.get("AttributeValue")
        if name and val:
            params[name] = f"{params[name]}, {val}" if name in params else val
    stock = to_int(p.get("AvailabilityInStock"))
    if stock is None:
        stock = to_int(p.get("Availability"))
    sku = p.get("MouserPartNumber") or ""
    offers = []
    if sku and sku.upper() != "N/A":
        offers.append(Offer(source="mouser", sku=sku, stock=stock, price_breaks=breaks,
                            url=p.get("ProductDetailUrl") or "",
                            packaging=params.get("Packaging", ""), moq=to_int(p.get("Min"))))
    return PartRecord(
        mpn=p.get("ManufacturerPartNumber") or "",
        manufacturer=p.get("Manufacturer") or "",
        description=p.get("Description") or "",
        datasheet=p.get("DataSheetUrl") or "",
        category=p.get("Category") or "",
        package=params.get("Package / Case", ""),
        lifecycle=p.get("LifecycleStatus") or "",
        rohs=p.get("ROHSStatus") or "",
        image=p.get("ImagePath") or "",
        parameters=params,
        offers=offers,
        sources=["mouser"],
    )
