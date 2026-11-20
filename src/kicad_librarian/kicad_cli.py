"""Thin wrapper around kicad-cli for format upgrades and load checks."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import Config


def find_kicad_cli(cfg: Config) -> str | None:
    candidates = [cfg.kicad_cli, os.environ.get("KICAD_CLI"), shutil.which("kicad-cli")]
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        candidates.append(str(Path(pf) / "KiCad" / cfg.kicad_version / "bin" / "kicad-cli.exe"))
    elif sys.platform == "darwin":
        candidates.append("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
    else:
        candidates += ["/usr/bin/kicad-cli", "/usr/local/bin/kicad-cli"]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def _run(cli: str, args: list[str], timeout: int = 120) -> tuple[int, str]:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
    p = subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, creationflags=flags)
    return p.returncode, (p.stdout + p.stderr).strip()


def upgrade_symbol_lib(cli: str, src: Path, dest: Path) -> tuple[bool, str]:
    code, out = _run(cli, ["sym", "upgrade", "--force", "-o", str(dest), str(src)])
    return code == 0 and dest.exists(), out


def upgrade_footprint_lib(cli: str, src: Path, dest: Path) -> tuple[bool, str]:
    code, out = _run(cli, ["fp", "upgrade", "--force", "-o", str(dest), str(src)])
    return code == 0 and dest.exists(), out


def check_symbol_lib(cfg: Config, path: Path) -> dict:
    """Load-test a .kicad_sym by having kicad-cli re-save it to a temp file."""
    cli = find_kicad_cli(cfg)
    if not cli:
        return {"checked_with": None, "ok": None,
                "message": "kicad-cli not found; set kicad_cli in the config"}
    with tempfile.TemporaryDirectory() as d:
        ok, out = upgrade_symbol_lib(cli, Path(path), Path(d) / "check.kicad_sym")
    return {"checked_with": cli, "ok": ok, "message": out[-2000:]}


def check_footprint_lib(cfg: Config, path: Path) -> dict:
    cli = find_kicad_cli(cfg)
    if not cli:
        return {"checked_with": None, "ok": None,
                "message": "kicad-cli not found; set kicad_cli in the config"}
    if Path(path).is_dir() and not any(Path(path).glob("*.kicad_mod")):
        # kicad-cli refuses to "convert" an empty library; KiCad itself loads it fine.
        return {"checked_with": cli, "ok": True, "message": "empty library (no footprints yet)"}
    with tempfile.TemporaryDirectory() as d:
        ok, out = upgrade_footprint_lib(cli, Path(path), Path(d) / "check.pretty")
    return {"checked_with": cli, "ok": ok, "message": out[-2000:]}


def check_board_file(cfg: Config, pcb: Path) -> dict:
    """Load a .kicad_pcb (with its .kicad_pro and .kicad_dru) by running DRC with kicad-cli.

    A board or rules file KiCad can't parse makes the run fail; the report's
    violation count is returned for information.
    """
    cli = find_kicad_cli(cfg)
    if not cli:
        return {"checked_with": None, "ok": None,
                "message": "kicad-cli not found; set kicad_cli in the config"}
    with tempfile.TemporaryDirectory() as d:
        report = Path(d) / "drc.json"
        code, out = _run(cli, ["pcb", "drc", "--format", "json", "-o", str(report), str(pcb)])
        info: dict = {"checked_with": cli, "ok": code == 0 and report.exists(), "message": out[-2000:]}
        if report.exists():
            import json
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
                info["drc_violations"] = len(data.get("violations", []))
                info["unconnected"] = len(data.get("unconnected_items", []))
            except ValueError:
                pass
    return info
