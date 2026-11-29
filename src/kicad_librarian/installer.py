"""``python -m kicad_librarian setup``: one-time setup of everything around the server.

It does what the README used to ask the user to do by hand:

1. writes the librarian config (``config.toml``) with ``library_root``;
2. creates the library folders (symbols / footprints / 3dmodels);
3. points KiCad at them: defines the path variable in ``kicad_common.json`` and
   registers a symbol + footprint library per category in the global library tables;
4. adds the server to Claude Desktop's ``claude_desktop_config.json``.

The standalone executable (release builds) first copies itself to a permanent place,
so the downloaded file can be deleted, and registers that copy with Claude Desktop.

Every step is idempotent, so running it again only does what is still missing.
Files that already exist are backed up before they change, and nothing is written
until all checks pass.
"""

from __future__ import annotations

import argparse
import json
import filecmp
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .backup import atomic_write, backup_file
from .config import (Config, DEFAULT_KICAD_VERSION, default_config_path, kicad_config_dir,
                     load_config)
from . import runtime
from .library import Librarian, LibraryError

SERVER_NAME = "kicad-librarian"
DEFAULT_VAR = "MY_LIBS"
TEMPLATE = Path(__file__).parent / "config_template.toml"
KICAD_PROCESSES = ("kicad", "pcbnew", "eeschema")


class SetupError(Exception):
    """A check failed; nothing has been written."""


# ------------------------------------------------------------------ locations

def default_library_root() -> Path:
    from .projects import documents_dir
    return documents_dir() / "KiCad" / "my-libraries"


