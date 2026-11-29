"""MCP server entry point: exposes library tools to Claude over stdio."""

from __future__ import annotations

import functools
import os
import logging
import sys
import traceback
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__, lcsc
from .audit import audit
from .distributors import available_sources, get_part as dist_get_part, search_parts as dist_search
from .parts import download_pdf, enrich_symbol as do_enrich, match_part as do_match, read_pdf_text
from .classify import classify
from .config import kicad_config_dir, load_config, root_var_defined
from .kicad_cli import check_footprint_lib, check_symbol_lib, find_kicad_cli
from .library import Librarian, LibraryError
from .runtime import setup_command
from .search import search_footprints, search_symbols
from .symbols import pin_list
from . import create as creator
from . import live
from . import projects
from .kicad_cli import check_board_file

INSTRUCTIONS = """\
Tools for managing the user's KiCad 10 part libraries (symbols, footprints, 3D models).

Ground rules:
- The server only writes to libraries under the configured library_root. KiCad's
  stock libraries are read-only.
- Before importing or creating a part, search the user's libraries first
  (find_part by MPN / distributor number, then search_library) to avoid duplicates.
- Libraries are organised one per category. Use classify_part, or the category
  suggestions returned by import_from_lcsc, and ask the user when unsure.
- Every part should carry MPN, Manufacturer and distributor part numbers
  (LCSC, Mouser, DigiKey) as symbol fields.
- Typical flow for "add part X": match_part -> get_part (all distributors) ->
  import_from_lcsc if LCSC has it, otherwise create/reuse symbol + footprint ->
  enrich_symbol to fill distributor numbers. Use fetch_datasheet to check pinouts.
- Parts not on LCSC: read the pin table and package drawing with fetch_datasheet, then
  create_symbol and create_footprint (dry run first, show the user the pin layout and pad
  table). Prefer an existing KiCad stock footprint (search_library kind=footprint
  scope=all) over generating one; link stock 3D models with set_footprint_model.
- get_symbol returns pin_list: compare it to the datasheet's pinout when asked to check a part.
- Prefer dry_run=True first for imports and enrichment and show the user the plan.
- Mouser allows 1,000 calls/day: don't loop search_parts over many parts needlessly.
- Every write is backed up under <library_root>/.librarian-backups/.
- KiCad 10 has no API to reload libraries. New parts in an existing library show up
  when the symbol chooser / footprint browser is reopened. A newly registered library
  needs a KiCad restart: relay the kicad_note returned by the tool. If library_status
  reports unregistered libraries (KiCad overwrote its table), offer register_libraries.
- Live board tools (board_status, board_parts, check_board, board_bom, select_board_parts)
  read the board open in KiCad's PCB editor over the IPC API (KiCad 10 has no schematic API).
  Board footprints carry the schematic fields after Update PCB from Schematic. Use check_board
  to find parts missing MPN/manufacturer, footprints that changed in the library, and parts
  whose library symbol has newer fields; select_board_parts highlights them for the user.
  board_bom(pricing=True) looks up every line at the distributors: mind Mouser's daily limit.
- Project setup: profiles (list_profiles/get_profile) hold design rules, presets, net
  classes, stackup, text variables and custom DRC rules; starters exist for JLCPCB and
  PCBWay. compare_project shows differences, apply_profile writes them (dry run first),
  new_project starts a project, save_template makes a KiCad template. Settings are written
  to the project files only while the project is closed in KiCad; sections KiCad's API can
  set are applied live when it's open. Fab limits change: when building a profile from a fab,
  read its current capabilities page and cite it in `source`.
"""

mcp = MCPServer("kicad-librarian", instructions=INSTRUCTIONS, version=__version__)


log = logging.getLogger("kicad_librarian")


