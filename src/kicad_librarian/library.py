"""The Librarian: one object that ties config, lib tables and library files."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

from .config import Config, is_within, load_config, to_kicad_uri
from .footprints import FootprintInfo, FootprintLib
from .libtable import LibEntry, all_entries, global_table
from .symbols import SymbolInfo, SymbolLib


class LibraryError(ToolError):
    """An anticipated failure; its message is shown to Claude."""


class Librarian:
    def __init__(self, cfg: Config | None = None, project_dir: Path | None = None):
        self.cfg = cfg or load_config()
        self.project_dir = Path(project_dir) if project_dir else None
        self._entries: list[LibEntry] | None = None
        self._sym_cache: dict[Path, tuple[float, SymbolLib]] = {}

    # ---------------------------------------------------------- tables
    @property
    def entries(self) -> list[LibEntry]:
        if self._entries is None:
            self._entries = all_entries(self.cfg, self.project_dir)
        return self._entries

    def refresh(self) -> None:
        self._entries = None

    def entry(self, kind: str, nickname: str) -> LibEntry:
        for e in self.entries:
            if e.kind == kind and e.nickname == nickname:
                return e
        raise LibraryError(f"no {kind} library named '{nickname}' in the library tables")

    def find_entry(self, kind: str, nickname: str) -> LibEntry | None:
        try:
            return self.entry(kind, nickname)
        except LibraryError:
            return None

    def is_writable(self, e: LibEntry) -> bool:
        return is_within(e.path, self.cfg.library_root)

    def require_writable(self, e: LibEntry) -> None:
        if self.cfg.library_root is None:
            raise LibraryError(
                "library_root is not set in the librarian config, so writes are disabled. "
                f"Set it in {self.cfg.config_path}."
            )
        if not self.is_writable(e):
            raise LibraryError(
                f"library '{e.nickname}' ({e.path}) is outside library_root "
                f"({self.cfg.library_root}); refusing to modify it"
            )

    def user_entries(self, kind: str | None = None) -> list[LibEntry]:
        """Libraries under library_root (the user's own), else all non-stock ones."""
        out = []
        for e in self.entries:
            if kind and e.kind != kind:
                continue
            if self.cfg.library_root is not None:
                if self.is_writable(e):
                    out.append(e)
            elif not re.match(r"\$\{KICAD\d+_", e.uri):
                out.append(e)
        return out

    # ---------------------------------------------------------- symbols
    def symbol_lib(self, nickname: str) -> SymbolLib:
        """A fresh copy, safe to modify (not shared with the read cache)."""
        e = self.entry("symbol", nickname)
        if not e.path.exists():
            raise LibraryError(f"symbol library file not found: {e.path}")
        return SymbolLib.load(e.path, e.nickname)

    def _load_sym(self, e: LibEntry) -> SymbolLib:
        if not e.path.exists():
            raise LibraryError(f"symbol library file not found: {e.path}")
        mtime = e.path.stat().st_mtime
        cached = self._sym_cache.get(e.path)
        if cached and cached[0] == mtime:
            return cached[1]
        lib = SymbolLib.load(e.path, e.nickname)
        self._sym_cache[e.path] = (mtime, lib)
        return lib

    def iter_symbols(self, scope: str = "user") -> list[SymbolInfo]:
        ents = self.user_entries("symbol") if scope == "user" else [
            e for e in self.entries if e.kind == "symbol"]
        out: list[SymbolInfo] = []
        for e in ents:
            if e.disabled or not e.path.exists() or e.path.is_dir():
                continue
            try:
                out.extend(self._load_sym(e).symbols())
            except Exception:  # noqa: BLE001 - one bad lib shouldn't stop a search
                continue
        return out

    def save_symbol_lib(self, lib: SymbolLib) -> None:
        e = self.entry("symbol", lib.nickname) if self.find_entry("symbol", lib.nickname) else None
        if e is not None:
            self.require_writable(e)
        elif not is_within(lib.path, self.cfg.library_root):
            raise LibraryError(f"refusing to write {lib.path}: outside library_root")
        lib.save(self.cfg.library_root)
        self._sym_cache.pop(lib.path, None)

    # ---------------------------------------------------------- footprints
    def footprint_lib(self, nickname: str) -> FootprintLib:
        e = self.entry("footprint", nickname)
        return FootprintLib(e.path, e.nickname)

    def iter_footprints(self, scope: str = "user") -> list[FootprintInfo]:
        ents = self.user_entries("footprint") if scope == "user" else [
            e for e in self.entries if e.kind == "footprint"]
        out = []
        for e in ents:
            if e.disabled:
                continue
            out.extend(FootprintLib(e.path, e.nickname).footprints())
        return out

    def footprint_exists(self, lib_id: str) -> bool:
        if ":" not in lib_id:
            return False
        nick, name = lib_id.split(":", 1)
        e = self.find_entry("footprint", nick)
        return bool(e and (e.path / f"{name}.kicad_mod").exists())

    # ---------------------------------------------------------- creating
    def ensure_category_libs(self, category: str, register: bool = True,
                             dry_run: bool = False) -> dict:
        """Make sure symbol + footprint libraries exist for a category.

        Creates ``<root>/symbols/<cat>.kicad_sym`` and ``<root>/footprints/<cat>.pretty``
        and registers them in KiCad's global tables when missing.
        """
        if self.cfg.library_root is None:
            raise LibraryError("library_root is not set; cannot create libraries")
        actions = []
        sym_e = self.find_entry("symbol", category)
        fp_e = self.find_entry("footprint", category)
        for e in (sym_e, fp_e):
            if e is not None and not self.is_writable(e):
                raise LibraryError(
                    f"'{category}' is already the name of a {e.kind} library outside library_root "
                    f"({e.uri}), probably one of KiCad's stock libraries. Pick another name, "
                    f"e.g. '{category}_ICs' or 'My_{category}'.")
        root = self.cfg.library_root
        sym_path = sym_e.path if sym_e else root / self.cfg.symbols_subdir / f"{category}.kicad_sym"
        fp_path = fp_e.path if fp_e else root / self.cfg.footprints_subdir / f"{category}.pretty"

        if not sym_path.exists():
            actions.append(f"create {sym_path}")
            if not dry_run:
                SymbolLib.new(sym_path, category).save(None)
        if not fp_path.exists():
            actions.append(f"create {fp_path}")
            if not dry_run:
                fp_path.mkdir(parents=True, exist_ok=True)
        if register:
            for kind, entry, path in (("symbol", sym_e, sym_path), ("footprint", fp_e, fp_path)):
                if entry is None:
                    actions.append(f"register {kind} library '{category}' in global table")
                    if not dry_run:
                        t = global_table(self.cfg, kind)  # type: ignore[arg-type]
                        t.add(category, to_kicad_uri(path, self.cfg),
                              descr=f"{category} (managed by kicad-librarian)")
                        t.save(root)
        if not dry_run:
            self.refresh()
        out = {"symbol_library": str(sym_path), "footprint_library": str(fp_path),
               "actions": actions}
        if note := restart_note(actions):
            out["kicad_note"] = note
        return out

    def unregistered_libraries(self) -> list[dict]:
        """Libraries in library_root/symbols and /footprints that no library table lists,
        e.g. because KiCad overwrote the global table with its older in-memory copy."""
        root = self.cfg.library_root
        if root is None:
            return []
        known = {(e.kind, _canon(e.path)) for e in self.entries}
        found = []
        for kind, sub, pattern in (("symbol", self.cfg.symbols_subdir, "*.kicad_sym"),
                                   ("footprint", self.cfg.footprints_subdir, "*.pretty")):
            d = root / sub
            if not d.is_dir():
                continue
            for p in sorted(d.glob(pattern)):
                if (kind, _canon(p)) not in known:
                    found.append({"kind": kind, "nickname": p.stem if kind == "symbol" else p.name[:-7],
                                  "path": str(p)})
        return found

    def register_libraries(self, dry_run: bool = True) -> dict:
        """Register every unregistered library found under library_root."""
        missing = self.unregistered_libraries()
        actions, skipped = [], []
        for m in missing:
            if self.find_entry(m["kind"], m["nickname"]) is not None:
                skipped.append(f"{m['kind']} '{m['nickname']}': nickname already used by another path")
                continue
            actions.append(f"register {m['kind']} library '{m['nickname']}' in global table")
            if not dry_run:
                t = global_table(self.cfg, m["kind"])  # type: ignore[arg-type]
                t.add(m["nickname"], to_kicad_uri(Path(m["path"]), self.cfg),
                      descr=f"{m['nickname']} (managed by kicad-librarian)")
                t.save(self.cfg.library_root)
        if not dry_run:
            self.refresh()
        out = {"status": "dry_run" if dry_run else "registered", "actions": actions, "skipped": skipped}
        if not dry_run and (note := restart_note(actions)):
            out["kicad_note"] = note
        return out

    # ---------------------------------------------------------- lookups
    def find_by_field(self, key: str, val: str) -> list[SymbolInfo]:
        val_n = _norm(val)
        if not val_n:
            return []
        return [s for s in self.iter_symbols() if _norm(s.get_field(key, self.cfg)) == val_n]

    def duplicates(self, key: str = "mpn") -> dict[str, list[str]]:
        groups: dict[str, list[str]] = defaultdict(list)
        for s in self.iter_symbols():
            if s.extends:
                continue
            v = _norm(s.get_field(key, self.cfg))
            if v:
                groups[v].append(f"{s.library}:{s.name}")
        return {k: v for k, v in groups.items() if len(v) > 1}


RESTART_NOTE = (
    "KiCad reads its library tables only at startup: restart KiCad to see the new "
    "library. Until then, don't change anything in Preferences > Manage Symbol/Footprint "
    "Libraries and click OK: KiCad would save its older copy of the table and drop the new "
    "entry (library_status reports such libraries; register_libraries puts them back)."
)


def restart_note(actions: list[str]) -> str | None:
    return RESTART_NOTE if any(a.startswith("register ") for a in actions) else None


def _canon(p: Path) -> str:
    try:
        p = Path(p).resolve()
    except OSError:
        p = Path(p)
    return os.path.normcase(str(p))


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_]", "", (s or "")).upper()
