"""Live KiCad: read the board open in the PCB editor over KiCad's IPC API.

KiCad 10's API covers the PCB editor only, so these tools work from the board's
footprints, which carry the schematic symbol's fields (MPN, Manufacturer,
distributor numbers ...) after "Update PCB from Schematic". Schematic actions wait
for KiCad 11's API.

The IPC server must be enabled in KiCad: Preferences > Plugins > Enable IPC API server.
"""

from __future__ import annotations

import re
from collections import defaultdict

from . import sexpr
from .footprints import FootprintLib, load_footprint
from .library import Librarian, LibraryError
from .symbols import SymbolInfo

NOT_RUNNING = (
    "Can't reach KiCad over its IPC API. Open the board in KiCad's PCB editor, and make sure "
    "Preferences > Plugins > 'Enable IPC API server' is ticked (restart KiCad after enabling it)."
)


# ---------------------------------------------------------------- connection
def connect(timeout_ms: int = 5000):
    """Return (kicad, board). Raises LibraryError with setup advice when unreachable."""
    try:
        from kipy import KiCad
    except ImportError as e:  # pragma: no cover - dependency is declared
        raise LibraryError("kicad-python is not installed: run `pip install -e .` again") from e
    try:
        kicad = KiCad(client_name="kicad-librarian", timeout_ms=timeout_ms)
        kicad.ping()
    except Exception as e:  # noqa: BLE001 - kipy raises several connection error types
        raise LibraryError(f"{NOT_RUNNING} ({type(e).__name__}: {e})") from e
    try:
        board = kicad.get_board()
    except Exception as e:  # noqa: BLE001
        raise LibraryError(f"KiCad is running but no board is open in the PCB editor ({e})") from e
    return kicad, board


def version_info(kicad) -> dict:
    try:
        v = kicad.get_version()
        return {"kicad": v.full_version or f"{v.major}.{v.minor}.{v.patch}"}
    except Exception as e:  # noqa: BLE001
        return {"kicad": None, "error": str(e)}


# ---------------------------------------------------------------- reading footprints
def _field_text(f) -> str:
    try:
        return f.text.value
    except AttributeError:
        return ""


def footprint_record(fp, layer_name=None) -> dict:
    """Plain-dict view of a kipy FootprintInstance."""
    d = fp.definition
    lib_id = d.id
    library, name = (lib_id.library, lib_id.name) if lib_id is not None else ("", "")
    fields = {
        "Datasheet": _field_text(fp.datasheet_field),
        "Description": _field_text(fp.description_field),
    }
    try:
        from kipy.board_types import Field
        for t in d.texts:
            if isinstance(t, Field) and t.name:
                fields[t.name] = _field_text(t)
    except Exception:  # noqa: BLE001 - be lenient across kipy versions
        pass
    attrs = fp.attributes
    sheet = ""
    try:
        sheet = fp.proto.symbol_sheet_name
    except AttributeError:
        pass
    return {
        "id": str(fp.id.value) if hasattr(fp.id, "value") else str(fp.id),
        "reference": _field_text(fp.reference_field),
        "value": _field_text(fp.value_field),
        "footprint": f"{library}:{name}" if library else name,
        "fields": {k: v for k, v in fields.items() if v not in ("", "~")},
        "pads": sorted({p.number for p in d.pads if p.number}, key=_natural),
        "layer": layer_name(fp.layer) if layer_name else str(fp.layer),
        "dnp": bool(attrs.do_not_populate),
        "exclude_from_bom": bool(attrs.exclude_from_bill_of_materials),
        "not_in_schematic": bool(attrs.not_in_schematic),
        "sheet": sheet,
    }


def read_board(board) -> list[dict]:
    def layer_name(layer):
        try:
            return board.get_layer_name(layer)
        except Exception:  # noqa: BLE001
            return str(layer)
    recs = [footprint_record(fp, layer_name) for fp in board.get_footprints()]
    recs.sort(key=lambda r: _natural(r["reference"]))
    return recs


def _natural(s: str):
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", s or "") if t]


