"""Project setup profiles: design rules, presets, net classes, stackup, text variables.

A profile is a small TOML file (see ``profiles/*.toml`` for the starter ones). It can be
captured from an existing project, compared with a project, applied to one, used to
create a new project, or exported as a KiCad project template.

Where settings live in KiCad 10:
  * ``<name>.kicad_pro`` (JSON): design rules, track/via/diff-pair presets, text and
    graphics defaults, net classes and their patterns, text variables
  * ``<name>.kicad_dru``: custom DRC rules
  * ``<name>.kicad_pcb``: board thickness and the physical stackup

KiCad rewrites these files when it saves, so file changes are only made while the
project is closed. Sections KiCad's IPC API can set live are applied that way when the
project is open (see ``IPC_HANDLERS``); as KiCad's API grows, handlers are added there.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tomllib
import uuid
from pathlib import Path

from .backup import atomic_write, backup_file
from .config import Config, default_config_path, kicad_path_vars
from .library import LibraryError

BUILTIN_DIR = Path(__file__).parent / "profiles"

RULE_KEYS = {
    "min_clearance", "min_track_width", "min_connection", "min_via_diameter",
    "min_through_hole_diameter", "min_via_annular_width", "min_hole_clearance",
    "min_hole_to_hole", "min_copper_edge_clearance", "min_silk_clearance", "min_text_height",
    "min_text_thickness", "min_microvia_diameter", "min_microvia_drill", "min_groove_width",
    "min_resolved_spokes", "solder_mask_to_copper_clearance", "allow_microvias",
    "allow_blind_buried_vias",
}
DEFAULT_KEYS = {
    "board_outline_line_width", "copper_line_width", "copper_text_size_h", "copper_text_size_v",
    "copper_text_thickness", "courtyard_line_width", "fab_line_width", "fab_text_size_h",
    "fab_text_size_v", "fab_text_thickness", "other_line_width", "other_text_size_h",
    "other_text_size_v", "other_text_thickness", "silk_line_width", "silk_text_size_h",
    "silk_text_size_v", "silk_text_thickness",
}
NETCLASS_KEYS = {
    "clearance", "track_width", "via_diameter", "via_drill", "microvia_diameter",
    "microvia_drill", "diff_pair_width", "diff_pair_gap", "diff_pair_via_gap",
}
BOARD_KEYS = {"copper_layers", "thickness", "copper_outer_um", "copper_inner_um", "finish",
              "mask_color", "silk_color", "stackup"}
SECTIONS = ("rules", "presets", "defaults", "netclasses", "text_variables", "custom_rules", "board")
MASK_T = 0.01


# ====================================================================== profiles
def user_profile_dir() -> Path:
    return default_config_path().parent / "profiles"


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", name.strip()).strip("-").lower()
    if not s:
        raise LibraryError("profile name is empty")
    return s


def list_profiles() -> list[dict]:
    out: dict[str, dict] = {}
    for kind, d in (("builtin", BUILTIN_DIR), ("user", user_profile_dir())):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.toml")):
            try:
                prof = validate_profile(tomllib.loads(p.read_text(encoding="utf-8")))
            except Exception as e:  # noqa: BLE001
                out[p.stem] = {"name": p.stem, "kind": kind, "path": str(p), "error": str(e)}
                continue
            b = prof.get("board", {})
            out[p.stem] = {"name": p.stem, "kind": kind, "path": str(p),
                           "description": prof.get("description", ""),
                           "copper_layers": b.get("copper_layers"), "thickness": b.get("thickness")}
    return sorted(out.values(), key=lambda d: d["name"])


def load_profile(name_or_path: str) -> dict:
    p = Path(name_or_path)
    if not (p.suffix == ".toml" and p.exists()):
        slug = _slug(name_or_path)
        for d in (user_profile_dir(), BUILTIN_DIR):  # user profiles override builtin ones
            if (d / f"{slug}.toml").exists():
                p = d / f"{slug}.toml"
                break
        else:
            raise LibraryError(f"no profile named {name_or_path!r}; list_profiles shows the choices")
    prof = validate_profile(tomllib.loads(p.read_text(encoding="utf-8")))
    prof.setdefault("name", p.stem)
    return prof


def save_profile(profile: dict, overwrite: bool = False) -> dict:
    prof = validate_profile(profile)
    path = user_profile_dir() / f"{_slug(prof.get('name', ''))}.toml"
    if path.exists() and not overwrite:
        raise LibraryError(f"profile {path.stem} already exists (pass overwrite=True to replace)")
    if path.exists():
        backup_file(path, user_profile_dir().parent)
    atomic_write(path, to_toml(prof))
    return {"profile": path.stem, "path": str(path)}


def validate_profile(d: dict) -> dict:
    if not isinstance(d, dict):
        raise LibraryError("profile must be a table/object")
    unknown = set(d) - set(SECTIONS) - {"name", "description", "source"}
    if unknown:
        raise LibraryError(f"unknown profile keys {sorted(unknown)}; allowed: {sorted(SECTIONS)}")
    out = {k: d[k] for k in ("name", "description", "source") if d.get(k)}
    for sec, keys in (("rules", RULE_KEYS), ("defaults", DEFAULT_KEYS), ("board", BOARD_KEYS)):
        if sec in d:
            bad = set(d[sec]) - keys
            if bad:
                raise LibraryError(f"unknown [{sec}] keys {sorted(bad)}; allowed: {sorted(keys)}")
            out[sec] = dict(d[sec])
    for k, v in out.get("rules", {}).items():
        if k.startswith("allow_"):
            out["rules"][k] = bool(v)
        elif k == "min_resolved_spokes":
            out["rules"][k] = int(v)
        else:
            out["rules"][k] = _num(v, f"rules.{k}")
    for k, v in out.get("defaults", {}).items():
        out["defaults"][k] = _num(v, f"defaults.{k}")
    if "presets" in d:
        pr = d["presets"]
        bad = set(pr) - {"track_widths", "vias", "diff_pairs"}
        if bad:
            raise LibraryError(f"unknown [presets] keys {sorted(bad)}")
        out["presets"] = {}
        if "track_widths" in pr:
            out["presets"]["track_widths"] = [_num(w, "track width") for w in pr["track_widths"]]
        if "vias" in pr:
            out["presets"]["vias"] = [[_num(v[0], "via"), _num(v[1], "via drill")] for v in pr["vias"]]
            for dia, drill in out["presets"]["vias"]:
                if drill >= dia:
                    raise LibraryError(f"via preset {dia}/{drill}: drill must be smaller than diameter")
        if "diff_pairs" in pr:
            out["presets"]["diff_pairs"] = [[_num(x, "diff pair") for x in v[:3]] + [0.0] * (3 - len(v[:3]))
                                            for v in pr["diff_pairs"]]
    if "netclasses" in d:
        ncs = []
        for nc in d["netclasses"]:
            bad = set(nc) - NETCLASS_KEYS - {"name", "patterns"}
            if bad:
                raise LibraryError(f"net class {nc.get('name')!r}: unknown keys {sorted(bad)}")
            if not nc.get("name"):
                raise LibraryError("every net class needs a name")
            c = {"name": str(nc["name"])}
            c.update({k: _num(v, f"netclass {nc['name']}.{k}") for k, v in nc.items() if k in NETCLASS_KEYS})
            if nc.get("patterns"):
                c["patterns"] = [str(p) for p in nc["patterns"]]
            ncs.append(c)
        out["netclasses"] = ncs
    if "text_variables" in d:
        out["text_variables"] = {str(k): str(v) for k, v in d["text_variables"].items()}
    if d.get("custom_rules"):
        out["custom_rules"] = _strip_dru_version(str(d["custom_rules"])).strip() + "\n"
    b = out.get("board")
    if b:
        if "copper_layers" in b:
            n = int(b["copper_layers"])
            if n < 1 or (n > 2 and n % 2) or n > 32:
                raise LibraryError("board.copper_layers must be 1, 2 or an even number up to 32")
            b["copper_layers"] = n
        for k in ("thickness", "copper_outer_um", "copper_inner_um"):
            if k in b:
                b[k] = _num(b[k], f"board.{k}")
        if "stackup" in b:
            n = b.get("copper_layers")
            if n and len(b["stackup"]) != max(n - 1, 1):
                raise LibraryError(f"board.stackup needs {max(n - 1, 1)} dielectric layers for {n} copper layers")
            b["stackup"] = [{"type": str(x.get("type", "core")), "thickness": _num(x["thickness"], "stackup"),
                             **({"material": str(x["material"])} if x.get("material") else {}),
                             **({"epsilon_r": _num(x["epsilon_r"], "epsilon_r")} if x.get("epsilon_r") else {})}
                            for x in b["stackup"]]
    return out


def _num(v, what: str) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError) as e:
        raise LibraryError(f"{what}: {v!r} is not a number (mm)") from e
    if math.isnan(f) or f < 0:
        raise LibraryError(f"{what}: {v!r} must be zero or positive (mm)")
    return f


# ---------------------------------------------------------------- TOML writer
def _tv(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return _fmt(v)
    if isinstance(v, list):
        return "[" + ", ".join(_tv(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_tk(k)} = {_tv(x)}" for k, x in v.items()) + " }"
    return json.dumps(str(v), ensure_ascii=False)


def _tk(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def _fmt(v) -> str:
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    s = f"{float(v):.6f}".rstrip("0")
    return s + "0" if s.endswith(".") else s


def to_toml(p: dict) -> str:
    lines = []
    for k in ("name", "description", "source"):
        if p.get(k):
            lines.append(f"{k} = {_tv(p[k])}")
    if p.get("custom_rules"):
        rules = p["custom_rules"].replace("'''", "")
        lines.append(f"custom_rules = '''\n{rules}'''")
    for sec in ("board", "rules", "presets", "defaults", "text_variables"):
        if p.get(sec):
            lines.append(f"\n[{sec}]")
            for k, v in p[sec].items():
                if sec == "board" and k == "stackup":
                    lines.append("stackup = [\n" + "".join(f"  {_tv(x)},\n" for x in v) + "]")
                else:
                    lines.append(f"{_tk(k)} = {_tv(v)}")
    for nc in p.get("netclasses") or []:
        lines.append("\n[[netclasses]]")
        lines += [f"{_tk(k)} = {_tv(v)}" for k, v in nc.items()]
    return "\n".join(lines) + "\n"


# ====================================================================== projects
def find_project(path: str) -> Path:
    p = Path(os.path.expandvars(path)).expanduser()
    if p.is_dir():
        pros = sorted(p.glob("*.kicad_pro"))
        if len(pros) != 1:
            raise LibraryError(f"{p} holds {len(pros)} .kicad_pro files; pass the .kicad_pro path")
        return pros[0]
    if p.suffix in (".kicad_pcb", ".kicad_sch"):
        p = p.with_suffix(".kicad_pro")
    if p.suffix != ".kicad_pro" or not p.exists():
        raise LibraryError(f"no KiCad project at {path}")
    return p


def lock_files(pro: Path) -> list[str]:
    """KiCad's lock files for this project (present while it's open in KiCad)."""
    stem = pro.stem
    return sorted(f.name for f in pro.parent.glob("~*.lck")
                  if f.name[1:].startswith(stem + ".") or f.name[1:].startswith(stem + "-"))


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _round(v):
    return round(float(v), 6) if isinstance(v, float) else v


def capture(pro: Path, name: str) -> dict:
    """Profile describing an existing project's setup."""
    data = _read_json(pro)
    ds = data.get("board", {}).get("design_settings", {})
    prof: dict = {"name": name, "description": f"Captured from {pro.name}"}
    rules = {k: _round(v) for k, v in ds.get("rules", {}).items() if k in RULE_KEYS}
    if rules:
        prof["rules"] = rules
    pre = {}
    tw = [_round(w) for w in ds.get("track_widths", []) if w]
    if tw:
        pre["track_widths"] = tw
    vias = [[_round(v["diameter"]), _round(v["drill"])] for v in ds.get("via_dimensions", []) if v.get("diameter")]
    if vias:
        pre["vias"] = vias
    dps = [[_round(v["width"]), _round(v["gap"]), _round(v["via_gap"])]
           for v in ds.get("diff_pair_dimensions", []) if v.get("width")]
    if dps:
        pre["diff_pairs"] = dps
    if pre:
        prof["presets"] = pre
    dfl = {k: _round(v) for k, v in ds.get("defaults", {}).items() if k in DEFAULT_KEYS}
    if dfl:
        prof["defaults"] = dfl
    ns = data.get("net_settings", {})
    pats: dict[str, list[str]] = {}
    for pt in ns.get("netclass_patterns") or []:
        pats.setdefault(pt.get("netclass", ""), []).append(pt.get("pattern", ""))
    ncs = []
    for c in ns.get("classes", []):
        nc = {"name": c["name"], **{k: _round(c[k]) for k in sorted(NETCLASS_KEYS) if c.get(k) is not None}}
        if pats.get(c["name"]):
            nc["patterns"] = pats[c["name"]]
        ncs.append(nc)
    if ncs:
        prof["netclasses"] = ncs
    if data.get("text_variables"):
        prof["text_variables"] = dict(data["text_variables"])
    dru = pro.with_suffix(".kicad_dru")
    if dru.exists():
        txt = _strip_dru_version(dru.read_text(encoding="utf-8")).strip()
        if txt:
            prof["custom_rules"] = txt + "\n"
    pcb = pro.with_suffix(".kicad_pcb")
    if pcb.exists():
        b = read_board_setup(pcb.read_text(encoding="utf-8"))
        if b:
            prof["board"] = b
    return validate_profile(prof)


