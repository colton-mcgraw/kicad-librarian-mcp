"""Reading and editing .kicad_sym symbol libraries."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .backup import atomic_write, backup_file
from .config import FIELD_ALIASES, Config
from .sexpr import Sym

# Properties every KiCad symbol carries; not "user fields".
BUILTIN_PROPS = {"Reference", "Value", "Footprint", "Datasheet", "Description",
                 "ki_keywords", "ki_description", "ki_fp_filters", "ki_locked"}


@dataclass
class SymbolInfo:
    name: str
    library: str
    properties: dict[str, str] = field(default_factory=dict)
    extends: str | None = None
    pin_count: int = 0
    unit_count: int = 1

    @property
    def description(self) -> str:
        return self.properties.get("Description") or self.properties.get("ki_description", "")

    @property
    def keywords(self) -> str:
        return self.properties.get("ki_keywords", "")

    def get_field(self, key: str, cfg: Config) -> str:
        """Value of a logical field (mpn, manufacturer, lcsc ...) under any alias."""
        names = [cfg.field_name(key)] + FIELD_ALIASES.get(key, [])
        lower = {k.lower(): v for k, v in self.properties.items()}
        for n in names:
            v = lower.get(n.lower())
            if v and v.strip() and v.strip() != "~":
                return v.strip()
        return ""

    def as_dict(self, cfg: Config | None = None) -> dict:
        d = {
            "library": self.library,
            "name": self.name,
            "lib_id": f"{self.library}:{self.name}",
            "value": self.properties.get("Value", ""),
            "footprint": self.properties.get("Footprint", ""),
            "datasheet": self.properties.get("Datasheet", ""),
            "description": self.description,
            "keywords": self.keywords,
            "pins": self.pin_count,
            "units": self.unit_count,
            "fields": {k: v for k, v in self.properties.items() if k not in BUILTIN_PROPS},
        }
        if self.extends:
            d["extends"] = self.extends
        if cfg is not None:
            d["part_ids"] = {k: self.get_field(k, cfg) for k in cfg.fields}
        return d


def _props(node: list) -> dict[str, str]:
    out = {}
    for p in sexpr.find_all(node, "property"):
        if len(p) >= 3 and isinstance(p[1], str) and isinstance(p[2], str):
            out[str(p[1])] = str(p[2])
    return out


class SymbolLib:
    def __init__(self, path: Path, nickname: str, tree: list):
        self.path = Path(path)
        self.nickname = nickname
        self.tree = tree

    @classmethod
    def load(cls, path: Path, nickname: str | None = None) -> "SymbolLib":
        path = Path(path)
        tree = sexpr.parse(path.read_text(encoding="utf-8"))
        if sexpr.head(tree) != "kicad_symbol_lib":
            raise ValueError(f"{path} is not a KiCad symbol library")
        return cls(path, nickname or path.stem, tree)

    @classmethod
    def new(cls, path: Path, nickname: str | None = None, template: "SymbolLib | None" = None) -> "SymbolLib":
        version = Sym("20241209")
        generator = "kicad-librarian"
        if template is not None:
            v = sexpr.find(template.tree, "version")
            if v is not None:
                version = v[1]
        tree = [
            Sym("kicad_symbol_lib"),
            [Sym("version"), version],
            [Sym("generator"), generator],
            [Sym("generator_version"), "10.0"],
        ]
        return cls(Path(path), nickname or Path(path).stem, tree)

    # ------------------------------------------------------------ reading
    def symbol_nodes(self) -> list[list]:
        return sexpr.find_all(self.tree, "symbol")

    def node(self, name: str) -> list | None:
        for s in self.symbol_nodes():
            if len(s) > 1 and str(s[1]) == name:
                return s
        return None

    def names(self) -> list[str]:
        return [str(s[1]) for s in self.symbol_nodes() if len(s) > 1]

    def info(self, node: list) -> SymbolInfo:
        name = str(node[1])
        props = _props(node)
        ext = sexpr.find(node, "extends")
        units = [u for u in sexpr.find_all(node, "symbol") if len(u) > 1]
        unit_ids = set()
        pins = 0
        for u in units:
            m = re.search(r"_(\d+)_\d+$", str(u[1]))
            if m and m.group(1) != "0":
                unit_ids.add(m.group(1))
            pins += len(sexpr.find_all(u, "pin"))
        pins += len(sexpr.find_all(node, "pin"))
        return SymbolInfo(
            name=name,
            library=self.nickname,
            properties=props,
            extends=str(ext[1]) if ext and len(ext) > 1 else None,
            pin_count=pins,
            unit_count=max(1, len(unit_ids)),
        )

    def symbols(self) -> list[SymbolInfo]:
        return [self.info(n) for n in self.symbol_nodes()]

    def get(self, name: str) -> SymbolInfo | None:
        n = self.node(name)
        return self.info(n) if n is not None else None

    # ------------------------------------------------------------ editing
    def set_property(self, name: str, key: str, val: str, hidden: bool = True) -> str:
        """Set a property on symbol ``name``. Returns 'updated', 'added' or 'unchanged'."""
        node = self.node(name)
        if node is None:
            raise KeyError(f"symbol '{name}' not in {self.nickname}")
        return set_property(node, key, val, hidden)

    def remove_property(self, name: str, key: str) -> bool:
        node = self.node(name)
        if node is None:
            raise KeyError(f"symbol '{name}' not in {self.nickname}")
        for i, p in enumerate(node):
            if sexpr.head(p) == "property" and len(p) > 1 and str(p[1]) == key:
                del node[i]
                return True
        return False

    def add_symbol(self, node: list, overwrite: bool = False) -> None:
        name = str(node[1])
        existing = self.node(name)
        if existing is not None:
            if not overwrite:
                raise ValueError(f"symbol '{name}' already exists in {self.nickname}")
            self.tree[self.tree.index(existing)] = node
        else:
            self.tree.append(node)

    def remove_symbol(self, name: str) -> list:
        node = self.node(name)
        if node is None:
            raise KeyError(f"symbol '{name}' not in {self.nickname}")
        children = [s for s in self.symbol_nodes()
                    if (e := sexpr.find(s, "extends")) is not None and str(e[1]) == name]
        if children:
            raise ValueError(
                f"cannot remove '{name}': derived symbols depend on it: "
                + ", ".join(str(c[1]) for c in children)
            )
        self.tree.remove(node)
        return node

    def save(self, backup_root: Path | None) -> None:
        if backup_root is not None and self.path.exists():
            backup_file(self.path, backup_root)
        atomic_write(self.path, sexpr.dumps(self.tree) + "\n")


def set_property(node: list, key: str, val: str, hidden: bool = True) -> str:
    for p in sexpr.find_all(node, "property"):
        if len(p) > 2 and str(p[1]) == key:
            if str(p[2]) == val:
                return "unchanged"
            p[2] = val
            return "updated"
    # New property: clone the style of an existing hidden property (usually
    # Datasheet or Footprint) so it matches whatever format version the file uses.
    template = None
    for p in sexpr.find_all(node, "property"):
        if str(p[1]) in ("Datasheet", "Footprint", "Description"):
            template = p
            break
    if template is not None:
        newp = copy.deepcopy(template)
        newp[1] = key
        newp[2] = val
        # drop "(id N)" from very old formats: KiCad renumbers anyway
        newp[:] = [x for x in newp if sexpr.head(x) != "id"]
        _set_hidden(newp, hidden)
    else:
        newp = [
            Sym("property"), key, val,
            [Sym("at"), Sym("0"), Sym("0"), Sym("0")],
            [Sym("effects"), [Sym("font"), [Sym("size"), Sym("1.27"), Sym("1.27")]],
             [Sym("hide"), Sym("yes" if hidden else "no")]],
        ]
    last = max((i for i, x in enumerate(node) if sexpr.head(x) == "property"), default=1)
    node.insert(last + 1, newp)
    return "added"


def _set_hidden(prop: list, hidden: bool) -> None:
    """Handle both '(hide yes)' and the older bare 'hide' token, wherever placed."""
    for container in [prop] + [x for x in prop if sexpr.head(x) == "effects"]:
        for i, x in enumerate(container):
            if sexpr.head(x) == "hide":
                container[i] = [Sym("hide"), Sym("yes" if hidden else "no")]
                return
            if isinstance(x, Sym) and x == "hide":
                if hidden:
                    return
                del container[i]
                return
    eff = sexpr.find(prop, "effects")
    if hidden and eff is not None:
        eff.append([Sym("hide"), Sym("yes")])


def rename_symbol(node: list, new_name: str) -> None:
    """Rename a top-level symbol node and its unit sub-symbols (NAME_u_s)."""
    old = str(node[1])
    node[1] = new_name
    for u in sexpr.find_all(node, "symbol"):
        un = str(u[1])
        if un.startswith(old + "_"):
            u[1] = new_name + un[len(old):]


_BAD_CHARS = re.compile(r'[\s:/\\"{}()]+')


def safe_symbol_name(s: str) -> str:
    return _BAD_CHARS.sub("_", s.strip()).strip("_") or "PART"


def pin_list(node: list) -> list[dict]:
    """Pins of a symbol node: number, name, electrical type, unit."""
    out = []
    for u in [node] + sexpr.find_all(node, "symbol"):
        unit = 0
        if u is not node:
            m = re.search(r"_(\d+)_\d+$", str(u[1]))
            unit = int(m.group(1)) if m else 0
        for p in sexpr.find_all(u, "pin"):
            name = sexpr.find(p, "name")
            num = sexpr.find(p, "number")
            out.append({"number": str(num[1]) if num else "", "name": str(name[1]) if name else "",
                        "type": str(p[1]) if len(p) > 1 else "", "unit": unit})
    out.sort(key=lambda d: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", d["number"])])
    return out