def get_field(rec: dict, key: str, cfg) -> str:
    """Logical field (mpn, manufacturer, lcsc ...) from a footprint record, any alias."""
    return SymbolInfo(name="", library="", properties=rec["fields"]).get_field(key, cfg)


def filter_refs(records: list[dict], references: list[str] | None) -> list[dict]:
    if not references:
        return records
    pats = [re.compile("^" + re.escape(r.strip()).replace(r"\*", ".*") + "$", re.I)
            for r in references if r.strip()]
    return [r for r in records if any(p.match(r["reference"]) for p in pats)]


# ---------------------------------------------------------------- checks
def library_pads(lib: Librarian, lib_id: str) -> list[str] | None:
    """Pad numbers of a library footprint, or None if it can't be found."""
    if ":" not in lib_id:
        return None
    nick, name = lib_id.split(":", 1)
    e = lib.find_entry("footprint", nick)
    if e is None:
        return None
    fl = FootprintLib(e.path, nick)
    if not fl.exists(name):
        return None
    tree = load_footprint(fl.file(name))
    return sorted({str(p[1]) for p in sexpr.find_all(tree, "pad") if len(p) > 1 and str(p[1])},
                  key=_natural)


def check_parts(lib: Librarian, records: list[dict]) -> dict:
    """Compare board footprints with the user's libraries."""
    cfg = lib.cfg
    ids = list(cfg.fields)
    by_mpn: dict[str, list[SymbolInfo]] = defaultdict(list)
    for s in lib.iter_symbols():
        m = s.get_field("mpn", cfg)
        if m:
            by_mpn[_norm(m)].append(s)
    pad_cache: dict[str, list[str] | None] = {}
    issues: list[dict] = []
    for r in records:
        if r["not_in_schematic"] or r["reference"].startswith(("#", "REF**")):
            continue  # mounting holes, logos, fiducials placed only on the board
        found: list[dict] = []
        fp = r["footprint"]
        if ":" not in fp:
            found.append({"issue": "no_library_link",
                          "detail": "footprint has no library nickname"})
        else:
            if fp not in pad_cache:
                pad_cache[fp] = library_pads(lib, fp)
            lib_pads = pad_cache[fp]
            if lib_pads is None:
                found.append({"issue": "footprint_not_in_library",
                              "detail": f"{fp} not found in the footprint library tables"})
            elif set(lib_pads) != set(r["pads"]):
                found.append({"issue": "pads_differ_from_library",
                              "detail": f"board pads {r['pads']} vs library {lib_pads}: "
                                        "footprint changed in the library; use Update Footprints "
                                        "from Library"})
        missing = [k for k in cfg.required_fields if not get_field(r, k, cfg)]
        if missing:
            found.append({"issue": "missing_fields",
                          "detail": "missing " + ", ".join(cfg.field_name(k) for k in missing)})
        mpn = get_field(r, "mpn", cfg)
        if mpn:
            syms = by_mpn.get(_norm(mpn), [])
            if not syms:
                found.append({"issue": "mpn_not_in_library",
                              "detail": f"no symbol in your libraries has MPN {mpn}"})
            else:
                s = syms[0]
                more = [cfg.field_name(k) for k in ids
                        if s.get_field(k, cfg) and not get_field(r, k, cfg)]
                if more:
                    found.append({"issue": "library_has_newer_fields",
                                  "detail": f"{s.library}:{s.name} has {', '.join(more)}; in the "
                                            "schematic run Tools > Update Symbols from Library, "
                                            "then Update PCB from Schematic",
                                  "symbol": f"{s.library}:{s.name}"})
        if found:
            issues.append({"reference": r["reference"], "value": r["value"], "footprint": fp,
                           "dnp": r["dnp"], "issues": found})
    counts: dict[str, int] = defaultdict(int)
    for i in issues:
        for x in i["issues"]:
            counts[x["issue"]] += 1
    return {"footprints_checked": len(records), "parts_with_issues": len(issues),
            "issue_counts": dict(counts), "parts": issues}


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_/.]", "", s or "").upper()


