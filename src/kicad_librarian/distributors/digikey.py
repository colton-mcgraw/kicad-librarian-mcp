"""DigiKey Product Information API v4.

Auth: OAuth2 client-credentials ("2-legged") flow with the client ID and secret
of a *production* app from developer.digikey.com. Tokens last ~10 minutes and
are refreshed automatically. Sandbox apps only return fake example products.
"""

from __future__ import annotations

import threading
import time
from urllib.parse import quote

from .base import DistributorError, Http, Offer, PartRecord, to_float, to_int

HOST = "https://api.digikey.com"


class DigiKeyClient:
    source = "digikey"
    _token_cache: dict[str, tuple[str, float]] = {}
    _lock = threading.Lock()

    def __init__(self, client_id: str, client_secret: str, site: str = "US", currency: str = "USD",
                 cache_dir=None, cache_hours: float = 24.0, http: Http | None = None, host: str = HOST):
        if not (client_id and client_secret):
            raise DistributorError(
                "DigiKey credentials not configured ([digikey] client_id/client_secret "
                "or DIGIKEY_CLIENT_ID/DIGIKEY_CLIENT_SECRET)")
        self.client_id, self.client_secret = client_id, client_secret
        self.site, self.currency, self.host = site, currency, host
        self.http = http or Http("digikey", cache_dir, cache_hours, min_interval=0.5)

    def _token(self) -> str:
        with self._lock:
            tok = self._token_cache.get(self.client_id)
            if tok and tok[1] > time.time() + 30:
                return tok[0]
            data = self.http.request("POST", f"{self.host}/v1/oauth2/token", form={
                "client_id": self.client_id, "client_secret": self.client_secret,
                "grant_type": "client_credentials"})
            token = data.get("access_token")
            if not token:
                raise DistributorError(f"DigiKey token request failed: {data}")
            self._token_cache[self.client_id] = (token, time.time() + float(data.get("expires_in", 599)))
            return token

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token()}",
            "X-DIGIKEY-Client-Id": self.client_id,
            "X-DIGIKEY-Locale-Site": self.site,
            "X-DIGIKEY-Locale-Language": "en",
            "X-DIGIKEY-Locale-Currency": self.currency,
        }

    def search(self, keyword: str, limit: int = 10) -> list[PartRecord]:
        body = {"Keywords": keyword, "Limit": max(1, min(limit, 50)), "Offset": 0}
        data = self.http.request("POST", f"{self.host}/products/v4/search/keyword", body=body,
                                 headers=self._headers(), cache_key=f"kw:{keyword}:{limit}:{self.site}")
        products = list(data.get("ExactMatches") or [])
        seen = {p.get("ManufacturerProductNumber") for p in products}
        products += [p for p in data.get("Products") or [] if p.get("ManufacturerProductNumber") not in seen]
        return [parse_product(p, self.currency) for p in products[:limit]]

    def get(self, part_number: str) -> list[PartRecord]:
        """Exact lookup by DigiKey or manufacturer part number."""
        url = f"{self.host}/products/v4/search/{quote(part_number, safe='')}/productdetails"
        try:
            data = self.http.request("GET", url, headers=self._headers(),
                                     cache_key=f"pd:{part_number}:{self.site}")
        except DistributorError as e:
            if "HTTP 404" in str(e):
                return []
            raise
        p = data.get("Product")
        return [parse_product(p, self.currency)] if p else []


def parse_product(p: dict, currency: str = "") -> PartRecord:
    desc = p.get("Description") or {}
    params = {}
    for prm in p.get("Parameters") or []:
        name, val = prm.get("ParameterText"), prm.get("ValueText")
        if name and val and val != "-":
            params[name] = val
    offers = []
    stock = to_int(p.get("QuantityAvailable"))
    for v in p.get("ProductVariations") or []:
        sku = v.get("DigiKeyProductNumber")
        if not sku:
            continue
        breaks = [{"qty": to_int(b.get("BreakQuantity")), "price": to_float(b.get("UnitPrice")),
                   "currency": currency} for b in v.get("StandardPricing") or []]
        offers.append(Offer(source="digikey", sku=sku,
                            stock=to_int(v.get("QuantityAvailableforPackageType")) or stock,
                            price_breaks=breaks, url=p.get("ProductUrl") or "",
                            packaging=((v.get("PackageType") or {}).get("Name") or ""),
                            moq=to_int(v.get("MinimumOrderQuantity"))))
    # Prefer cut tape over tape & reel as "the" DigiKey number: it's what you order for prototypes.
    offers.sort(key=lambda o: (0 if "cut" in o.packaging.lower() else 1, o.moq or 0))
    category = p.get("Category") or {}
    cat_names = [category.get("Name", "")]
    child = category.get("ChildCategories") or []
    while child:
        cat_names.append(child[0].get("Name", ""))
        child = child[0].get("ChildCategories") or []
    return PartRecord(
        mpn=p.get("ManufacturerProductNumber") or "",
        manufacturer=(p.get("Manufacturer") or {}).get("Name", ""),
        description=desc.get("DetailedDescription") or desc.get("ProductDescription") or "",
        datasheet=p.get("DatasheetUrl") or "",
        category=" > ".join(c for c in cat_names if c),
        package=params.get("Package / Case", "") or params.get("Supplier Device Package", ""),
        lifecycle=((p.get("ProductStatus") or {}).get("Status") or ""),
        rohs=((p.get("Classifications") or {}).get("RohsStatus") or ""),
        image=p.get("PhotoUrl") or "",
        parameters=params,
        offers=offers,
        sources=["digikey"],
    )
