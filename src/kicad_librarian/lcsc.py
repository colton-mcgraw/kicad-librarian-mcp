"""LCSC / JLCPCB: part search and import of EasyEDA symbol + footprint + 3D model.

Search uses the community jlcsearch index (no key). Import shells out to the
``easyeda2kicad`` command-line tool (AGPL-3.0, run as a separate program) and
then merges its output into the user's category libraries.

Both use unofficial endpoints that can change without notice.
"""

from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

from . import sexpr
from .classify import classify, confident
from .config import FIELD_ALIASES, to_kicad_uri
from .footprints import FootprintLib, load_footprint, set_models
from .kicad_cli import check_symbol_lib, find_kicad_cli, upgrade_footprint_lib, upgrade_symbol_lib
from .library import Librarian, LibraryError
from .runtime import module_cmd
from .symbols import SymbolLib, rename_symbol, safe_symbol_name, set_property

JLCSEARCH_URL = "https://jlcsearch.tscircuit.com/components/list.json"
USER_AGENT = "kicad-librarian-mcp"
LCSC_RE = re.compile(r"^C\d+$", re.I)


_CJK_PAREN = re.compile(r"\s*[(\uff08][^)\uff09]*[\u3000-\u9fff\uff00-\uffef][^)\uff09]*[)\uff09]")


def clean_manufacturer(name: str) -> str:
    """'onsemi(安森美)' -> 'onsemi'; leaves 'AMS(Advanced Monolithic Systems)' alone."""
    return _CJK_PAREN.sub("", name or "").strip()


def normalize_lcsc_id(s: str) -> str:
    s = s.strip().upper()
    if s.isdigit():
        s = "C" + s
    if not LCSC_RE.match(s):
        raise ValueError(f"not an LCSC part number: {s!r} (expected like C2040)")
    return s


def _get_json(url: str, timeout: int = 20) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed https host
        return json.loads(r.read().decode("utf-8"))


def _normalize_hit(c: dict) -> dict:
    lcsc = c.get("lcsc") or c.get("lcsc_id") or c.get("lcscPart") or ""
    if isinstance(lcsc, int) or (isinstance(lcsc, str) and lcsc.isdigit()):
        lcsc = f"C{lcsc}"
    return {
        "lcsc": lcsc,
        "mpn": c.get("mfr") or c.get("mpn") or "",
        "manufacturer": c.get("manufacturer") or c.get("brand") or "",
        "package": c.get("package") or "",
        "description": c.get("description") or "",
        "stock": c.get("stock"),
        "price_usd": c.get("price") if not isinstance(c.get("price"), list) else c.get("price"),
        "basic_part": c.get("is_basic", c.get("basic")),
        "preferred_part": c.get("is_preferred"),
        "category": c.get("category") or c.get("subcategory") or "",
        "source": "jlcsearch",
    }


def search(query: str, limit: int = 20, base_url: str = JLCSEARCH_URL) -> list[dict]:
    url = base_url + "?" + urllib.parse.urlencode({"search": query, "limit": limit})
    data = _get_json(url)
    rows = data.get("components", []) if isinstance(data, dict) else data
    return [_normalize_hit(c) for c in rows[:limit] if isinstance(c, dict)]


# --------------------------------------------------------------------- import

def run_easyeda2kicad(lcsc_id: str, out_base: Path, timeout: int = 180) -> str:
    """Run the converter; returns its log. Output: <out_base>.kicad_sym/.pretty/.3dshapes."""
    cmd = [*module_cmd("easyeda2kicad"), "--full", "--overwrite",
           "--lcsc_id", lcsc_id, "--output", str(out_base) + ".kicad_sym"]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, cwd=str(out_base.parent), env=env)
    log = (p.stdout + p.stderr).strip()
    if p.returncode != 0 or not Path(str(out_base) + ".kicad_sym").exists():
        raise LibraryError(f"easyeda2kicad failed for {lcsc_id}:\n{log[-3000:]}")
    return log