def tool(fn=None, *, read_only: bool = False, destructive: bool = False,
         idempotent: bool = False, open_world: bool = False):
    """Register a tool with its MCP hints; turn unexpected crashes into readable errors.

    read_only:   changes nothing the user would notice (response caches don't count)
    destructive: may replace or remove existing data (always backed up first);
                 False on a writing tool means it only adds
    idempotent:  calling it again with the same arguments changes nothing more
    open_world:  talks to a distributor or downloads a file

    Without the wrapper the SDK reports only "Error executing tool <name>", which
    hides the cause from Claude and the user.
    """
    hints = ToolAnnotations(read_only_hint=read_only,
                            destructive_hint=destructive and not read_only,
                            idempotent_hint=idempotent or read_only,
                            open_world_hint=open_world)

    def register(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("tool %s failed", fn.__name__)
                tb = traceback.extract_tb(exc.__traceback__)
                where = "; ".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in tb[-4:])
                raise ToolError(f"{type(exc).__name__}: {exc} (at {where})") from exc

        return mcp.tool(annotations=hints)(wrapper)

    return register(fn) if fn is not None else register


def _lib(project_dir: str | None = None) -> Librarian:
    return Librarian(load_config(), Path(project_dir) if project_dir else None)


def _split_id(lib_id: str) -> tuple[str, str]:
    if ":" not in lib_id:
        raise LibraryError(f"expected 'Library:Name', got {lib_id!r}")
    a, b = lib_id.split(":", 1)
    return a, b


@tool(read_only=True)
def library_status() -> dict:
    """Show configuration: where libraries and KiCad settings are, and whether writes are enabled.
    Call this first in a session."""
    cfg = load_config()
    lib = Librarian(cfg)
    user_sym = lib.user_entries("symbol")
    warnings = []
    if cfg.library_root_var and not root_var_defined(cfg):
        uses = [e.nickname for e in lib.entries if "${" + cfg.library_root_var + "}" in e.uri]
        warnings.append(
            f"KiCad path variable {cfg.library_root_var} is not defined, so KiCad cannot load "
            f"libraries registered with it ({', '.join(uses) or 'none yet'}). Add it in KiCad under "
            f"Preferences > Configure Paths with the value {cfg.library_root}, then restart KiCad. "
            "Until then new libraries are registered with absolute paths.")
    for e in lib.entries:
        if not e.path.exists():
            warnings.append(f"{e.kind} library '{e.nickname}' points to a missing path: {e.uri}")
    unregistered = lib.unregistered_libraries()
    if unregistered:
        warnings.append(
            "Libraries under library_root are not in KiCad's library tables (KiCad may have "
            "overwritten the table while it was open): "
            + ", ".join(f"{u['kind']} '{u['nickname']}'" for u in unregistered)
            + ". register_libraries adds them back.")
    if cfg.library_root is None:
        warnings.append(
            "library_root is not set, so nothing can be written. Ask the user to run the setup "
            f"once in a terminal: {setup_command()}")
    if cfg.library_root and not user_sym:
        warnings.append(f"No registered symbol libraries are under library_root ({cfg.library_root}).")
    return {
        "warnings": warnings,
        "version": __version__,
        "server_reloads": max(0, int(os.environ.get("KICAD_LIBRARIAN_GENERATION", "1")) - 1),
        "config_file": str(cfg.config_path),
        "config_exists": bool(cfg.config_path and cfg.config_path.exists()),
        "library_root": str(cfg.library_root) if cfg.library_root else None,
        "writes_enabled": cfg.library_root is not None,
        "library_root_var": cfg.library_root_var,
        "kicad_version": cfg.kicad_version,
        "kicad_config_dir": str(kicad_config_dir(cfg.kicad_version)),
        "kicad_cli": find_kicad_cli(cfg),
        "field_names": cfg.fields,
        "required_fields": cfg.required_fields,
        "user_symbol_libraries": [e.nickname for e in user_sym],
        "distributors": available_sources(cfg),
        "categories_configured": sorted(cfg.categories),
    }


