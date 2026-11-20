"""Common part record, HTTP helper with on-disk cache and per-source throttling."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

USER_AGENT = "kicad-librarian-mcp"


class DistributorError(ToolError):
    """A distributor call failed in a way worth showing to Claude."""


@dataclass
class Offer:
    source: str                 # "lcsc" | "mouser" | "digikey"
    sku: str                    # distributor part number
    stock: int | None = None
    price_breaks: list[dict] = field(default_factory=list)  # [{"qty": 1, "price": 0.34, "currency": "USD"}]
    url: str = ""
    packaging: str = ""
    moq: int | None = None


@dataclass
class PartRecord:
    mpn: str
    manufacturer: str = ""
    description: str = ""
    datasheet: str = ""
    category: str = ""
    package: str = ""
    lifecycle: str = ""
    rohs: str = ""
    image: str = ""
    parameters: dict[str, str] = field(default_factory=dict)
    offers: list[Offer] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = asdict(self)
        ids: dict[str, str] = {}
        for o in self.offers:  # first (preferred) offer per source
            ids.setdefault(o.source, o.sku)
        d["part_ids"] = ids
        return d


def norm_mpn(s: str) -> str:
    return re.sub(r"[\s\-_/.]", "", (s or "")).upper()


def _better(a: str, b: str) -> str:
    """Prefer a non-empty, longer, ASCII value."""
    if not a:
        return b
    if not b:
        return a
    a_ascii, b_ascii = a.isascii(), b.isascii()
    if a_ascii != b_ascii:
        return a if a_ascii else b
    return a if len(a) >= len(b) else b


_DATASHEET_RANK = ("lcsc.com", "mouser.", "digikey.")


def _better_datasheet(a: str, b: str) -> str:
    """Prefer a manufacturer PDF over a distributor product page."""
    def rank(u: str) -> int:
        if not u:
            return 0
        low = u.lower()
        if any(d in low for d in _DATASHEET_RANK):
            return 1
        return 3 if low.split("?")[0].endswith(".pdf") else 2
    return a if rank(a) >= rank(b) else b


_DESC_RANK = {"digikey": 3, "mouser": 2, "lcsc": 1}


def merge_records(records: list[PartRecord]) -> list[PartRecord]:
    """Merge records describing the same MPN from different sources."""
    by_mpn: dict[str, PartRecord] = {}
    order: list[str] = []
    desc_rank: dict[str, int] = {}
    for r in records:
        key = norm_mpn(r.mpn)
        if not key:
            continue
        if key not in by_mpn:
            by_mpn[key] = PartRecord(mpn=r.mpn)
            order.append(key)
        m = by_mpn[key]
        m.manufacturer = _better(m.manufacturer, r.manufacturer)
        # DigiKey's "detailed description" reads best; Mouser's is often abbreviated
        # ("COST EFFECT PWR FACT CONT"); LCSC's is a spec dump.
        rank = max((_DESC_RANK.get(src, 0) for src in r.sources), default=0)
        if r.description and (not m.description or rank > desc_rank.get(key, -1)):
            m.description = r.description
            desc_rank[key] = rank
        m.datasheet = _better_datasheet(m.datasheet, r.datasheet)
        for attr in ("category", "package", "lifecycle", "rohs", "image"):
            if not getattr(m, attr):
                setattr(m, attr, getattr(r, attr))
        for k, v in r.parameters.items():
            m.parameters.setdefault(k, v)
        have = {(o.source, o.sku) for o in m.offers}
        m.offers.extend(o for o in r.offers if (o.source, o.sku) not in have)
        for s in r.sources:
            if s not in m.sources:
                m.sources.append(s)
    return [by_mpn[k] for k in order]


# ------------------------------------------------------------------ HTTP

class Http:
    """JSON over HTTPS with an on-disk response cache and a minimum interval
    between calls (Mouser allows 30/min and 1,000/day)."""

    _locks: dict[str, threading.Lock] = {}
    _last: dict[str, float] = {}

    def __init__(self, source: str, cache_dir: Path | None, cache_hours: float,
                 min_interval: float = 0.0):
        self.source = source
        self.cache_dir = Path(cache_dir) / source if cache_dir else None
        self.cache_seconds = cache_hours * 3600
        self.min_interval = min_interval
        self._locks.setdefault(source, threading.Lock())

    def _cache_path(self, key: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")

    def request(self, method: str, url: str, *, body: dict | None = None,
                headers: dict | None = None, cache_key: str | None = None,
                timeout: int = 30, form: dict | None = None) -> dict:
        cp = self._cache_path(cache_key) if cache_key else None
        if cp and cp.exists() and time.time() - cp.stat().st_mtime < self.cache_seconds:
            try:
                return json.loads(cp.read_text(encoding="utf-8"))
            except ValueError:
                pass
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        elif form is not None:
            from urllib.parse import urlencode
            data = urlencode(form).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        with self._locks[self.source]:
            wait = self.min_interval - (time.monotonic() - self._last.get(self.source, 0))
            if wait > 0:
                time.sleep(wait)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed hosts
                    payload = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:500]
                raise DistributorError(f"{self.source} HTTP {e.code}: {detail}") from e
            except urllib.error.URLError as e:
                raise DistributorError(f"{self.source} unreachable: {e.reason}") from e
            finally:
                self._last[self.source] = time.monotonic()
        if cp:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps(payload), encoding="utf-8")
        return payload


def to_int(v) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d[\d,]*", str(v))
    return int(m.group(0).replace(",", "")) if m else None


def to_float(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.,]", "", str(v))
    if not s or not any(c.isdigit() for c in s):
        return None
    if "," in s and "." in s:
        s = s.replace(",", "")          # 1,234.56
    elif "," in s:
        s = s.replace(",", ".")         # 0,34 (European format)
    try:
        return float(s)
    except ValueError:
        return None
