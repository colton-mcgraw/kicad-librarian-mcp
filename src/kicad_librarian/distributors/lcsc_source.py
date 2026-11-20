"""LCSC/JLCPCB as a PartRecord source (community jlcsearch index, no key)."""

from __future__ import annotations

import re

from .. import lcsc
from .base import Offer, PartRecord, norm_mpn, to_float, to_int

_CJK = re.compile(r"[　-鿿＀-￯]+[^\s]*")


def _clean(text: str) -> str:
    """Drop Chinese fragments and repeated whitespace from LCSC descriptions."""
    text = _CJK.sub("", (text or "").replace("\u2103", "°C"))
    text = re.sub(r"\s*、\s*", " ", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ,;")


def _price_breaks(p) -> list[dict]:
    if isinstance(p, (int, float)):
        return [{"qty": 1, "price": float(p), "currency": "USD"}]
    out = []
    for chunk in str(p or "").split(","):
        if ":" in chunk:
            rng, price = chunk.split(":", 1)
            out.append({"qty": to_int(rng.split("-")[0]), "price": to_float(price), "currency": "USD"})
    return out


def to_record(hit: dict) -> PartRecord:
    sku = hit.get("lcsc") or ""
    return PartRecord(
        mpn=hit.get("mpn") or "",
        manufacturer=lcsc.clean_manufacturer(hit.get("manufacturer") or ""),
        description=_clean(hit.get("description") or ""),
        category=hit.get("category") or "",
        package=hit.get("package") or "",
        offers=[Offer(source="lcsc", sku=sku, stock=to_int(hit.get("stock")),
                      price_breaks=_price_breaks(hit.get("price_usd")),
                      url=f"https://www.lcsc.com/product-detail/{sku}.html" if sku else "")],
        sources=["lcsc"],
    )


class LcscClient:
    source = "lcsc"

    def search(self, keyword: str, limit: int = 10) -> list[PartRecord]:
        return [to_record(h) for h in lcsc.search(keyword, limit)]

    def get(self, part_number: str) -> list[PartRecord]:
        pn = part_number.strip()
        hits = self.search(pn, 10)
        want = norm_mpn(pn)
        return [r for r in hits
                if norm_mpn(r.mpn) == want or any(o.sku.upper() == pn.upper() for o in r.offers)]