def _strip_dru_version(t: str) -> str:
    return re.sub(r"^\s*\(version\s+\d+\)\s*", "", t)


def flatten(prof: dict) -> dict:
    flat = {}
    for sec in ("rules", "defaults", "text_variables"):
        for k, v in (prof.get(sec) or {}).items():
            flat[f"{sec}.{k}"] = v
    for k, v in (prof.get("presets") or {}).items():
        flat[f"presets.{k}"] = v
    for nc in prof.get("netclasses") or []:
        for k, v in nc.items():
            if k != "name":
                flat[f"netclasses.{nc['name']}.{k}"] = sorted(v) if k == "patterns" else v
    for k, v in (prof.get("board") or {}).items():
        flat[f"board.{k}"] = v
    if prof.get("custom_rules"):
        flat["custom_rules"] = _norm_ws(prof["custom_rules"])
    return flat


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) < 1e-6
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def compare(pro: Path, prof: dict) -> dict:
    cur = flatten(capture(pro, "current"))
    want = flatten(prof)
    diffs = [{"setting": k, "project": cur.get(k), "profile": v}
             for k, v in want.items() if not _same(cur.get(k), v)]
    return {"project": str(pro), "profile": prof.get("name"), "differences": diffs,
            "matches": len(want) - len(diffs), "checked": len(want)}


