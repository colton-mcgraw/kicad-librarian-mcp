"""Query several distributors at once and merge the answers by MPN."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from ..config import Config
from .base import PartRecord, merge_records, norm_mpn
from .digikey import DigiKeyClient
from .lcsc_source import LcscClient
from .mouser import MouserClient

ALL_SOURCES = ("lcsc", "mouser", "digikey")


def available_sources(cfg: Config) -> dict[str, bool]:
    return {
        "lcsc": True,
        "mouser": bool(cfg.mouser_api_key),
        "digikey": bool(cfg.digikey_client_id and cfg.digikey_client_secret),
    }


def make_client(cfg: Config, source: str):
    if source == "lcsc":
        return LcscClient()
    if source == "mouser":
        return MouserClient(cfg.mouser_api_key or "", cfg.cache_dir, cfg.cache_hours)
    if source == "digikey":
        return DigiKeyClient(cfg.digikey_client_id or "", cfg.digikey_client_secret or "",
                             cfg.digikey_site, cfg.digikey_currency, cfg.cache_dir, cfg.cache_hours)
    raise ValueError(f"unknown source {source!r}")


def _pick(cfg: Config, sources: list[str] | None) -> tuple[list[str], dict[str, str]]:
    avail = available_sources(cfg)
    wanted = list(sources or ALL_SOURCES)
    skipped = {s: "not configured" for s in wanted if s in avail and not avail[s]}
    skipped.update({s: "unknown source" for s in wanted if s not in avail})
    return [s for s in wanted if avail.get(s)], skipped


def _fan_out(cfg: Config, sources: list[str], call) -> tuple[list[PartRecord], dict[str, str]]:
    records: list[PartRecord] = []
    errors: dict[str, str] = {}

    def run(src):
        return src, call(make_client(cfg, src))

    with ThreadPoolExecutor(max_workers=len(sources) or 1) as ex:
        futs = [ex.submit(run, s) for s in sources]
        for f, s in zip(futs, sources):
            try:
                _, recs = f.result()
                records.extend(recs)
            except Exception as e:  # noqa: BLE001 - report per source, keep the others
                errors[s] = f"{type(e).__name__}: {e}"
    return records, errors


def search_parts(cfg: Config, query: str, sources: list[str] | None = None,
                 limit: int = 10) -> dict:
    use, skipped = _pick(cfg, sources)
    records, errors = _fan_out(cfg, use, lambda c: c.search(query, limit))
    merged = merge_records(records)
    return {"results": [r.as_dict() for r in merged[: limit * 2]],
            "queried": use, "skipped": skipped, "errors": errors}


def get_part(cfg: Config, part_number: str, sources: list[str] | None = None) -> dict:
    """Exact lookup by MPN or any distributor part number, merged across sources."""
    use, skipped = _pick(cfg, sources)
    records, errors = _fan_out(cfg, use, lambda c: c.get(part_number))
    merged = merge_records(records)
    want = norm_mpn(part_number)
    # If we were given a distributor SKU, the MPN differs: second pass on the real MPN
    # so every source contributes (e.g. LCSC C46220 -> NCP1608BDR2G at Mouser/DigiKey).
    if merged and all(norm_mpn(r.mpn) != want for r in merged):
        mpn = merged[0].mpn
        more, more_err = _fan_out(cfg, [s for s in use if s not in merged[0].sources],
                                  lambda c: c.get(mpn))
        records += more
        errors.update(more_err)
        merged = merge_records(records)
        want = norm_mpn(mpn)
    exact = [r for r in merged if norm_mpn(r.mpn) == want]
    return {"part": exact[0].as_dict() if exact else None,
            "other_matches": [r.as_dict() for r in merged if r not in exact][:5],
            "queried": use, "skipped": skipped, "errors": errors}
