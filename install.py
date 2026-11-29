#!/usr/bin/env python3
"""Install or update kicad-librarian-mcp and set it up, in one step.

    python install.py                  # install, then run the setup
    python install.py --dry-run        # install, then only show what setup would do
    python install.py --library-root D:/KiCad/libs --yes

It creates a private Python environment, installs the server into it, and runs
`python -m kicad_librarian setup`, which writes the config, creates the library
folders, points KiCad at them and adds the server to Claude Desktop. Options it
doesn't know (see `--help-setup`) are passed on to the setup.

Run it again to update. Quit Claude Desktop first (from its tray icon) so the
running server doesn't hold the old files.

Needs only Python 3.11+; KiCad 10 must have been started once.
"""

import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path

SOURCE = "https://github.com/colton-mcgraw/kicad-librarian-mcp/archive/refs/heads/main.zip"
HERE = Path(__file__).resolve().parent


def default_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "kicad-librarian" / "venv"


def main() -> int:
    if sys.version_info < (3, 11):
        print(f"Python 3.11 or newer is needed (this is {sys.version.split()[0]}).", file=sys.stderr)
        return 1
    p = argparse.ArgumentParser(description="Install kicad-librarian-mcp and run its setup.",
                                epilog="Other options are passed to the setup; see --help-setup.")
    p.add_argument("--dir", type=Path, default=default_dir(), metavar="DIR",
                   help="where to put the Python environment (default: %(default)s)")
    p.add_argument("--source", metavar="SRC",
                   help="what to install: a folder, archive URL or pip requirement "
                        "(default: this folder if it is a checkout, else the latest from GitHub)")
    p.add_argument("--no-setup", action="store_true", help="only install; don't run the setup")
    p.add_argument("--help-setup", action="store_true", help="show the setup's options and exit")
    args, setup_args = p.parse_known_args()

    local = (HERE / "pyproject.toml").is_file() and (HERE / "src" / "kicad_librarian").is_dir()
    what = [args.source] if args.source else (["-e", str(HERE)] if local else [SOURCE])

    env_dir = args.dir.expanduser().resolve()
    python = env_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.exists():
        print(f"Creating Python environment in {env_dir}")
        try:
            venv.EnvBuilder(with_pip=True).create(env_dir)
        except (subprocess.CalledProcessError, OSError) as e:
            print(f"Could not create it: {e}\nOn Debian/Ubuntu, install the 'python3-venv' package first.",
                  file=sys.stderr)
            return 1

    print(f"Installing {what[-1]}")
    pip = [str(python), "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", "--quiet", *what]
    if subprocess.run(pip).returncode != 0:
        print("\nInstall failed (see above). If Claude Desktop is running, quit it from its tray "
              "icon and try again.", file=sys.stderr)
        return 1

    if args.help_setup:
        return subprocess.run([str(python), "-m", "kicad_librarian", "setup", "--help"]).returncode
    if args.no_setup:
        print(f'Installed. Set up later with: "{python}" -m kicad_librarian setup')
        return 0
    print()
    return subprocess.run([str(python), "-m", "kicad_librarian", "setup", *setup_args]).returncode


if __name__ == "__main__":
    sys.exit(main())