@tool(read_only=True)
def list_libraries(kind: Literal["symbol", "footprint", "both"] = "both",
                   scope: Literal["user", "all"] = "user",
                   project_dir: str | None = None) -> list[dict]:
    """List libraries from KiCad's global (and optionally a project's) library tables.
    scope='user' = the user's own libraries (under library_root); 'all' includes KiCad's stock ones."""
    lib = _lib(project_dir)
    kinds = ["symbol", "footprint"] if kind == "both" else [kind]
    if scope == "user":
        ents = [e for k in kinds for e in lib.user_entries(k)]
    else:
        ents = [e for e in lib.entries if e.kind in kinds]
    out = []
    for e in ents:
        d = e.as_dict()
        d["writable"] = lib.is_writable(e)
        d["exists"] = e.path.exists()
        out.append(d)
    return out


@tool(read_only=True)
def search_library(query: str, kind: Literal["symbol", "footprint"] = "symbol",
                   scope: Literal["user", "all"] = "user", limit: int = 25,
                   project_dir: str | None = None) -> list[dict]:
    """Keyword search over symbols (name, MPN, distributor numbers, value, keywords, description)
    or footprints (name, tags, description). All words must match."""
    lib = _lib(project_dir)
    if kind == "symbol":
        return search_symbols(lib, query, scope, limit)
    return search_footprints(lib, query, scope, limit)


@tool(read_only=True)
def find_part(mpn: str | None = None, lcsc: str | None = None, mouser: str | None = None,
              digikey: str | None = None) -> list[dict]:
    """Exact lookup in the user's libraries by MPN or distributor part number
    (ignores case, spaces and dashes). Use before adding a part to avoid duplicates."""
    lib = _lib()
    seen, out = set(), []
    for key, val in (("mpn", mpn), ("lcsc", lcsc), ("mouser", mouser), ("digikey", digikey)):
        if val:
            for s in lib.find_by_field(key, val):
                k = (s.library, s.name)
                if k not in seen:
                    seen.add(k)
                    d = s.as_dict(lib.cfg)
                    d["matched_on"] = key
                    out.append(d)
    return out


@tool(read_only=True)
def get_symbol(lib_id: str) -> dict:
    """Full details of one symbol, e.g. lib_id='Power:TPS62130'."""
    lib = _lib()
    nick, name = _split_id(lib_id)
    sl = lib.symbol_lib(nick)
    info = sl.get(name)
    if info is None:
        raise LibraryError(f"{lib_id} not found")
    d = info.as_dict(lib.cfg)
    d["all_properties"] = info.properties
    d["pin_list"] = pin_list(sl.node(name))
    fp = info.properties.get("Footprint", "")
    d["footprint_exists"] = lib.footprint_exists(fp) if fp else False
    return d


@tool(destructive=True, idempotent=True)
def update_symbol_fields(lib_id: str, fields: dict[str, str],
                         remove: list[str] | None = None) -> dict:
    """Set symbol fields. Keys may be logical names (mpn, manufacturer, lcsc, mouser, digikey),
    which map to the user's configured field names, or literal property names
    (e.g. 'Datasheet', 'Description', 'Value', 'ki_keywords'). Empty-string values are allowed.
    `remove` deletes properties by literal name. Backs up the library first."""
    lib = _lib()
    nick, name = _split_id(lib_id)
    lib.require_writable(lib.entry("symbol", nick))
    sl = lib.symbol_lib(nick)
    changes = {}
    for key, val in fields.items():
        prop = lib.cfg.field_name(key) if key in lib.cfg.fields else key
        visible = prop in ("Reference", "Value")
        changes[prop] = sl.set_property(name, prop, str(val), hidden=not visible)
    for prop in remove or []:
        if prop in ("Reference", "Value", "Footprint", "Datasheet"):
            raise LibraryError(f"refusing to remove mandatory property {prop}")
        changes[prop] = "removed" if sl.remove_property(name, prop) else "not_present"
    if any(v != "unchanged" and v != "not_present" for v in changes.values()):
        lib.save_symbol_lib(sl)
    return {"symbol": lib_id, "changes": changes}


