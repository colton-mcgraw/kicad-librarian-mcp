"""sym-lib-table / fp-lib-table reading and editing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import sexpr
from .backup import atomic_write, backup_file
from .config import Config, expand_kicad_path, kicad_config_dir, resolve_vars
from .sexpr import Sym

Kind = Literal["symbol", "footprint"]

TABLE_FILE = {"symbol": "sym-lib-table", "footprint": "fp-lib-table"}
TABLE_HEAD = {"symbol": "sym_lib_table", "footprint": "fp_lib_table"}


@dataclass
class LibEntry:
    nickname: str
    kind: Kind
    type: str
    uri: str
    path: Path  # uri with variables expanded
    options: str = ""
    descr: str = ""
    disabled: bool = False
    scope: str = "global"  # "global" or "project"

    def as_dict(self) -> dict:
        return {
            "nickname": self.nickname,
            "kind": self.kind,
            "type": self.type,
            "uri": self.uri,
            "path": str(self.path),
            "description": self.descr,
            "disabled": self.disabled,
            "scope": self.scope,
        }


class LibTable:
    def __init__(self, path: Path, kind: Kind, tree: list, scope: str = "global"):
        self.path = path
        self.kind = kind
        self.tree = tree
        self.scope = scope

    @classmethod
    def load(cls, path: Path, kind: Kind, scope: str = "global") -> "LibTable":
        if path.exists():
            tree = sexpr.parse(path.read_text(encoding="utf-8"))
        else:
            tree = [Sym(TABLE_HEAD[kind]), [Sym("version"), Sym("7")]]
        return cls(path, kind, tree, scope)

    def entries(self, variables: dict[str, str]) -> list[LibEntry]:
        out = []
        for lib in sexpr.find_all(self.tree, "lib"):
            uri = sexpr.value(lib, "uri", "") or ""
            out.append(
                LibEntry(
                    nickname=sexpr.value(lib, "name", "") or "",
                    kind=self.kind,
                    type=sexpr.value(lib, "type", "KiCad") or "KiCad",
                    uri=uri,
                    path=Path(expand_kicad_path(uri, variables)),
                    options=sexpr.value(lib, "options", "") or "",
                    descr=sexpr.value(lib, "descr", "") or "",
                    disabled=any(sexpr.head(x) == "disabled" for x in lib if isinstance(x, list)),
                    scope=self.scope,
                )
            )
        return out

    def has(self, nickname: str) -> bool:
        return any(sexpr.value(lib, "name") == nickname for lib in sexpr.find_all(self.tree, "lib"))

    def add(self, nickname: str, uri: str, descr: str = "") -> None:
        if self.has(nickname):
            raise ValueError(f"library '{nickname}' already exists in {self.path}")
        self.tree.append(
            [
                Sym("lib"),
                [Sym("name"), nickname],
                [Sym("type"), "KiCad"],
                [Sym("uri"), uri],
                [Sym("options"), ""],
                [Sym("descr"), descr],
            ]
        )

    def save(self, backup_root: Path | None) -> None:
        if backup_root is not None and self.path.exists():
            backup_file(self.path, backup_root)
        atomic_write(self.path, sexpr.dumps(self.tree) + "\n")


def load_tables(cfg: Config, project_dir: Path | None = None) -> dict[Kind, list[LibTable]]:
    """Global tables, plus project tables if ``project_dir`` is given.

    Project entries come first, matching KiCad's lookup order.
    """
    cfg_dir = kicad_config_dir(cfg.kicad_version)
    out: dict[Kind, list[LibTable]] = {"symbol": [], "footprint": []}
    for kind in ("symbol", "footprint"):
        if project_dir:
            p = Path(project_dir) / TABLE_FILE[kind]
            if p.exists():
                out[kind].append(LibTable.load(p, kind, "project"))
        out[kind].append(LibTable.load(cfg_dir / TABLE_FILE[kind], kind, "global"))
    return out


def _expand(table: LibTable, variables: dict[str, str], depth: int = 0) -> list[LibEntry]:
    """Entries of a table, following KiCad 10 nested-table rows (type "Table")."""
    out: list[LibEntry] = []
    for e in table.entries(variables):
        if e.type.lower() == "table":
            if depth < 4 and e.path.is_file() and not e.disabled:
                try:
                    nested = LibTable.load(e.path, table.kind, table.scope)
                    out.extend(_expand(nested, variables, depth + 1))
                except Exception:  # noqa: BLE001 - a broken nested table shouldn't hide the rest
                    pass
            continue
        out.append(e)
    return out


def all_entries(cfg: Config, project_dir: Path | None = None) -> list[LibEntry]:
    variables = resolve_vars(cfg)
    if project_dir:
        variables = {**variables, "KIPRJMOD": str(Path(project_dir).resolve())}
    entries: list[LibEntry] = []
    for tables in load_tables(cfg, project_dir).values():
        for t in tables:
            entries.extend(_expand(t, variables))
    return entries


def global_table(cfg: Config, kind: Kind) -> LibTable:
    return LibTable.load(kicad_config_dir(cfg.kicad_version) / TABLE_FILE[kind], kind, "global")
