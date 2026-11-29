"""Files the server writes, loaded by the real kicad-cli. Skipped when KiCad isn't installed.

conftest's ``env`` fixture hides kicad-cli, so the binary is located here at import time:
$KICAD_LIBRARIAN_TEST_KICAD_CLI, then PATH, then the default install locations.
"""

import os
import shutil
import sys
from pathlib import Path

import pytest

from kicad_librarian import create, kicad_cli, projects
from kicad_librarian.config import Config
from kicad_librarian.library import Librarian


def _find_cli():
    cands = [os.environ.get("KICAD_LIBRARIAN_TEST_KICAD_CLI"), shutil.which("kicad-cli")]
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        cands.append(str(Path(pf) / "KiCad" / "10.0" / "bin" / "kicad-cli.exe"))
    elif sys.platform == "darwin":
        cands.append("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")
    else:
        cands += ["/usr/bin/kicad-cli", "/usr/local/bin/kicad-cli"]
    return next((c for c in cands if c and Path(c).exists()), None)


CLI = _find_cli()
pytestmark = pytest.mark.skipif(CLI is None, reason="kicad-cli not installed")


@pytest.fixture(autouse=True)
def user_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("KICAD_LIBRARIAN_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "kicad"))


def _check_board(pcb):
    res = kicad_cli.check_board_file(Config(kicad_cli=CLI), pcb)
    assert res["checked_with"] == CLI
    assert res["ok"] is True, res["message"]
    return res


@pytest.mark.parametrize("name", ["jlcpcb-2layer", "jlcpcb-4layer", "pcbway-2layer", "pcbway-4layer"])
def test_new_project_board_loads_in_kicad(tmp_path, name):
    projects.new_project(str(tmp_path), "demo", projects.load_profile(name), dry_run=False)
    _check_board(tmp_path / "demo" / "demo.kicad_pcb")


def test_applied_profile_board_loads_in_kicad(tmp_path):
    projects.new_project(str(tmp_path), "p", projects.load_profile("jlcpcb-2layer"), dry_run=False)
    pro = tmp_path / "p" / "p.kicad_pro"
    prof = projects.load_profile("pcbway-2layer")
    res = projects.apply(pro, dict(prof, board=dict(prof["board"], finish="ENIG", thickness=1.2)),
                         None, None, dry_run=False)
    assert res["status"] == "applied" and not res["skipped"]
    _check_board(pro.with_suffix(".kicad_pcb"))


def test_generated_symbol_and_footprint_load_in_kicad(env):
    cfg = Config(library_root=env["root"], library_root_var="MYLIBS", kicad_cli=CLI)
    lib = Librarian(cfg)
    pins = [{"number": "1", "name": "IN", "type": "input"}, {"number": "2", "name": "GND", "type": "power_in"},
            {"number": "3", "name": "OUT", "type": "output"}, {"number": "4", "name": "EN", "type": "input"}]
    sym = create.create_symbol(lib, "Power", "TEST-LDO", pins, reference="U", value=None, footprint="",
                               datasheet="", description="test LDO", keywords="", fields={"mpn": "TEST-LDO"},
                               dry_run=False, overwrite=False)
    assert sym["validation"]["ok"] is True, sym["validation"]["message"]
    res = kicad_cli.check_symbol_lib(cfg, env["root"] / "symbols" / "Power.kicad_sym")
    assert res["checked_with"] == CLI and res["ok"] is True, res["message"]

    fp = create.create_footprint(lib, "Power", "gullwing",
                                 {"pins": 8, "pitch": 1.27, "span": 6.0, "body_length": 4.9,
                                  "body_width": 3.9, "lead_length": 0.835, "lead_width": 0.42},
                                 name=None, model=None, dry_run=False, overwrite=False)
    assert fp["validation"]["ok"] is True, fp["validation"]["message"]
    res = kicad_cli.check_footprint_lib(cfg, env["root"] / "footprints" / "Power.pretty")
    assert res["checked_with"] == CLI and res["ok"] is True, res["message"]