@tool(read_only=True)
def classify_part(description: str = "", keywords: str = "", value: str = "",
                  reference: str = "", distributor_category: str = "") -> list[dict]:
    """Suggest which category library a part belongs in. Pass whatever is known; the
    distributor's category (e.g. 'Power Management ICs > DC-DC Converters') is the strongest signal."""
    lib = _lib()
    return classify(lib.cfg.categories, description=description, keywords=keywords, value=value,
                    reference=reference, distributor_category=distributor_category,
                    existing_libraries=[e.nickname for e in lib.user_entries("symbol")])


@tool(read_only=True)
def audit_libraries(library: str | None = None, check_categories: bool = True) -> dict:
    """Check the user's libraries for missing MPN/manufacturer/distributor numbers, missing or
    broken footprints, missing datasheets, duplicate MPNs and parts that look mis-categorised."""
    return audit(_lib(), library, check_categories)


@tool(idempotent=True)
def create_category_library(category: str, dry_run: bool = False) -> dict:
    """Create a symbol library and footprint library for a new category under library_root
    and register both in KiCad's global library tables. KiCad must be restarted to see them."""
    if not category.replace("_", "").replace("-", "").isalnum():
        raise LibraryError("category names may contain only letters, digits, '_' and '-'")
    return _lib().ensure_category_libs(category, dry_run=dry_run)


@tool(idempotent=True)
def register_libraries(dry_run: bool = True) -> dict:
    """Register libraries that exist under library_root but are missing from KiCad's global
    library tables (library_status lists them). Dry run by default."""
    return _lib().register_libraries(dry_run=dry_run)


@tool(destructive=True)
def move_symbol(lib_id: str, target_library: str, create_library: bool = False) -> dict:
    """Move a symbol to another (category) symbol library. The footprint link is unchanged.
    Schematics that use the old lib_id keep their embedded copy; KiCad's 'Change Symbols'
    or symbol-library-link remapping can update them later."""
    lib = _lib()
    nick, name = _split_id(lib_id)
    if nick == target_library:
        return {"status": "unchanged"}
    src_e = lib.entry("symbol", nick)
    lib.require_writable(src_e)
    if lib.find_entry("symbol", target_library) is None:
        if not create_library:
            raise LibraryError(f"no library '{target_library}'; pass create_library=True to create it")
        lib.ensure_category_libs(target_library)
    dst_e = lib.entry("symbol", target_library)
    lib.require_writable(dst_e)
    src = lib.symbol_lib(nick)
    dst = lib.symbol_lib(target_library)
    if dst.node(name) is not None:
        raise LibraryError(f"{target_library}:{name} already exists")
    node = src.node(name)
    if node is None:
        raise LibraryError(f"{lib_id} not found")
    parent = None
    ext = [x for x in node if isinstance(x, list) and x and x[0] == "extends"]
    if ext:
        parent = str(ext[0][1])
        if dst.node(parent) is None:
            raise LibraryError(f"{name} extends {parent}; move {parent} first")
    src.remove_symbol(name)
    dst.add_symbol(node)
    lib.save_symbol_lib(dst)  # write destination first: never lose the symbol
    lib.save_symbol_lib(src)
    return {"status": "moved", "from": lib_id, "to": f"{target_library}:{name}"}


@tool(read_only=True)
def validate_library(library: str, kind: Literal["symbol", "footprint"] = "symbol") -> dict:
    """Check that KiCad can load a library, using kicad-cli (re-saves to a temp file)."""
    lib = _lib()
    e = lib.entry(kind, library)
    if kind == "symbol":
        return check_symbol_lib(lib.cfg, e.path)
    return check_footprint_lib(lib.cfg, e.path)