# ---------------------------------------------------------------- BOM
def bom_lines(records: list[dict], cfg) -> dict:
    """Group board footprints into BOM lines by MPN (else value + footprint)."""
    groups: dict[tuple, dict] = {}
    dnp, excluded = [], []
    for r in records:
        if r["exclude_from_bom"] or r["not_in_schematic"] or r["reference"].startswith("#"):
            excluded.append(r["reference"])
            continue
        if r["dnp"]:
            dnp.append(r["reference"])
            continue
        mpn = get_field(r, "mpn", cfg)
        key = ("mpn", _norm(mpn)) if mpn else ("vf", r["value"], r["footprint"])
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "references": [], "quantity": 0, "value": r["value"], "footprint": r["footprint"],
                "mpn": mpn, "manufacturer": get_field(r, "manufacturer", cfg),
                "part_ids": {k: get_field(r, k, cfg) for k in ("lcsc", "mouser", "digikey")},
            }
        g["references"].append(r["reference"])
        g["quantity"] += 1
        for k, v in g["part_ids"].items():
            if not v:
                g["part_ids"][k] = get_field(r, k, cfg)
    lines = sorted(groups.values(), key=lambda g: _natural(g["references"][0]))
    for g in lines:
        g["references"].sort(key=_natural)
        g["part_ids"] = {k: v for k, v in g["part_ids"].items() if v}
    return {"lines": lines, "dnp": sorted(dnp, key=_natural), "excluded": sorted(excluded, key=_natural)}


def unit_price(breaks: list[dict], qty: int) -> float | None:
    best = None
    for b in sorted(breaks, key=lambda b: b.get("qty") or 0):
        if b.get("price") is None:
            continue
        if (b.get("qty") or 0) <= qty or best is None:
            best = b["price"]
    return best


def price_lines(lines: list[dict], boards: int, lookup, max_lookups: int = 40) -> dict:
    """Add stock and pricing to BOM lines. ``lookup(part_number) -> get_part() result``."""
    total, currencies, looked, skipped = 0.0, set(), 0, []
    for g in lines:
        need = g["quantity"] * boards
        g["needed"] = need
        pn = g["mpn"] or next(iter(g["part_ids"].values()), "")
        if not pn:
            g["pricing"] = {"status": "no part number"}
            continue
        if looked >= max_lookups:
            skipped.append(g["references"][0])
            g["pricing"] = {"status": "skipped (lookup limit)"}
            continue
        looked += 1
        res = lookup(pn)
        part = res.get("part")
        if not part:
            g["pricing"] = {"status": "not found", "errors": res.get("errors") or None}
            continue
        offers = []
        for o in part.get("offers") or []:
            qty = max(need, o.get("moq") or 0)
            up = unit_price(o.get("price_breaks") or [], qty)
            cur = next((b.get("currency") for b in o.get("price_breaks") or [] if b.get("currency")), "")
            offers.append({"source": o["source"], "sku": o["sku"], "stock": o.get("stock"),
                           "in_stock": o.get("stock") is not None and o["stock"] >= need,
                           "unit_price": up, "currency": cur,
                           "line_price": round(up * qty, 4) if up is not None else None,
                           "moq": o.get("moq"), "url": o.get("url") or None})
        stocked = [o for o in offers if o["in_stock"] and o["line_price"] is not None]
        best = min(stocked, key=lambda o: o["line_price"]) if stocked else None
        g["pricing"] = {"status": "ok" if best else "no offer with enough stock",
                        "lifecycle": part.get("lifecycle") or None, "best": best, "offers": offers}
        if best:
            total += best["line_price"]
            currencies.add(best["currency"] or "?")
    return {"lookups": looked, "skipped_lines": skipped,
            "total_best_price": round(total, 2), "currencies": sorted(currencies)}


# ---------------------------------------------------------------- selection
def select_refs(board, references: list[str]) -> dict:
    fps = board.get_footprints()
    pats = filter_refs([{"reference": _field_text(f.reference_field), "f": f} for f in fps], references)
    chosen = [p["f"] for p in pats]
    board.clear_selection()
    if chosen:
        board.add_to_selection(chosen)
    return {"selected": sorted((_field_text(f.reference_field) for f in chosen), key=_natural),
            "not_found": [r for r in references
                          if not filter_refs([{"reference": p["reference"]} for p in pats], [r])]}