# ---------------------------------------------------------------- writing .kicad_pro
def apply_to_pro_json(data: dict, prof: dict, sections: set[str]) -> list[str]:
    acts = []
    ds = data.setdefault("board", {}).setdefault("design_settings", {})
    if "rules" in sections and prof.get("rules"):
        ds.setdefault("rules", {}).update(prof["rules"])
        acts.append(f"design rules: {len(prof['rules'])} values")
    pr = prof.get("presets") or {}
    if "presets" in sections and pr:
        # KiCad keeps a leading 0 entry meaning "use net class value"
        if "track_widths" in pr:
            ds["track_widths"] = [0.0] + pr["track_widths"]
        if "vias" in pr:
            ds["via_dimensions"] = [{"diameter": 0.0, "drill": 0.0}] + [
                {"diameter": d, "drill": h} for d, h in pr["vias"]]
        if "diff_pairs" in pr:
            ds["diff_pair_dimensions"] = [{"gap": 0.0, "via_gap": 0.0, "width": 0.0}] + [
                {"width": w, "gap": g, "via_gap": vg} for w, g, vg in pr["diff_pairs"]]
        acts.append("presets: " + ", ".join(f"{k} ({len(v)})" for k, v in pr.items()))
    if "defaults" in sections and prof.get("defaults"):
        ds.setdefault("defaults", {}).update(prof["defaults"])
        acts.append(f"text/graphics defaults: {len(prof['defaults'])} values")
    if "netclasses" in sections and prof.get("netclasses"):
        ns = data.setdefault("net_settings", {})
        ns.setdefault("meta", {"version": 5})
        classes = ns.setdefault("classes", [])
        by_name = {c.get("name"): c for c in classes}
        pats = [p for p in ns.get("netclass_patterns") or []
                if p.get("netclass") not in {nc["name"] for nc in prof["netclasses"]}]
        for nc in prof["netclasses"]:
            c = by_name.get(nc["name"])
            if c is None:
                others = sum(1 for x in classes if x.get("name") != "Default")
                c = {"name": nc["name"], "priority": 2147483647 if nc["name"] == "Default" else others,
                     "pcb_color": "rgba(0, 0, 0, 0.000)", "schematic_color": "rgba(0, 0, 0, 0.000)",
                     "line_style": 0, "wire_width": 6, "bus_width": 12}
                classes.append(c)
                by_name[nc["name"]] = c
            c.update({k: v for k, v in nc.items() if k in NETCLASS_KEYS})
            pats += [{"netclass": nc["name"], "pattern": p} for p in nc.get("patterns", [])]
        ns["netclass_patterns"] = pats
        acts.append("net classes: " + ", ".join(nc["name"] for nc in prof["netclasses"]))
    if "text_variables" in sections and prof.get("text_variables"):
        data.setdefault("text_variables", {}).update(prof["text_variables"])
        acts.append("text variables: " + ", ".join(prof["text_variables"]))
    return acts