@tool(read_only=True, open_world=True)
def search_lcsc(query: str, limit: int = 20) -> list[dict]:
    """Search LCSC/JLCPCB parts (stock, price, package, basic/extended) via the public
    jlcsearch index. No API key needed."""
    return lcsc.search(query, limit)


@tool(destructive=True, open_world=True)
def import_from_lcsc(lcsc_id: str, category: str | None = None, dry_run: bool = True,
                     overwrite: bool = False) -> dict:
    """Import an LCSC part (symbol, footprint, 3D model from EasyEDA) into the user's category
    library. Checks for duplicates by LCSC number and MPN first. If category is omitted, it is
    chosen automatically when clear, otherwise suggestions are returned. After importing, it
    fills description, manufacturer datasheet and Mouser/DigiKey numbers from the configured
    distributors. Defaults to a dry run: show the plan to the user, then call again with
    dry_run=False."""
    return lcsc.import_part(_lib(), lcsc_id, category, overwrite=overwrite, dry_run=dry_run)


Source = Literal["lcsc", "mouser", "digikey"]


@tool(read_only=True, open_world=True)
def search_parts(query: str, sources: list[Source] | None = None, limit: int = 10) -> dict:
    """Search LCSC, Mouser and DigiKey at once (only the configured ones) by keyword or part
    number. Results are merged by MPN: one record per part with description, datasheet,
    parameters, and an offer (part number, stock, price breaks) per distributor."""
    return dist_search(load_config(), query, sources, limit)


@tool(read_only=True, open_world=True)
def get_part(part_number: str, sources: list[Source] | None = None) -> dict:
    """Exact lookup of one part by MPN or any distributor part number (e.g. 'C46220',
    '863-NCP1608BDR2G', 'NCP1608BDR2GOSCT-ND'), merged across distributors, with full
    parametric data and the manufacturer datasheet URL when available."""
    return dist_get_part(load_config(), part_number, sources)


@tool(read_only=True)
def match_part(mpn: str = "", lcsc: str = "", mouser: str = "", digikey: str = "") -> dict:
    """Is this part already in the user's libraries? Exact match on MPN or distributor
    numbers, otherwise symbols with a closely related MPN (packaging / grade variants).
    verdict: in_library | possible_variant | not_found."""
    return do_match(_lib(), mpn, lcsc, mouser, digikey)


@tool(destructive=True, open_world=True)
def enrich_symbol(lib_id: str, dry_run: bool = True, overwrite: bool = False,
                  sources: list[Source] | None = None) -> dict:
    """Fill a symbol's Manufacturer, Description, Datasheet and LCSC/Mouser/DigiKey numbers
    from distributor data, looked up by its MPN. Only empty fields (and placeholder datasheet
    links) are filled unless overwrite=True. Dry run by default: show the changes first."""
    return do_enrich(_lib(), lib_id, overwrite=overwrite, dry_run=dry_run, sources=sources)


@tool(read_only=True, open_world=True)
def fetch_datasheet(url: str = "", part_number: str = "", pages: str = "1-5",
                    max_chars: int = 30000) -> dict:
    """Download a datasheet PDF (by URL, or found via get_part for a part number), cache it
    locally, and return the text of the requested pages (e.g. '1-3,8'). Use it to read pinouts,
    package drawings and specs when creating or checking a part."""
    cfg = load_config()
    if not url:
        if not part_number:
            raise LibraryError("give a url or a part_number")
        found = dist_get_part(cfg, part_number)
        part = found["part"]
        if not part or not part.get("datasheet"):
            raise LibraryError(f"no datasheet URL found for {part_number}: {found.get('errors') or ''}")
        url = part["datasheet"]
    path = download_pdf(url, cfg.cache_dir or Path.home() / ".kicad-librarian-cache")
    out = read_pdf_text(path, pages, max_chars)
    out.update(url=url, path=str(path))
    return out


