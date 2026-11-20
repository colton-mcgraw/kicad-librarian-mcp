import shutil
from pathlib import Path

import pytest

from kicad_librarian.config import Config
from kicad_librarian.library import Librarian

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A fake KiCad config dir + a library_root holding one category library."""
    kicad_home = tmp_path / "kicad-config"
    cfg_dir = kicad_home / "10.0"
    cfg_dir.mkdir(parents=True)
    root = tmp_path / "libs"
    (root / "symbols").mkdir(parents=True)
    (root / "footprints").mkdir(parents=True)
    shutil.copy(FIX / "Power.kicad_sym", root / "symbols" / "Power.kicad_sym")
    shutil.copytree(FIX / "Power.pretty", root / "footprints" / "Power.pretty")
    stock = tmp_path / "stock"
    (stock / "symbols").mkdir(parents=True)
    shutil.copy(FIX / "Power.kicad_sym", stock / "symbols" / "Device.kicad_sym")

    (cfg_dir / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        '  (lib (name "Device")(type "KiCad")(uri "${KICAD10_SYMBOL_DIR}/Device.kicad_sym")(options "")(descr "stock"))\n'
        '  (lib (name "Power")(type "KiCad")(uri "${MYLIBS}/symbols/Power.kicad_sym")(options "")(descr ""))\n'
        ")\n"
    )
    (cfg_dir / "fp-lib-table").write_text(
        "(fp_lib_table\n  (version 7)\n"
        '  (lib (name "Power")(type "KiCad")(uri "${MYLIBS}/footprints/Power.pretty")(options "")(descr ""))\n'
        ")\n"
    )
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(kicad_home))
    monkeypatch.setenv("MYLIBS", str(root))
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(stock / "symbols"))
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-such-kicad-cli"))
    monkeypatch.delenv("PATH", raising=False)  # ensure no real kicad-cli is found
    cfg = Config(library_root=root, library_root_var="MYLIBS")
    return {"cfg": cfg, "root": root, "cfg_dir": cfg_dir, "lib": Librarian(cfg)}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never touch the network; distributor calls use canned responses."""
    import urllib.request

    def blocked(*a, **k):
        raise urllib.error.URLError("network disabled in tests")

    import urllib.error  # noqa: F401
    monkeypatch.setattr(urllib.request, "urlopen", blocked)