def _rename_field(node: list, old: str, new: str) -> None:
    if old == new:
        return
    for p in sexpr.find_all(node, "property"):
        if str(p[1]) == old:
            if any(str(q[1]) == new for q in sexpr.find_all(node, "property")):
                node.remove(p)  # target already present
            else:
                p[1] = new
            return


def import_part(lib: Librarian, lcsc_id: str, category: str | None = None,
                overwrite: bool = False, dry_run: bool = False,
                converted_dir: Path | None = None, enrich: bool = True) -> dict:
    """Import an LCSC part into the category libraries.

    ``converted_dir`` lets tests (or a retry) supply existing converter output
    (files named ``import.kicad_sym`` / ``import.pretty`` / ``import.3dshapes``).
    """
    cfg = lib.cfg
    lcsc_id = normalize_lcsc_id(lcsc_id)
    existing = lib.find_by_field("lcsc", lcsc_id)
    if existing and not overwrite:
        return {"status": "already_in_library",
                "matches": [s.as_dict(cfg) for s in existing]}
    if cfg.library_root is None:
        raise LibraryError("library_root is not set in the librarian config; cannot import")

    with tempfile.TemporaryDirectory(prefix="librarian-") as td:
        tmp = Path(td)
        if converted_dir is not None:
            for p in Path(converted_dir).iterdir():
                (shutil.copytree if p.is_dir() else shutil.copy2)(p, tmp / p.name)
            log = "(using supplied converter output)"
        else:
            log = run_easyeda2kicad(lcsc_id, tmp / "import")
        sym_file = tmp / "import.kicad_sym"
        fp_dir = tmp / "import.pretty"
        models_dir = tmp / "import.3dshapes"

        notes: list[str] = []
        cli = find_kicad_cli(cfg)
        if cli:
            ok, out = upgrade_symbol_lib(cli, sym_file, tmp / "up.kicad_sym")
            if ok:
                sym_file = tmp / "up.kicad_sym"
            else:
                notes.append(f"kicad-cli sym upgrade failed, using raw converter output: {out[-300:]}")
            if fp_dir.exists():
                ok, out = upgrade_footprint_lib(cli, fp_dir, tmp / "up.pretty")
                if ok:
                    fp_dir = tmp / "up.pretty"
                else:
                    notes.append(f"kicad-cli fp upgrade failed: {out[-300:]}")
        else:
            notes.append("kicad-cli not found: imported files keep the converter's file format")

        src = SymbolLib.load(sym_file, "import")
        nodes = src.symbol_nodes()
        if not nodes:
            raise LibraryError(f"converter produced no symbol for {lcsc_id}")
        node = nodes[0]
        info = src.info(node)

        # normalise field names to the user's convention
        for key in ("lcsc", "mpn", "manufacturer"):
            target = cfg.field_name(key)
            for alias in FIELD_ALIASES[key]:
                _rename_field(node, alias, target)
        set_property(node, cfg.field_name("lcsc"), lcsc_id)
        info = src.info(node)
        mpn = info.get_field("mpn", cfg)
        manufacturer = clean_manufacturer(info.get_field("manufacturer", cfg))
        if manufacturer and manufacturer != info.get_field("manufacturer", cfg):
            set_property(node, cfg.field_name("manufacturer"), manufacturer)
            info = src.info(node)

        if mpn and not overwrite:
            dup = lib.find_by_field("mpn", mpn)
            if dup:
                return {"status": "already_in_library", "reason": f"MPN {mpn} exists",
                        "matches": [s.as_dict(cfg) for s in dup],
                        "hint": "use enrich_symbol or update_symbol_fields to add the LCSC number to it"}

        suggestions = classify(cfg.categories, description=info.description,
                               keywords=info.keywords, value=info.properties.get("Value", ""),
                               reference=info.properties.get("Reference", ""), name=info.name,
                               existing_libraries=[e.nickname for e in lib.user_entries("symbol")])
        if category is None:
            if not confident(suggestions):
                return {"status": "needs_category", "lcsc": lcsc_id, "mpn": mpn,
                        "description": info.description, "suggestions": suggestions[:5],
                        "existing_categories": sorted(e.nickname for e in lib.user_entries("symbol"))}
            category = suggestions[0]["category"]

        new_name = safe_symbol_name(mpn) if (cfg.symbol_naming == "mpn" and mpn) else info.name
        rename_symbol(node, new_name)

        # footprint
        fp_files = sorted(fp_dir.glob("*.kicad_mod")) if fp_dir.exists() else []
        fp_plan = None
        model_map: dict[str, str] = {}
        models_dest = cfg.library_root / cfg.models_subdir / f"{category}.3dshapes"
        if fp_files:
            fp_file = fp_files[0]
            fp_name = fp_file.stem
            fp_tree = load_footprint(fp_file)
            for m in sexpr.find_all(fp_tree, "model"):
                old = str(m[1])
                fname = Path(old.replace("\\", "/")).name
                model_map[old] = to_kicad_uri(models_dest / fname, cfg)
            set_models(fp_tree, model_map)
            fp_plan = {"name": fp_name, "library": category, "action": "add"}
            target_fp = lib.find_entry("footprint", category)
            if target_fp and (target_fp.path / f"{fp_name}.kicad_mod").exists():
                if overwrite:
                    fp_plan["action"] = "overwrite"
                else:
                    fp_plan["action"] = "keep_existing"
            set_property(node, "Footprint", f"{category}:{fp_name}", hidden=True)
        else:
            notes.append("no footprint produced by converter")

        plan = {
            "lcsc": lcsc_id, "mpn": mpn, "manufacturer": manufacturer,
            "symbol": f"{category}:{new_name}", "category": category,
            "category_suggestions": suggestions[:3],
            "footprint": fp_plan,
            "models": sorted(set(model_map.values())),
            "description": info.description,
        }
        if dry_run:
            plan.update(status="dry_run",
                        libraries=lib.ensure_category_libs(category, dry_run=True)["actions"],
                        notes=notes)
            return plan

        libs = lib.ensure_category_libs(category)
        sym_lib = lib.symbol_lib(category)
        lib.require_writable(lib.entry("symbol", category))
        if fp_plan and fp_plan["action"] != "keep_existing":
            fp_e = lib.entry("footprint", category)
            lib.require_writable(fp_e)
            FootprintLib(fp_e.path, category).write(fp_plan["name"], fp_tree, cfg.library_root)
        if models_dir.exists() and model_map:
            models_dest.mkdir(parents=True, exist_ok=True)
            for f in models_dir.iterdir():
                d = models_dest / f.name
                if not d.exists() or overwrite:
                    shutil.copy2(f, d)
                elif not filecmp.cmp(f, d, shallow=False):
                    notes.append(f"3D model {f.name} already exists with different content; kept existing")
        sym_lib.add_symbol(node, overwrite=overwrite)
        lib.save_symbol_lib(sym_lib)
        check = check_symbol_lib(cfg, sym_lib.path)
        enrichment = None
        if enrich:
            try:
                from .parts import enrich_symbol
                enrichment = enrich_symbol(lib, f"{category}:{new_name}", dry_run=False)
            except Exception as e:  # noqa: BLE001 - enrichment is best effort
                enrichment = {"status": "failed", "error": f"{type(e).__name__}: {e}"}
        plan.update(status="imported", libraries=libs["actions"], validation=check,
                    enrichment=enrichment,
                    notes=notes + [libs.get("kicad_note") or
                                   "The part shows up in KiCad the next time the symbol chooser or "
                                   "footprint browser is opened; no restart needed."],
                    converter_log=log[-1000:])
        return plan