@tool(destructive=True)
def create_symbol(library: str, name: str, pins: list[dict], reference: str = "U",
                  value: str | None = None, footprint: str = "", datasheet: str = "",
                  description: str = "", keywords: str = "", fields: dict[str, str] | None = None,
                  dry_run: bool = True, overwrite: bool = False) -> dict:
    """Create a box symbol from a pin table, e.g. read from the datasheet with fetch_datasheet.

    pins: [{"number": "1", "name": "FB", "type": "input", "side": "left"}, ...]
    type: input, output, bidirectional, tri_state, passive, power_in, power_out,
          open_collector, open_emitter, no_connect, unspecified, free
    side (optional): left, right, top, bottom. Without it, supplies go top, grounds bottom,
          inputs left, outputs right, the rest balanced by pin number.
    fields: extra properties, e.g. {"mpn": "...", "manufacturer": "..."} (logical names map to
          the user's configured field names). The symbol is named after `name` (use the MPN).
    Dry run by default: returns the layout so it can be reviewed before writing."""
    return creator.create_symbol(_lib(), library, name, pins, reference=reference, value=value,
                                 footprint=footprint, datasheet=datasheet, description=description,
                                 keywords=keywords, fields=fields or {}, dry_run=dry_run,
                                 overwrite=overwrite)


@tool(destructive=True)
def create_footprint(library: str, package: Literal["gullwing", "sot23", "nolead", "chip", "header"],
                     params: dict, name: str | None = None, model: str | None = None,
                     dry_run: bool = True, overwrite: bool = False) -> dict:
    """Generate a footprint from package-drawing dimensions (mm, nominal values) using
    IPC-7351 nominal land math. First check search_library(kind='footprint', scope='all'):
    KiCad's stock footprints are preferred when one matches.

    package / params:
      gullwing (SOIC/SOP/SSOP/TSSOP/MSOP): pins, pitch, span (lead tip to tip, 'E'),
               body_length ('D'), body_width ('E1'), lead_length ('L'), lead_width ('b'),
               exposed_pad [w, h] optional
      sot23:   pins (3/5/6), optional pitch, span, body_length, body_width, lead_length, lead_width
      nolead (QFN/DFN/SON): pins, pitch, body_length, body_width, terminal_length ('L'),
               terminal_width ('b'), sides (4=QFN, 2=DFN), exposed_pad [w, h] optional
      chip:    size ('0402', '0603', ...) or length, width, terminal_length; prefix (R/C/L/D)
      header:  pins, rows (1/2), pitch (2.54), drill, pad
    model: optional 3D model path, e.g. '${KICAD10_3DMODEL_DIR}/Package_SO.3dshapes/SOIC-8_3.9x4.9mm_P1.27mm.step'.
    Dry run by default: returns pad positions/sizes for review."""
    return creator.create_footprint(_lib(), library, package, params, name=name, model=model,
                                    dry_run=dry_run, overwrite=overwrite)


@tool(destructive=True, idempotent=True)
def set_footprint_model(footprint: str, model: str, offset: list[float] | None = None,
                        rotate: list[float] | None = None, replace: bool = True) -> dict:
    """Attach a 3D model (.step/.wrl path, ${VARS} allowed) to a footprint in the user's
    libraries, e.g. footprint='Power:SOIC-8_...'. replace=True removes existing models."""
    return creator.set_footprint_model(_lib(), footprint, model, offset, rotate, replace)


# ------------------------------------------------------------------ live board (IPC API)
@tool(read_only=True)
def board_status() -> dict:
    """Check the connection to the running KiCad and report the open board."""
    kicad, board = live.connect()
    recs = live.read_board(board)
    return {**live.version_info(kicad), "board": board.name, "footprints": len(recs)}