def dump_pro(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------- board stackup (.kicad_pcb)
def copper_names(n: int) -> list[str]:
    if n == 1:
        return ["F.Cu"]
    return ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]


def dielectrics(board: dict) -> list[dict]:
    n = board.get("copper_layers", 2)
    if board.get("stackup"):
        return board["stackup"]
    t = board.get("thickness", 1.6)
    outer = board.get("copper_outer_um", 35) / 1000
    inner = board.get("copper_inner_um", 35) / 1000
    if n <= 2:
        return [{"type": "core", "thickness": round(t - 2 * outer - 2 * MASK_T, 4), "material": "FR4",
                 "epsilon_r": 4.5}]
    rest = t - 2 * outer - (n - 2) * inner - 2 * MASK_T
    k = n - 1
    pp = round(min(0.2, rest / k), 4)
    cores = k - (k + 1) // 2
    core = round((rest - pp * ((k + 1) // 2)) / cores, 4) if cores else 0
    return [{"type": "prepreg" if i % 2 == 0 else "core", "thickness": pp if i % 2 == 0 else core,
             "material": "FR4", "epsilon_r": 4.5} for i in range(k)]


def stackup_sexpr(board: dict, indent: str = "\t\t") -> str:
    n = board.get("copper_layers", 2)
    mask, silk = board.get("mask_color", "Green"), board.get("silk_color", "White")
    outer = board.get("copper_outer_um", 35) / 1000
    inner = board.get("copper_inner_um", 35) / 1000
    i1, i2 = indent + "\t", indent + "\t\t"
    L = [f"{indent}(stackup"]
    L += [f'{i1}(layer "F.SilkS"', f'{i2}(type "Top Silk Screen")', f'{i2}(color "{silk}")', f"{i1})",
          f'{i1}(layer "F.Paste"', f'{i2}(type "Top Solder Paste")', f"{i1})",
          f'{i1}(layer "F.Mask"', f'{i2}(type "Top Solder Mask")', f'{i2}(color "{mask}")',
          f"{i2}(thickness {MASK_T})", f"{i1})"]
    names = copper_names(n)
    diel = dielectrics(board) if n > 1 else []
    for idx, cu in enumerate(names):
        t = outer if cu in ("F.Cu", "B.Cu") else inner
        L += [f'{i1}(layer "{cu}"', f'{i2}(type "copper")', f"{i2}(thickness {_fmt(t)})", f"{i1})"]
        if idx < len(diel):
            d = diel[idx]
            L += [f'{i1}(layer "dielectric {idx + 1}"', f'{i2}(type "{d["type"]}")',
                  f"{i2}(thickness {_fmt(d['thickness'])})", f'{i2}(material "{d.get("material", "FR4")}")',
                  f"{i2}(epsilon_r {_fmt(d.get('epsilon_r', 4.5))})", f"{i2}(loss_tangent 0.02)", f"{i1})"]
    L += [f'{i1}(layer "B.Mask"', f'{i2}(type "Bottom Solder Mask")', f'{i2}(color "{mask}")',
          f"{i2}(thickness {MASK_T})", f"{i1})",
          f'{i1}(layer "B.Paste"', f'{i2}(type "Bottom Solder Paste")', f"{i1})",
          f'{i1}(layer "B.SilkS"', f'{i2}(type "Bottom Silk Screen")', f'{i2}(color "{silk}")', f"{i1})",
          f'{i1}(copper_finish "{board.get("finish", "None")}")', f"{i1}(dielectric_constraints no)",
          f"{indent})"]
    return "\n".join(L)


def _block(text: str, start: int) -> int:
    """Index just past the S-expression starting at text[start] == '('."""
    depth, i, n, in_str = 0, start, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise LibraryError("unbalanced parentheses in board file")


def _find(text: str, head: str, start: int = 0, end: int | None = None) -> tuple[int, int] | None:
    """(start, end) of the first ``(head ...)`` expression in text[start:end].

    Quoted strings are skipped, so a title or comment that happens to contain
    "(setup " is never mistaken for the section. `start` must lie outside a string.
    """
    end = len(text) if end is None else end
    token = "(" + head
    i, in_str = start, False
    while i < end:
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "(" and text.startswith(token, i):
            after = text[i + len(token):i + len(token) + 1]
            if after == ")" or after.isspace():
                return i, _block(text, i)
        i += 1
    return None


def read_board_setup(pcb_text: str) -> dict:
    from . import sexpr
    tree = sexpr.parse(pcb_text)
    out: dict = {}
    gen = sexpr.find(tree, "general")
    th = sexpr.find(gen, "thickness") if gen else None
    if th:
        out["thickness"] = float(th[1])
    layers = sexpr.find(tree, "layers")
    cu = [str(x[1]) for x in (layers or [])[1:] if isinstance(x, list) and len(x) > 2
          and str(x[1]).endswith(".Cu")]
    if cu:
        out["copper_layers"] = len(cu)
    setup = sexpr.find(tree, "setup")
    st = sexpr.find(setup, "stackup") if setup else None
    if st:
        diel, outer, inner = [], None, None
        for lay in sexpr.find_all(st, "layer"):
            typ = sexpr.value(lay, "type")
            t = sexpr.find(lay, "thickness")
            if typ == "copper" and t:
                if str(lay[1]) in ("F.Cu", "B.Cu"):
                    outer = float(t[1])
                else:
                    inner = float(t[1])
            elif typ in ("core", "prepreg") and t:
                d = {"type": typ, "thickness": float(t[1])}
                if (m := sexpr.value(lay, "material")):
                    d["material"] = str(m)
                if (e := sexpr.find(lay, "epsilon_r")):
                    d["epsilon_r"] = float(e[1])
                diel.append(d)
            elif typ == "Top Solder Mask" and (c := sexpr.value(lay, "color")):
                out["mask_color"] = str(c)
            elif typ == "Top Silk Screen" and (c := sexpr.value(lay, "color")):
                out["silk_color"] = str(c)
        if outer:
            out["copper_outer_um"] = round(outer * 1000, 1)
        if inner:
            out["copper_inner_um"] = round(inner * 1000, 1)
        if diel:
            out["stackup"] = diel
        if (f := sexpr.value(st, "copper_finish")):
            out["finish"] = str(f)
    return out


def apply_board(pcb_text: str, board: dict) -> tuple[str, list[str], list[str]]:
    """Return (new text, actions, skipped) for thickness + stackup on an existing board."""
    acts, skipped = [], []
    cur = read_board_setup(pcb_text)
    want_n = board.get("copper_layers")
    if want_n and cur.get("copper_layers") and want_n != cur["copper_layers"]:
        skipped.append(f"board has {cur['copper_layers']} copper layers, profile has {want_n}: change the "
                       "layer count in Board Setup > Board Stackup (it can delete copper), then re-apply")
        return pcb_text, acts, skipped
    b = dict(board, copper_layers=cur.get("copper_layers", want_n or 2))
    if "thickness" in b:
        g = _find(pcb_text, "general")
        if g:
            gtext = pcb_text[g[0]:g[1]]
            if re.search(r"\(thickness\s+[\d.]+\)", gtext):
                gnew = re.sub(r"\(thickness\s+[\d.]+\)", f"(thickness {_fmt(b['thickness'])})", gtext, count=1)
            else:
                gnew = gtext.replace("(general", f"(general\n\t\t(thickness {_fmt(b['thickness'])})", 1)
            pcb_text = pcb_text[:g[0]] + gnew + pcb_text[g[1]:]
            acts.append(f"board thickness {b['thickness']} mm")
    s = _find(pcb_text, "setup")
    if s is None:
        skipped.append("board file has no (setup) section; open and save it in KiCad once")
        return pcb_text, acts, skipped
    st = _find(pcb_text, "stackup", s[0], s[1])
    new = stackup_sexpr(b)
    if st:
        line_start = pcb_text.rfind("\n", 0, st[0]) + 1
        pcb_text = pcb_text[:line_start] + new + pcb_text[st[1]:]
    else:
        ins = s[0] + len("(setup")
        pcb_text = pcb_text[:ins] + "\n" + new + pcb_text[ins:]
    acts.append(f"stackup: {b['copper_layers']} copper layers, finish {b.get('finish', 'None')}")
    return pcb_text, acts, skipped


# ---------------------------------------------------------------- apply / IPC
def _ipc_text_variables(kicad, board, prof: dict) -> str:
    from kipy.project_types import TextVariables
    proj = board.get_project()
    tv = TextVariables()
    tv.variables = dict(prof["text_variables"])
    proj.set_text_variables(tv)
    return "text variables: " + ", ".join(prof["text_variables"]) + " (live, via KiCad API)"


# section -> (minimum KiCad major version, handler). Add entries here as KiCad's API grows,
# e.g. design rules / net classes once KiCad 11 ships Set*DesignRules / SetNetClasses.
IPC_HANDLERS = {
    "text_variables": (10, _ipc_text_variables),
}


def _open_board_for(pro: Path):
    """(kicad, board) if KiCad's PCB editor has this project open, else None."""
    from . import live
    try:
        kicad, board = live.connect(timeout_ms=2000)
    except LibraryError:
        return None
    try:
        doc = board.document
        path = Path(doc.project.path)
        if path.resolve() != pro.parent.resolve():
            return None
    except Exception:  # noqa: BLE001
        return None
    return kicad, board


def apply(pro: Path, prof: dict, cfg: Config, sections: list[str] | None, dry_run: bool) -> dict:
    secs = set(sections or SECTIONS)
    bad = secs - set(SECTIONS)
    if bad:
        raise LibraryError(f"unknown sections {sorted(bad)}; use {list(SECTIONS)}")
    secs &= {s for s in SECTIONS if prof.get(s)}
    locks = lock_files(pro)
    result: dict = {"project": str(pro), "profile": prof.get("name"), "dry_run": dry_run}
    if locks:
        live_conn = _open_board_for(pro)
        done, skipped = [], []
        for s in sorted(secs):
            h = IPC_HANDLERS.get(s)
            if live_conn and h:
                major = _kicad_major(live_conn[0])
                if major >= h[0]:
                    done.append(f"{s}: will be set live" if dry_run else h[1](*live_conn, prof))
                    continue
            skipped.append(s)
        result.update(status="project_open", applied=done, skipped=skipped,
                      note=f"The project is open in KiCad ({', '.join(locks)}). "
                           + ("KiCad isn't reachable over its API, so nothing was changed. " if not live_conn else "")
                           + (f"Close it in KiCad to apply: {', '.join(skipped)}." if skipped else ""))
        return result
    acts, skipped, writes = [], [], {}
    data = _read_json(pro)
    acts += apply_to_pro_json(data, prof, secs)
    writes[pro] = dump_pro(data)
    if "custom_rules" in secs:
        dru = pro.with_suffix(".kicad_dru")
        writes[dru] = "(version 1)\n" + prof["custom_rules"]
        acts.append(f"custom rules: {dru.name}" + (" (replaced)" if dru.exists() else " (new)"))
    if "board" in secs:
        pcb = pro.with_suffix(".kicad_pcb")
        if pcb.exists():
            text, a, sk = apply_board(pcb.read_text(encoding="utf-8"), prof["board"])
            acts += a
            skipped += sk
            if a:
                writes[pcb] = text
        else:
            skipped.append(f"no {pcb.name} yet: board settings apply once the board exists")
    result.update(actions=acts, skipped=skipped, files=[str(p) for p in writes])
    if dry_run:
        result["status"] = "dry_run"
        return result
    for path, text in writes.items():
        if path.exists():
            backup_file(path, pro.parent)
        atomic_write(path, text)
    result["status"] = "applied"
    result["backups"] = str(pro.parent / ".librarian-backups")
    return result


def _kicad_major(kicad) -> int:
    try:
        return int(kicad.get_version().major)
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------- new projects / templates
LAYERS_TAIL = [
    '(9 "F.Adhes" user "F.Adhesive")', '(11 "B.Adhes" user "B.Adhesive")',
    '(13 "F.Paste" user)', '(15 "B.Paste" user)', '(5 "F.SilkS" user "F.Silkscreen")',
    '(7 "B.SilkS" user "B.Silkscreen")', '(1 "F.Mask" user)', '(3 "B.Mask" user)',
    '(17 "Dwgs.User" user "User.Drawings")', '(19 "Cmts.User" user "User.Comments")',
    '(21 "Eco1.User" user "User.Eco1")', '(23 "Eco2.User" user "User.Eco2")',
    '(25 "Edge.Cuts" user)', '(27 "Margin" user)', '(31 "F.CrtYd" user "F.Courtyard")',
    '(29 "B.CrtYd" user "B.Courtyard")', '(35 "F.Fab" user)', '(33 "B.Fab" user)',
]


def new_pcb_text(board: dict) -> str:
    n = board.get("copper_layers", 2)
    cu = []
    for name in copper_names(n):
        num = 0 if name == "F.Cu" else 2 if name == "B.Cu" else 2 + 2 * int(name[2:-3])
        cu.append(f'({num} "{name}" signal)')
    layers = "\n".join("\t\t" + x for x in cu + LAYERS_TAIL)
    return (
        "(kicad_pcb\n\t(version 20260206)\n\t(generator \"kicad-librarian\")\n"
        "\t(generator_version \"10.0\")\n"
        f"\t(general\n\t\t(thickness {_fmt(board.get('thickness', 1.6))})\n\t\t(legacy_teardrops no)\n\t)\n"
        "\t(paper \"A4\")\n"
        f"\t(layers\n{layers}\n\t)\n"
        f"\t(setup\n{stackup_sexpr(dict(board, copper_layers=n))}\n"
        "\t\t(pad_to_mask_clearance 0)\n\t\t(allow_soldermask_bridges_in_footprints no)\n"
        "\t\t(tenting\n\t\t\t(front yes)\n\t\t\t(back yes)\n\t\t)\n\t)\n"
        "\t(net 0 \"\")\n\t(embedded_fonts no)\n)\n"
    )


def new_sch_text() -> str:
    return ("(kicad_sch\n\t(version 20260306)\n\t(generator \"kicad-librarian\")\n"
            "\t(generator_version \"10.0\")\n"
            f"\t(uuid \"{uuid.uuid4()}\")\n\t(paper \"A4\")\n\t(lib_symbols)\n"
            "\t(sheet_instances\n\t\t(path \"/\"\n\t\t\t(page \"1\")\n\t\t)\n\t)\n"
            "\t(embedded_fonts no)\n)\n")


def new_pro_data(name: str, prof: dict) -> dict:
    data = {
        "board": {"design_settings": {"meta": {"version": 2}}},
        "meta": {"filename": f"{name}.kicad_pro", "version": 3},
        "net_settings": {"classes": [], "meta": {"version": 5}, "netclass_patterns": []},
        "text_variables": {},
    }
    nc = prof.get("netclasses") or []
    if not any(c["name"] == "Default" for c in nc):
        nc = [{"name": "Default"}] + nc
    apply_to_pro_json(data, dict(prof, netclasses=nc), set(SECTIONS))
    return data


def project_files(name: str, prof: dict) -> dict[str, str]:
    files = {
        f"{name}.kicad_pro": dump_pro(new_pro_data(name, prof)),
        f"{name}.kicad_sch": new_sch_text(),
        f"{name}.kicad_pcb": new_pcb_text(prof.get("board") or {}),
    }
    if prof.get("custom_rules"):
        files[f"{name}.kicad_dru"] = "(version 1)\n" + prof["custom_rules"]
    return files


def new_project(directory: str, name: str, prof: dict, dry_run: bool) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_. -]+", name):
        raise LibraryError("project name may only use letters, digits, space, '.', '_' and '-'")
    target = Path(os.path.expandvars(directory)).expanduser() / name
    if target.exists() and any(target.iterdir()):
        raise LibraryError(f"{target} already exists and isn't empty")
    files = project_files(name, prof)
    res = {"project": str(target / f"{name}.kicad_pro"), "profile": prof.get("name"),
           "files": sorted(files), "status": "dry_run" if dry_run else "created"}
    if not dry_run:
        for fn, text in files.items():
            atomic_write(target / fn, text)
    return res


def template_dir(cfg: Config) -> Path:
    vars_ = kicad_path_vars(cfg.kicad_version)
    if vars_.get("KICAD_USER_TEMPLATE_DIR"):
        return Path(vars_["KICAD_USER_TEMPLATE_DIR"])
    env = os.environ.get("KICAD_USER_TEMPLATE_DIR")
    if env:
        return Path(env)
    return documents_dir() / "KiCad" / cfg.kicad_version / "template"


def documents_dir() -> Path:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                return Path(os.path.expandvars(winreg.QueryValueEx(k, "Personal")[0]))
        except OSError:
            pass
    return Path.home() / "Documents"


def save_template(prof: dict, cfg: Config, name: str | None, dry_run: bool, overwrite: bool) -> dict:
    tname = _slug(name or prof.get("name", "profile"))
    target = template_dir(cfg) / tname
    if target.exists() and not overwrite:
        raise LibraryError(f"template {target} already exists (pass overwrite=True to replace)")
    files = project_files(tname, prof)
    desc = prof.get("description", "")
    rules = prof.get("rules", {})
    rows = "".join(f"<li>{k.replace('_', ' ')}: {v}</li>" for k, v in rules.items())
    files["meta/info.html"] = (
        f"<html><head><title>{tname}</title></head><body><h2>{tname}</h2><p>{desc}</p>"
        f"<p>Made by kicad-librarian from profile <b>{prof.get('name', '')}</b>.</p><ul>{rows}</ul>"
        "</body></html>\n")
    res = {"template": str(target), "files": sorted(files), "status": "dry_run" if dry_run else "created",
           "note": "In KiCad: File > New Project from Template, then pick it under User Templates."}
    if not dry_run:
        if target.exists():
            backup_file(target, template_dir(cfg))
        for fn, text in files.items():
            atomic_write(target / fn, text)
    return res
