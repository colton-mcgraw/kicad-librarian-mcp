"""Library health checks."""

from __future__ import annotations

from .classify import classify, confident
from .library import Librarian


def audit(lib: Librarian, library: str | None = None, check_categories: bool = True) -> dict:
    cfg = lib.cfg
    issues: list[dict] = []
    symbols = [s for s in lib.iter_symbols() if library is None or s.library == library]
    fp_libs = {e.nickname for e in lib.entries if e.kind == "footprint"}

    for s in symbols:
        sid = f"{s.library}:{s.name}"
        if s.extends:
            # derived symbols inherit most fields; only check what they override
            pass
        missing = [cfg.field_name(k) for k in cfg.required_fields if not s.get_field(k, cfg)]
        if missing and not s.extends:
            issues.append({"symbol": sid, "type": "missing_fields", "fields": missing})
        if not any(s.get_field(k, cfg) for k in ("lcsc", "mouser", "digikey")) and not s.extends:
            issues.append({"symbol": sid, "type": "no_distributor_id"})
        fp = s.properties.get("Footprint", "").strip()
        is_power = s.properties.get("Reference", "").startswith("#")
        if not fp and not s.extends and not is_power:
            issues.append({"symbol": sid, "type": "no_footprint"})
        elif fp:
            nick = fp.split(":", 1)[0] if ":" in fp else ""
            if not nick:
                issues.append({"symbol": sid, "type": "footprint_without_library", "footprint": fp})
            elif nick not in fp_libs:
                issues.append({"symbol": sid, "type": "footprint_library_missing", "footprint": fp})
            elif not lib.footprint_exists(fp):
                issues.append({"symbol": sid, "type": "footprint_missing", "footprint": fp})
        ds = s.properties.get("Datasheet", "").strip()
        if (not ds or ds == "~") and not s.extends and not is_power:
            issues.append({"symbol": sid, "type": "no_datasheet"})
        if check_categories and not s.extends and not is_power:
            res = classify(cfg.categories, description=s.description, keywords=s.keywords,
                           value=s.properties.get("Value", ""),
                           reference=s.properties.get("Reference", ""), name=s.name)
            if confident(res) and res[0]["category"] != s.library and any(
                    e.nickname == res[0]["category"] for e in lib.user_entries("symbol")):
                issues.append({"symbol": sid, "type": "possibly_wrong_category",
                               "suggested": res[0]["category"], "matched": res[0]["matched"]})

    for mpn, ids in lib.duplicates("mpn").items():
        if library is None or any(i.startswith(library + ":") for i in ids):
            issues.append({"type": "duplicate_mpn", "mpn": mpn, "symbols": ids})

    counts: dict[str, int] = {}
    for i in issues:
        counts[i["type"]] = counts.get(i["type"], 0) + 1
    return {"symbols_checked": len(symbols), "issue_counts": counts, "issues": issues}