@tool(read_only=True)
def board_parts(references: list[str] | None = None) -> dict:
    """List the footprints on the open board with their fields (MPN, Manufacturer,
    distributor numbers ...), library footprint, pads and DNP/BOM flags.
    references: optional filter, wildcards allowed, e.g. ["U*", "R1"]."""
    _, board = live.connect()
    recs = live.filter_refs(live.read_board(board), references)
    cfg = load_config()
    for r in recs:
        r["part_ids"] = {k: v for k in cfg.fields if (v := live.get_field(r, k, cfg))}
    return {"board": board.name, "count": len(recs), "parts": recs}


@tool(read_only=True)
def check_board(references: list[str] | None = None) -> dict:
    """Check the open board's parts against the user's libraries: footprints missing from the
    library tables or changed since placement (pad mismatch), missing MPN/Manufacturer, MPNs
    with no symbol in the libraries, and library symbols that have fields the board lacks."""
    _, board = live.connect()
    recs = live.filter_refs(live.read_board(board), references)
    return {"board": board.name, **live.check_parts(_lib(), recs)}


@tool(read_only=True, open_world=True)
def board_bom(boards: int = 1, pricing: bool = False, sources: list[Source] | None = None,
              max_lookups: int = 40) -> dict:
    """Bill of materials of the open board, grouped by MPN (else value + footprint), with
    distributor part numbers. pricing=True adds stock and price for `boards` boards from
    each distributor and picks the cheapest in-stock offer per line (one lookup per line,
    cached for a day; at most max_lookups)."""
    if boards < 1:
        raise LibraryError("boards must be at least 1")
    _, board = live.connect()
    cfg = load_config()
    out = {"board": board.name, "boards": boards, **live.bom_lines(live.read_board(board), cfg)}
    if pricing:
        out["pricing_summary"] = live.price_lines(
            out["lines"], boards, lambda pn: dist_get_part(cfg, pn, sources), max_lookups)
    return out


@tool(idempotent=True)
def select_board_parts(references: list[str]) -> dict:
    """Select footprints in the PCB editor (replacing the current selection) so the user can
    see them, e.g. the parts check_board flagged. Wildcards allowed: ["U*", "C12"]."""
    _, board = live.connect()
    return live.select_refs(board, references)


# ------------------------------------------------------------------ project setup profiles
@tool(read_only=True)
def list_profiles() -> list[dict]:
    """Project setup profiles: built-in fab starters (JLCPCB, PCBWay) and the user's own."""
    return projects.list_profiles()


@tool(read_only=True)
def get_profile(name: str) -> dict:
    """Full contents of a profile: board/stackup, design rules, presets, net classes,
    defaults, text variables, custom DRC rules. All lengths in mm."""
    return projects.load_profile(name)


@tool(destructive=True)
def save_profile(profile: dict, overwrite: bool = False) -> dict:
    """Save a profile to the user's profile folder. Shape (all lengths mm):
    {name, description, source,
     board: {copper_layers, thickness, copper_outer_um, copper_inner_um, finish, mask_color,
             silk_color, stackup: [{type: core|prepreg, thickness, material, epsilon_r}]},
     rules: {min_clearance, min_track_width, min_via_diameter, min_through_hole_diameter,
             min_via_annular_width, min_hole_clearance, min_hole_to_hole,
             min_copper_edge_clearance, min_silk_clearance, min_text_height, ...},
     presets: {track_widths: [..], vias: [[diameter, drill]..], diff_pairs: [[w, gap, via_gap]..]},
     defaults: {silk_line_width, silk_text_size_h, ...},
     netclasses: [{name, clearance, track_width, via_diameter, via_drill, diff_pair_width,
                   diff_pair_gap, patterns: ["GND", "+*"]}],
     text_variables: {COMPANY: "..."}, custom_rules: "(rule ...)"}
    To change a built-in profile, get_profile it, edit, and save under a new name."""
    return projects.save_profile(profile, overwrite=overwrite)


@tool(destructive=True)
def capture_profile(project: str, name: str, save: bool = False, overwrite: bool = False) -> dict:
    """Read a project's setup (path to its folder or .kicad_pro) into a profile. save=True
    stores it in the user's profiles."""
    prof = projects.capture(projects.find_project(project), name)
    out = {"profile": prof}
    if save:
        out["saved"] = projects.save_profile(prof, overwrite=overwrite)
    return out


