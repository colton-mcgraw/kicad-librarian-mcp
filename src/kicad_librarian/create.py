"""Write generated symbols and footprints into the user's libraries."""

from __future__ import annotations

import inspect

from . import fpgen, sexpr
from .footprints import FootprintLib, load_footprint
from .kicad_cli import check_footprint_lib, check_symbol_lib
from .library import Librarian, LibraryError, restart_note
from .sexpr import Sym
from .symbols import safe_symbol_name
from .symgen import build_symbol


def _ensure_lib(lib: Librarian, kind: str, library: str, dry_run: bool) -> list[str]:
    if lib.find_entry(kind, library) is not None:
        lib.require_writable(lib.entry(kind, library))
        return []
    if not library.replace("_", "").replace("-", "").isalnum():
        raise LibraryError(f"library '{library}' doesn't exist and isn't a valid category name")
    return lib.ensure_category_libs(library, dry_run=dry_run)["actions"]


def create_symbol(lib: Librarian, library: str, name: str, pins: list[dict], *, reference: str,
                  value: str | None, footprint: str, datasheet: str, description: str,
                  keywords: str, fields: dict[str, str], dry_run: bool, overwrite: bool) -> dict:
    cfg = lib.cfg
    sym_name = safe_symbol_name(name)
    props = {}
    for k, v in fields.items():
        props[cfg.field_name(k) if k in cfg.fields else k] = str(v)
    if footprint and ":" in footprint and not lib.footprint_exists(footprint):
        note = f"footprint {footprint} not found in the library tables yet"
    else:
        note = None
    try:
        node, summary = build_symbol(sym_name, pins, reference=reference, value=value,
                                     footprint=footprint, datasheet=datasheet,
                                     description=description, keywords=keywords, fields=props)
    except ValueError as e:
        raise LibraryError(str(e)) from e

    result = {"symbol": f"{library}:{sym_name}", "layout": summary}
    if note:
        result["warning"] = note
    mpn = props.get(cfg.field_name("mpn"))
    if mpn and not overwrite:
        dup = [s for s in lib.find_by_field("mpn", mpn) if not (s.library == library and s.name == sym_name)]
        if dup:
            result["warning_duplicates"] = [f"{s.library}:{s.name}" for s in dup]
    actions = _ensure_lib(lib, "symbol", library, dry_run)
    if dry_run:
        result.update(status="dry_run", libraries=actions)
        return result
    sl = lib.symbol_lib(library)
    if sl.node(sym_name) is not None and not overwrite:
        raise LibraryError(f"{library}:{sym_name} already exists (pass overwrite=True to replace)")
    sl.add_symbol(node, overwrite=overwrite)
    lib.save_symbol_lib(sl)
    result.update(status="created", libraries=actions, validation=check_symbol_lib(cfg, sl.path))
    if note := restart_note(actions):
        result["kicad_note"] = note
    return result


def create_footprint(lib: Librarian, library: str, package: str, params: dict, *,
                     name: str | None, model: str | None, dry_run: bool, overwrite: bool) -> dict:
    gen = fpgen.GENERATORS.get(package)
    if gen is None:
        raise LibraryError(f"unknown package {package!r}; use one of {sorted(fpgen.GENERATORS)}")
    allowed = set(inspect.signature(gen).parameters) - {"name", "model"}
    unknown = set(params) - allowed
    if unknown:
        raise LibraryError(f"unknown parameter(s) for {package}: {sorted(unknown)}; allowed: {sorted(allowed)}")
    kwargs = dict(params)
    if "exposed_pad" in kwargs and kwargs["exposed_pad"] is not None:
        kwargs["exposed_pad"] = tuple(float(v) for v in kwargs["exposed_pad"])
    try:
        fp_name, tree = gen(**kwargs, name=name, model=model)
    except (TypeError, ValueError) as e:
        raise LibraryError(f"{package}: {e}") from e

    pads = [{"number": str(p[1]), "at": [float(p[4][1]), float(p[4][2])],
             "size": [float(p[5][1]), float(p[5][2])], "type": str(p[2])}
            for p in sexpr.find_all(tree, "pad")]
    crt = sexpr.find_all(tree, "fp_rect")[-1]
    result = {"footprint": f"{library}:{fp_name}", "pads": pads,
              "courtyard_mm": [float(crt[1][1]), float(crt[1][2]), float(crt[2][1]), float(crt[2][2])],
              "descr": sexpr.value(tree, "descr")}
    actions = _ensure_lib(lib, "footprint", library, dry_run)
    if dry_run:
        result.update(status="dry_run", libraries=actions)
        return result
    fl = lib.footprint_lib(library)
    if fl.exists(fp_name) and not overwrite:
        raise LibraryError(f"{library}:{fp_name} already exists (pass overwrite=True to replace)")
    fl.write(fp_name, tree, lib.cfg.library_root)
    result.update(status="created", libraries=actions,
                  validation=check_footprint_lib(lib.cfg, fl.path))
    if note := restart_note(actions):
        result["kicad_note"] = note
    return result


def set_footprint_model(lib: Librarian, footprint: str, model: str, offset=None, rotate=None,
                        replace: bool = True) -> dict:
    if ":" not in footprint:
        raise LibraryError("footprint must be 'Library:Name'")
    nick, name = footprint.split(":", 1)
    e = lib.entry("footprint", nick)
    lib.require_writable(e)
    fl = FootprintLib(e.path, nick)
    if not fl.exists(name):
        raise LibraryError(f"{footprint} not found")
    tree = load_footprint(fl.file(name))
    old = [str(m[1]) for m in sexpr.find_all(tree, "model")]
    if replace:
        tree[:] = [x for x in tree if sexpr.head(x) != "model"]
    xyz = lambda v: [Sym("xyz"), *[Sym(f"{float(c):g}") for c in (v or [0, 0, 0])]]  # noqa: E731
    tree.append([Sym("model"), model, [Sym("offset"), xyz(offset)],
                 [Sym("scale"), xyz([1, 1, 1])], [Sym("rotate"), xyz(rotate)]])
    fl.write(name, tree, lib.cfg.library_root)
    return {"footprint": footprint, "model": model, "previous_models": old}
