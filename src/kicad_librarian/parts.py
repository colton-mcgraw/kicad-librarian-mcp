"""Matching distributor parts to library symbols, enriching symbols, datasheets."""

from __future__ import annotations

import hashlib
import re
import urllib.error
import urllib.request
from pathlib import Path

from .distributors import get_part, norm_mpn
from .distributors.base import USER_AGENT, DistributorError
from .library import Librarian, LibraryError
from .symbols import SymbolInfo

DISTRIBUTOR_KEYS = ("lcsc", "mouser", "digikey")


# ------------------------------------------------------------------ matching

def match_part(lib: Librarian, mpn: str = "", lcsc: str = "", mouser: str = "",
               digikey: str = "") -> dict:
    """Find library symbols for a part: exact by IDs, then similar MPNs."""
    cfg = lib.cfg
    exact: dict[str, dict] = {}
    for key, val in (("mpn", mpn), ("lcsc", lcsc), ("mouser", mouser), ("digikey", digikey)):
        if val:
            for s in lib.find_by_field(key, val):
                d = exact.setdefault(f"{s.library}:{s.name}", s.as_dict(cfg))
                d.setdefault("matched_on", []).append(key)
    similar = []
    if mpn and not exact:
        similar = similar_mpns(lib.iter_symbols(), mpn, cfg)
    return {"exact": list(exact.values()), "similar": similar,
            "verdict": "in_library" if exact else ("possible_variant" if similar else "not_found")}


def similar_mpns(symbols: list[SymbolInfo], mpn: str, cfg, min_stem: int = 5) -> list[dict]:
    """Symbols whose MPN shares a long prefix: packaging / temperature / reel variants
    such as NCP1608BDR2G vs NCP1608BDG, or RC0603FR-0710KL vs RC0603FR-0710KP."""
    want = norm_mpn(mpn)
    out = []
    for s in symbols:
        other = norm_mpn(s.get_field("mpn", cfg) or s.properties.get("Value", "") or s.name)
        if not other or other == want:
            continue
        common = 0
        for a, b in zip(want, other):
            if a != b:
                break
            common += 1
        if common >= min_stem and common >= 0.7 * min(len(want), len(other)):
            d = s.as_dict(cfg)
            d["shared_prefix"] = want[:common]
            out.append(d)
    out.sort(key=lambda d: -len(d["shared_prefix"]))
    return out[:10]


# ------------------------------------------------------------------ enrich

def _is_placeholder_datasheet(url: str) -> bool:
    u = (url or "").strip().lower()
    return u in ("", "~") or "lcsc.com/product-detail" in u or "jlcpcb.com" in u


def enrich_symbol(lib: Librarian, lib_id: str, *, overwrite: bool = False, dry_run: bool = True,
                  sources: list[str] | None = None, part: dict | None = None) -> dict:
    """Fill manufacturer, description, datasheet and distributor IDs from distributor data."""
    cfg = lib.cfg
    nick, name = lib_id.split(":", 1)
    sl = lib.symbol_lib(nick)
    info = sl.get(name)
    if info is None:
        raise LibraryError(f"{lib_id} not found")
    mpn = info.get_field("mpn", cfg) or info.properties.get("Value", "")
    lookup = None
    if part is None:
        if not mpn:
            raise LibraryError(f"{lib_id} has no MPN or Value to look up")
        lookup = get_part(cfg, mpn, sources)
        part = lookup["part"]
        if part is None:
            # fall back to a distributor number already on the symbol
            for key in DISTRIBUTOR_KEYS:
                sku = info.get_field(key, cfg)
                if sku:
                    lookup = get_part(cfg, sku, sources)
                    part = lookup["part"]
                    if part:
                        break
    if part is None:
        return {"symbol": lib_id, "status": "not_found", "mpn": mpn,
                "errors": (lookup or {}).get("errors", {}), "skipped": (lookup or {}).get("skipped", {})}

    planned: dict[str, dict] = {}

    def plan(prop: str, new: str, current: str, replace_if=None):
        new = (new or "").strip()
        current = (current or "").strip()
        if not new or new == current:
            return
        if current and not overwrite and not (replace_if and replace_if(current)):
            return
        planned[prop] = {"from": current, "to": new}

    plan(cfg.field_name("mpn"), part["mpn"], info.get_field("mpn", cfg))
    plan(cfg.field_name("manufacturer"), part["manufacturer"], info.get_field("manufacturer", cfg))
    plan("Description", part["description"], info.description)
    plan("Datasheet", part["datasheet"], info.properties.get("Datasheet", ""),
         replace_if=_is_placeholder_datasheet)
    seen_sources = set()
    for offer in part["offers"]:
        key = offer["source"]
        if key in seen_sources:
            continue  # first (preferred) offer per source wins
        seen_sources.add(key)
        plan(cfg.field_name(key), offer["sku"], info.get_field(key, cfg))

    result = {"symbol": lib_id, "mpn": part["mpn"], "sources": part["sources"],
              "changes": planned}
    if lookup:
        result["errors"] = lookup["errors"]
        result["skipped"] = lookup["skipped"]
    if dry_run or not planned:
        result["status"] = "dry_run" if dry_run else "unchanged"
        return result
    lib.require_writable(lib.entry("symbol", nick))
    for prop, ch in planned.items():
        sl.set_property(name, prop, ch["to"], hidden=True)
    lib.save_symbol_lib(sl)
    result["status"] = "updated"
    return result


# ------------------------------------------------------------------ datasheets

def _parse_pages(spec: str, n: int) -> list[int]:
    pages: list[int] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a or 1), int(b or n)
        else:
            lo = hi = int(part)
        pages.extend(range(max(1, lo), min(n, hi) + 1))
    return sorted(set(pages)) or list(range(1, min(n, 5) + 1))


def download_pdf(url: str, cache_dir: Path, timeout: int = 60) -> Path:
    cache_dir = Path(cache_dir) / "datasheets"
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".pdf")
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    if url.startswith("//"):
        url = "https:" + url
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/pdf,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - user/distributor URL
            data = r.read(60 * 1024 * 1024)
            ctype = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raise DistributorError(f"datasheet download failed: HTTP {e.code} for {url}") from e
    except urllib.error.URLError as e:
        raise DistributorError(f"datasheet download failed: {e.reason} for {url}") from e
    if not data.startswith(b"%PDF"):
        hint = ""
        m = re.search(rb'href="([^"]+\.pdf[^"]*)"', data[:500_000], re.I)
        if m:
            hint = f" The page links to a PDF: {m.group(1).decode('utf-8', 'replace')}"
        raise DistributorError(f"{url} did not return a PDF (Content-Type {ctype}).{hint}")
    dest.write_bytes(data)
    return dest


def read_pdf_text(path: Path, pages: str = "1-5", max_chars: int = 30000) -> dict:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    n = len(reader.pages)
    wanted = _parse_pages(pages, n)
    chunks, total = [], 0
    for p in wanted:
        try:
            text = reader.pages[p - 1].extract_text() or ""
        except Exception as e:  # noqa: BLE001 - one bad page shouldn't stop the rest
            text = f"[page {p}: text extraction failed: {e}]"
        piece = f"\n--- page {p} ---\n{text}"
        if total + len(piece) > max_chars:
            chunks.append(piece[: max_chars - total] + "\n[truncated]")
            break
        chunks.append(piece)
        total += len(piece)
    return {"page_count": n, "pages_returned": wanted, "text": "".join(chunks)}
