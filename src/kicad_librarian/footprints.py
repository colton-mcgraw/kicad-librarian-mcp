"""Reading and writing .pretty footprint libraries (.kicad_mod files)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr
from .backup import atomic_write, backup_file


@dataclass
class FootprintInfo:
    name: str
    library: str
    path: Path
    description: str = ""
    tags: str = ""
    attributes: list[str] = field(default_factory=list)
    pad_count: int = 0
    models: list[str] = field(default_factory=list)
    properties: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "library": self.library,
            "name": self.name,
            "lib_id": f"{self.library}:{self.name}",
            "description": self.description,
            "tags": self.tags,
            "attributes": self.attributes,
            "pads": self.pad_count,
            "models": self.models,
            "path": str(self.path),
        }


def load_footprint(path: Path) -> list:
    tree = sexpr.parse(Path(path).read_text(encoding="utf-8"))
    if sexpr.head(tree) not in ("footprint", "module"):
        raise ValueError(f"{path} is not a KiCad footprint")
    return tree


def footprint_info(path: Path, library: str) -> FootprintInfo:
    tree = load_footprint(path)
    attr = sexpr.find(tree, "attr")
    pads = {str(p[1]) for p in sexpr.find_all(tree, "pad") if len(p) > 1 and str(p[1])}
    props = {}
    for p in sexpr.find_all(tree, "property"):
        if len(p) > 2 and isinstance(p[2], str):
            props[str(p[1])] = str(p[2])
    for p in sexpr.find_all(tree, "fp_text"):  # pre-v8 reference/value
        if len(p) > 2:
            props.setdefault(str(p[1]).capitalize(), str(p[2]))
    return FootprintInfo(
        name=Path(path).stem,
        library=library,
        path=Path(path),
        description=sexpr.value(tree, "descr", "") or "",
        tags=sexpr.value(tree, "tags", "") or "",
        attributes=[str(a) for a in attr[1:]] if attr else [],
        pad_count=len(pads),
        models=[str(m[1]) for m in sexpr.find_all(tree, "model") if len(m) > 1],
        properties=props,
    )


class FootprintLib:
    def __init__(self, path: Path, nickname: str):
        self.path = Path(path)
        self.nickname = nickname

    def names(self) -> list[str]:
        if not self.path.is_dir():
            return []
        return sorted(p.stem for p in self.path.glob("*.kicad_mod"))

    def file(self, name: str) -> Path:
        return self.path / f"{name}.kicad_mod"

    def exists(self, name: str) -> bool:
        return self.file(name).exists()

    def info(self, name: str) -> FootprintInfo:
        return footprint_info(self.file(name), self.nickname)

    def footprints(self) -> list[FootprintInfo]:
        out = []
        for n in self.names():
            try:
                out.append(self.info(n))
            except Exception:  # noqa: BLE001 - skip unreadable files, audit reports them
                continue
        return out

    def write(self, name: str, tree: list, backup_root: Path | None) -> Path:
        target = self.file(name)
        if backup_root is not None and target.exists():
            backup_file(target, backup_root)
        if sexpr.head(tree) in ("footprint", "module") and len(tree) > 1:
            tree[1] = name
        atomic_write(target, sexpr.dumps(tree) + "\n")
        return target


def set_models(tree: list, new_path_for: dict[str, str]) -> None:
    """Rewrite (model "path" ...) entries using a mapping old->new."""
    for m in sexpr.find_all(tree, "model"):
        old = str(m[1])
        if old in new_path_for:
            m[1] = new_path_for[old]
