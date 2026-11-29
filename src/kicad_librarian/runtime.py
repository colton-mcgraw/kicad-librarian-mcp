"""Running from source / an installed package versus the standalone executable.

The release builds bundle Python and every dependency into one file (PyInstaller).
There ``sys.executable`` is the application itself, not a Python interpreter, so
anything that would run ``python -m <module>`` goes through `module_cmd`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
APP_NAME = "kicad-librarian"


def module_cmd(module: str) -> list[str]:
    """Command prefix that runs ``module``'s command line in a separate process."""
    if FROZEN:
        return [sys.executable, "--run-module", module]
    return [sys.executable, "-m", module]


def run_module(module: str, argv: list[str]) -> int:
    """The standalone executable's side of `module_cmd`."""
    if module == "easyeda2kicad":
        from easyeda2kicad.__main__ import main
        return int(main(argv) or 0)
    print(f"unknown module {module!r}", file=sys.stderr)
    return 2


def app_install_path() -> Path:
    """Where the setup keeps the standalone executable (the download can then be deleted)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / APP_NAME / "bin" / (APP_NAME + (".exe" if sys.platform == "win32" else ""))


def setup_command() -> str:
    """What a user types to run the setup with this installation."""
    if FROZEN:
        return f'"{sys.executable}" setup'
    return f'"{sys.executable}" -m kicad_librarian setup'


def selftest() -> int:
    """Check that everything a build must contain is there (used on release builds)."""
    import importlib

    from . import __version__
    from .installer import TEMPLATE
    from .projects import list_profiles

    for mod in ("kipy", "kipy.board_types", "kipy.project_types", "pypdf", "easyeda2kicad.__main__",
                "mcp.server.mcpserver", "kicad_librarian.server"):
        importlib.import_module(mod)
    profiles = list_profiles()
    assert len(profiles) >= 4 and all("error" not in p for p in profiles), profiles
    assert TEMPLATE.is_file(), TEMPLATE
    print(f"kicad-librarian {__version__} selftest ok ({'standalone' if FROZEN else 'python'})")
    return 0