@tool(read_only=True)
def compare_project(project: str, profile: str) -> dict:
    """Differences between a project's saved setup and a profile."""
    return projects.compare(projects.find_project(project), projects.load_profile(profile))


@tool(destructive=True, idempotent=True)
def apply_profile(project: str, profile: str, sections: list[str] | None = None,
                  dry_run: bool = True) -> dict:
    """Apply a profile to a project. sections: any of rules, presets, defaults, netclasses,
    text_variables, custom_rules, board (default: all the profile has). Files are changed only
    while the project is closed in KiCad (with backups); if it's open, sections KiCad's API
    supports are set live and the rest are reported as skipped. Dry run by default."""
    cfg = load_config()
    pro = projects.find_project(project)
    res = projects.apply(pro, projects.load_profile(profile), cfg, sections, dry_run)
    if res.get("status") == "applied" and pro.with_suffix(".kicad_pcb").exists():
        res["validation"] = check_board_file(cfg, pro.with_suffix(".kicad_pcb"))
    return res


@tool()
def new_project(directory: str, name: str, profile: str, dry_run: bool = True) -> dict:
    """Create <directory>/<name>/ with a project, empty schematic and board set up from a
    profile (rules, presets, net classes, stackup, custom rules). Dry run by default."""
    cfg = load_config()
    res = projects.new_project(directory, name, projects.load_profile(profile), dry_run)
    if res["status"] == "created":
        res["validation"] = check_board_file(cfg, Path(res["project"]).with_suffix(".kicad_pcb"))
    return res


@tool(destructive=True)
def save_template(profile: str, template_name: str | None = None, dry_run: bool = True,
                  overwrite: bool = False) -> dict:
    """Write a profile as a KiCad project template in the user template folder, so it shows
    up in File > New Project from Template. Dry run by default."""
    cfg = load_config()
    res = projects.save_template(projects.load_profile(profile), cfg, template_name, dry_run, overwrite)
    if res["status"] == "created":
        tdir = Path(res["template"])
        res["validation"] = check_board_file(cfg, next(tdir.glob("*.kicad_pcb")))
    return res


def main() -> None:
    """Entry point.

    setup ...      one-time setup (installer.py)
    --serve        run the MCP server (also the default when a client starts it)
    --reload       development: run under a supervisor that restarts the server when the
                   code changes (or KICAD_LIBRARIAN_RELOAD=1). Off by default because an
                   upgrade in progress would be picked up half-written.
    --version, --selftest

    The standalone executable, started with no arguments from a terminal or by
    double-clicking it, runs the setup: that is what a person wants, while a client
    always starts it through pipes.
    """
    from . import runtime
    args = sys.argv[1:]
    if args[:1] == ["--version"]:
        print(f"kicad-librarian {__version__}")
        return
    if args[:1] == ["--selftest"]:
        sys.exit(runtime.selftest())
    if args[:1] == ["--run-module"] and len(args) > 1:
        sys.exit(runtime.run_module(args[1], args[2:]))
    if args[:1] == ["setup"]:
        from .installer import main as setup_main
        sys.exit(setup_main(args[1:]))
    if runtime.FROZEN and not args and sys.stdin is not None and sys.stdin.isatty():
        from .installer import main as setup_main
        code = setup_main([])
        try:
            print()
            input("Press Enter to close this window.")
        except (EOFError, KeyboardInterrupt):
            pass
        sys.exit(code)
    reload = "--reload" in args or os.environ.get("KICAD_LIBRARIAN_RELOAD", "") not in ("", "0")
    if "--serve" in args or not reload or runtime.FROZEN:
        mcp.run()
        return
    from .supervisor import run_supervised
    sys.exit(run_supervised())


if __name__ == "__main__":
    main()