def claude_config_paths() -> list[Path]:
    """Claude Desktop config files to update.

    The Microsoft Store build of Claude Desktop can keep its settings in a per-package
    copy of AppData instead of %APPDATA%\\Claude. Every copy that exists is updated; if
    none exists yet, the first Claude folder found gets a new file. Empty when Claude
    Desktop doesn't seem to be installed.
    """
    name = "claude_desktop_config.json"
    if sys.platform == "win32":
        dirs = [Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Claude"]
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        dirs += sorted((local / "Packages").glob("Claude_*/LocalCache/Roaming/Claude"))
    elif sys.platform == "darwin":
        dirs = [Path.home() / "Library" / "Application Support" / "Claude"]
    else:
        dirs = [Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Claude"]
    existing = [d / name for d in dirs if (d / name).is_file()]
    if existing:
        return existing
    return [d / name for d in dirs if d.is_dir()][:1]


def kicad_running() -> bool | None:
    """True/False, or None when it can't be told."""
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                 timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout.lower()
            return any(f'"{p}.exe"' in out for p in KICAD_PROCESSES)
        return any(subprocess.run(["pgrep", "-x", p], capture_output=True, timeout=20).returncode == 0
                   for p in KICAD_PROCESSES)
    except (OSError, subprocess.SubprocessError):
        return None


def _same_path(a: str | Path, b: str | Path) -> bool:
    def canon(p):
        return os.path.normcase(os.path.normpath(os.path.expanduser(str(p)))).rstrip("\\/")
    return canon(a) == canon(b)


# ------------------------------------------------------------------ the steps

class Setup:
    """Works out what is missing (`plan`) and does it (`apply`)."""

    def __init__(self, library_root: Path | None = None, var: str | None = None,
                 categories: str = "default", kicad: bool = True, claude: bool = True,
                 claude_config: Path | None = None, reload: bool = False,
                 kicad_version: str | None = None):
        self.config_path = default_config_path()
        self.backup_root = self.config_path.parent      # never inside the (maybe shared) library folder
        try:
            old = load_config()
        except ValueError as e:  # tomllib.TOMLDecodeError
            raise SetupError(f"{self.config_path} is not valid TOML ({e}); fix it first") from e
        self.config_exists = self.config_path.exists()
        self.old_root, self.old_var = old.library_root, old.library_root_var

        root = Path(library_root).expanduser() if library_root else (old.library_root or default_library_root())
        self.root = Path(os.path.abspath(root))
        if self.old_root and not _same_path(self.old_root, self.root):
            raise SetupError(
                f"{self.config_path} already sets library_root = {self.old_root}. Edit that file to "
                "move your libraries, or run setup without --library-root to keep it.")
        self.var = var or old.library_root_var or (None if self.old_root else DEFAULT_VAR)
        if self.var and not re.fullmatch(r"[A-Z][A-Z0-9_]*", self.var):
            raise SetupError("--var must be capital letters, digits and '_' (e.g. MY_LIBS)")
        if self.old_var and self.var != self.old_var:
            raise SetupError(f"{self.config_path} already sets library_root_var = {self.old_var}.")

        self.cfg = old
        self.cfg.library_root, self.cfg.library_root_var = self.root, self.var
        if kicad_version:
            self.cfg.kicad_version = kicad_version
        if categories == "default":
            self.categories = list(self.cfg.categories)
        elif categories in ("none", ""):
            self.categories = []
        else:
            self.categories = [c.strip() for c in categories.split(",") if c.strip()]
        for c in self.categories:
            if not c.replace("_", "").replace("-", "").isalnum():
                raise SetupError(f"category '{c}': names may contain only letters, digits, '_' and '-'")

        self.do_kicad, self.do_claude, self.reload = kicad, claude, reload
        self.kicad_dir = kicad_config_dir(self.cfg.kicad_version)
        self.claude_paths = [Path(claude_config)] if claude_config else claude_config_paths()
        self.notes: list[str] = []

    # ---- 0: the standalone executable keeps a copy of itself
    def _program(self, dry_run: bool) -> list[str]:
        if not runtime.FROZEN:
            return []
        src, dst = Path(sys.executable).resolve(), runtime.app_install_path()
        if dst.is_file() and (src == dst.resolve() or filecmp.cmp(src, dst, shallow=False)):
            return []
        if dst.is_file():
            try:
                with open(dst, "r+b"):
                    pass
            except OSError as e:
                raise SetupError(
                    f"The installed program {dst} is in use, so it can't be updated. Quit Claude "
                    "Desktop from its tray icon (closing the window isn't enough) and run this again.") from e
        if not dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".new")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        return [f"{'update' if dst.is_file() and dry_run else 'install'} the program in {dst.parent}"]

    # ---- 1 + 2: config file and folders
    def _config(self, dry_run: bool) -> list[str]:
        acts = []
        if not self.config_exists:
            acts.append(f"write config {self.config_path}")
            if not dry_run:
                var_line = f'library_root_var = "{self.var}"' if self.var else f'# library_root_var = "{DEFAULT_VAR}"'
                text = (TEMPLATE.read_text(encoding="utf-8")
                        .replace('"@LIBRARY_ROOT@"', json.dumps(self.root.as_posix(), ensure_ascii=False))
                        .replace("@LIBRARY_ROOT_VAR_LINE@", var_line)
                        .replace("${MY_LIBS}", "${" + (self.var or DEFAULT_VAR) + "}"))
                atomic_write(self.config_path, text)
        else:
            add = []
            if self.old_root is None:
                add.append("library_root = " + json.dumps(self.root.as_posix(), ensure_ascii=False))
            if self.var and self.old_var is None:
                add.append(f'library_root_var = "{self.var}"')
            if add:
                acts.append(f"add to config {self.config_path}: " + "; ".join(add))
                if not dry_run:
                    backup_file(self.config_path, self.backup_root)
                    text = self.config_path.read_text(encoding="utf-8")
                    # top-level keys must come before the first [table]
                    atomic_write(self.config_path, "\n".join(add) + "\n" + text)
        return acts

    def _folders(self, dry_run: bool) -> list[str]:
        from .projects import user_profile_dir
        acts = []
        subs = (self.cfg.symbols_subdir, self.cfg.footprints_subdir, self.cfg.models_subdir)
        for d in [self.root / s for s in subs] + [user_profile_dir()]:
            if not d.is_dir():
                acts.append(f"create folder {d}")
                if not dry_run:
                    d.mkdir(parents=True, exist_ok=True)
        return acts

    # ---- 3: KiCad
    def _check_kicad(self) -> None:
        missing = [n for n in ("kicad_common.json", "sym-lib-table", "fp-lib-table")
                   if not (self.kicad_dir / n).is_file()]
        if missing:
            raise SetupError(
                f"KiCad {self.cfg.kicad_version} has no settings yet ({', '.join(missing)} not found in "
                f"{self.kicad_dir}). Start KiCad once, open the symbol and footprint editors so it "
                "sets up its library tables, close it, and run setup again. (--no-kicad skips this part.)")
        self._common()  # must parse

    def _common(self) -> dict:
        path = self.kicad_dir / "kicad_common.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise SetupError(f"{path} is not valid JSON ({e}); not touching it") from e
        if not isinstance(data, dict):
            raise SetupError(f"{path} has an unexpected layout; not touching it")
        return data

    def _path_var(self, dry_run: bool) -> list[str]:
        if not self.var:
            return []
        data = self._common()
        env = data.get("environment")
        vars_ = (env.get("vars") if isinstance(env, dict) else None) or {}
        cur = vars_.get(self.var)
        if cur and _same_path(cur, self.root):
            return []
        if cur:
            raise SetupError(
                f"KiCad's path variable {self.var} already points at {cur}, not {self.root}. "
                "Pick another name with --var, or change it in KiCad under Preferences > Configure Paths.")
        if self.var in os.environ and not _same_path(os.environ[self.var], self.root):
            self.notes.append(f"The environment variable {self.var}={os.environ[self.var]} overrides "
                              "KiCad's setting of the same name; remove it or use another --var.")
        if not dry_run:
            path = self.kicad_dir / "kicad_common.json"
            backup_file(path, self.backup_root)
            if not isinstance(env, dict):
                env = data["environment"] = {}
            env["vars"] = {**vars_, self.var: str(self.root)}
            atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return [f"define KiCad path variable {self.var} = {self.root}"]

    def _libraries(self, dry_run: bool) -> list[str]:
        lib = Librarian(self.cfg)
        acts: list[str] = []
        try:
            for cat in self.categories:
                acts += lib.ensure_category_libs(cat, dry_run=dry_run)["actions"]
            # libraries already in the folders (an existing collection, or dropped by KiCad)
            res = lib.register_libraries(dry_run=dry_run)
        except LibraryError as e:
            raise SetupError(f"{e} (choose categories with --categories A,B,C)") from e
        acts += [a for a in res["actions"] if a not in acts]
        self.notes += [f"not registered: {s}" for s in res["skipped"]]
        return acts

    # ---- 4: Claude Desktop
    def server_entry(self, existing: dict | None = None) -> dict:
        existing = existing if isinstance(existing, dict) else {}
        if runtime.FROZEN:
            entry = {"command": str(runtime.app_install_path()), "args": ["--serve"]}
        else:
            keep_reload = "--reload" in (existing.get("args") or [])
            entry = {"command": sys.executable,
                     "args": ["-m", "kicad_librarian"] + (["--reload"] if self.reload or keep_reload else [])}
        if existing.get("env"):
            entry["env"] = existing["env"]
        return entry

    def _claude(self, dry_run: bool) -> list[str]:
        acts = []
        for path in self.claude_paths:
            data: dict = {}
            if path.is_file() and path.read_bytes().strip():
                try:
                    data = json.loads(path.read_text(encoding="utf-8-sig"))
                except ValueError as e:
                    raise SetupError(f"{path} is not valid JSON ({e}); fix it or use --no-claude") from e
                if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
                    raise SetupError(f"{path} has an unexpected layout; not touching it (--no-claude skips it)")
            servers = data.get("mcpServers", {})
            entry = self.server_entry(servers.get(SERVER_NAME))
            if servers.get(SERVER_NAME) == entry:
                continue
            verb = "update" if SERVER_NAME in servers else "add"
            acts.append(f"{verb} '{SERVER_NAME}' in Claude Desktop config {path}")
            if not dry_run:
                backup_file(path, self.backup_root)
                data["mcpServers"] = {**servers, SERVER_NAME: entry}
                atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return acts

    # ---- all of it
    def run(self, dry_run: bool) -> list[str]:
        """The actions still needed; with dry_run=False they are carried out."""
        self.notes = []
        acts = self._program(dry_run) + self._config(dry_run) + self._folders(dry_run)
        if self.do_kicad:
            self._check_kicad()
            acts += self._path_var(dry_run) + self._libraries(dry_run)
        if self.do_claude:
            if self.claude_paths:
                acts += self._claude(dry_run)
            else:
                self.notes.append(
                    "Claude Desktop's config folder wasn't found, so the server was not added to it. "
                    "Install Claude Desktop and run setup again, pass --claude-config PATH, or add this "
                    'under "mcpServers" yourself:\n    '
                    + json.dumps({SERVER_NAME: self.server_entry()}, indent=2).replace("\n", "\n    "))
        return acts

    def plan(self) -> list[str]:
        acts = self.run(dry_run=True)
        touches_kicad = any(a.startswith(("define KiCad", "register ")) for a in acts)
        if touches_kicad and kicad_running():
            raise SetupError(
                "KiCad is running. It rewrites its settings and library tables when it closes, which "
                "would undo this setup. Close KiCad (all windows) and run setup again.")
        return acts

    def apply(self) -> list[str]:
        return self.run(dry_run=False)


# ------------------------------------------------------------------ command line

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kicad-librarian setup" if runtime.FROZEN else "python -m kicad_librarian setup",
        description="Set up kicad-librarian: config file, library folders, KiCad's path variable and "
                    "library tables, and Claude Desktop's server list. Safe to run again.")
    p.add_argument("--library-root", metavar="DIR",
                   help="folder for your libraries (default: the one in the config, else "
                        "Documents/KiCad/my-libraries)")
    p.add_argument("--var", metavar="NAME",
                   help=f"KiCad path variable that will point at the library folder (default {DEFAULT_VAR})")
    p.add_argument("--categories", default="default", metavar="LIST",
                   help="category libraries to create: 'default' (the built-in set), 'none', or A,B,C")
    p.add_argument("--kicad-version", metavar="X.Y", help=f"default {DEFAULT_KICAD_VERSION}")
    p.add_argument("--no-kicad", action="store_true", help="don't touch KiCad's settings or library tables")
    p.add_argument("--no-claude", action="store_true", help="don't touch Claude Desktop's config")
    p.add_argument("--claude-config", metavar="FILE", help="Claude Desktop config file, if not found automatically")
    p.add_argument("--reload", action="store_true",
                   help="start the server with --reload (hot reload, for developing the server)")
    p.add_argument("--dry-run", action="store_true", help="show what would be done and stop")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    interactive = sys.stdin is not None and sys.stdin.isatty() and not args.yes and not args.dry_run
    try:
        root = args.library_root
        if interactive and not root and load_config().library_root is None:
            default = default_library_root()
            root = input(f"Folder for your KiCad libraries [{default}]: ").strip().strip('"') or None
        s = Setup(library_root=root, var=args.var, categories=args.categories,
                  kicad=not args.no_kicad, claude=not args.no_claude,
                  claude_config=args.claude_config, reload=args.reload,
                  kicad_version=args.kicad_version)
        print(f"Library folder : {s.root}")
        print(f"Config file    : {s.config_path}")
        if s.do_kicad:
            print(f"KiCad settings : {s.kicad_dir}")
        if s.do_claude and s.claude_paths:
            print(f"Claude Desktop : {', '.join(map(str, s.claude_paths))}")
        acts = s.plan()
        if not acts:
            print("\nEverything is already set up. Nothing to do.")
            _print_notes(s)
            return 0
        print("\nTo do:")
        for a in acts:
            print(f"  - {a}")
        if args.dry_run:
            _print_notes(s)
            print("\nDry run: nothing was changed.")
            return 0
        if interactive and input("\nProceed? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            print("Cancelled; nothing was changed.")
            return 2
        done = s.apply()
    except SetupError as e:
        print(f"\nSetup stopped, nothing was changed:\n  {e}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.", file=sys.stderr)
        return 2
    print(f"\nDone ({len(done)} changes). Changed files were backed up under "
          f"{s.backup_root / '.librarian-backups'} and the library folder.")
    _print_notes(s)
    print("\nNext:")
    if any(a.startswith(("define KiCad", "register ")) for a in done):
        print("  - Start KiCad; the new libraries appear in the symbol and footprint choosers.")
    if any("Claude Desktop config" in a for a in done):
        print("  - Quit Claude Desktop from its tray icon (closing the window isn't enough) and start it again.")
    print('  - Ask Claude: "Run library_status."')
    print(f"  - Optional: add Mouser / DigiKey keys to {s.config_path}")
    return 0


def _print_notes(s: Setup) -> None:
    for n in s.notes:
        print(f"\nNote: {n}")
