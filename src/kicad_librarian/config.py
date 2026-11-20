"""Locating KiCad's config, resolving path variables, and the librarian config.

The librarian config is a small TOML file. Its location is, in order:
  1. ``$KICAD_LIBRARIAN_CONFIG``
  2. ``%APPDATA%/kicad-librarian/config.toml`` (Windows)
     ``$XDG_CONFIG_HOME/kicad-librarian/config.toml`` (Linux, default ~/.config)
     ``~/Library/Application Support/kicad-librarian/config.toml`` (macOS)

The most important setting is ``library_root``: the server will only ever
write to libraries whose files live under this folder.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_KICAD_VERSION = "10.0"

# Canonical field names written on every part, and aliases we recognise when
# reading parts made by other tools (easyeda2kicad, Ki-nTree, hand-made ...).
DEFAULT_FIELDS = {
    "mpn": "MPN",
    "manufacturer": "Manufacturer",
    "lcsc": "LCSC",
    "mouser": "Mouser",
    "digikey": "DigiKey",
}
FIELD_ALIASES = {
    "mpn": ["MPN", "Mfr Part", "Manufacturer Part", "Manufacturer Part Number",
            "MFR PN", "MFN", "Part Number", "Manufacturer_Part_Number"],
    "manufacturer": ["Manufacturer", "Mfr", "MFR", "Manufacturer_Name"],
    "lcsc": ["LCSC", "LCSC Part", "LCSC Part #", "LCSC_PN", "JLCPCB", "JLC"],
    "mouser": ["Mouser", "Mouser Part", "Mouser PN", "Mouser_PN", "Mouser Part Number"],
    "digikey": ["DigiKey", "Digi-Key", "Digikey", "DigiKey Part", "Digi-Key_PN",
                "DigiKey_PN", "Digi-Key Part Number"],
}

# Category -> keywords. Matched against description, keywords, value,
# reference prefix and distributor category. Users override in config.toml.
# Names must not clash with KiCad's stock libraries (which include "Analog",
# "Interface", "Sensor", "Connector", "Diode", "LED", "power" ...).
DEFAULT_CATEGORIES: dict[str, list[str]] = {
    "Resistors": ["resistor", "ref:R", "res ", "thick film", "thin film"],
    "Capacitors": ["capacitor", "ref:C", "mlcc", "electrolytic", "tantalum"],
    "Inductors": ["inductor", "ref:L", "ferrite bead", "ref:FB", "choke"],
    "Diodes": ["diode", "schottky", "zener", "tvs", "rectifier", "ref:D"],
    "LEDs": ["led", "light emitting"],
    "Transistors": ["mosfet", "transistor", "bjt", "ref:Q", "jfet", "igbt"],
    "Power": ["regulator", "ldo", "buck", "boost", "dc-dc", "pmic", "charger",
              "power management", "voltage reference", "load switch"],
    "Microcontrollers": ["microcontroller", "mcu", "soc", "esp32", "stm32",
                         "rp2040", "atmega", "nrf52"],
    "Interface_ICs": ["usb", "uart", "can transceiver", "rs-485", "rs485",
                  "level shifter", "ethernet phy", "i2c", "interface"],
    "Sensors": ["sensor", "accelerometer", "gyroscope", "temperature",
                "humidity", "pressure", "imu", "hall"],
    "Analog_ICs": ["op amp", "opamp", "operational amplifier", "comparator",
               "adc", "dac", "amplifier"],
    "Memory": ["eeprom", "flash", "sram", "fram", "memory"],
    "Connectors": ["connector", "header", "receptacle", "socket", "terminal block",
                   "ref:J", "ref:P", "jst", "usb-c", "type-c"],
    "Electromechanical": ["switch", "button", "relay", "buzzer", "ref:SW", "ref:K"],
    "Crystals_Oscillators": ["crystal", "oscillator", "resonator", "ref:Y", "ref:X"],
    "Protection": ["fuse", "ptc", "esd", "varistor", "ref:F"],
}


@dataclass
class Config:
    kicad_version: str = DEFAULT_KICAD_VERSION
    library_root: Path | None = None
    # Optional KiCad path variable that points at library_root. When set, new
    # lib-table rows and 3D model paths use ${VAR}/... so the same libraries
    # work on Windows and Linux.
    library_root_var: str | None = None
    symbols_subdir: str = "symbols"
    footprints_subdir: str = "footprints"
    models_subdir: str = "3dmodels"
    fields: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_FIELDS))
    required_fields: list[str] = field(default_factory=lambda: ["mpn", "manufacturer"])
    # Symbol naming for newly imported parts: "mpn" or "source" (keep the
    # converter's name).
    symbol_naming: str = "mpn"
    categories: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_CATEGORIES.items()}
    )
    kicad_cli: str | None = None
    config_path: Path | None = None
    # Distributor credentials (config file [mouser]/[digikey] or environment)
    mouser_api_key: str | None = None
    digikey_client_id: str | None = None
    digikey_client_secret: str | None = None
    digikey_site: str = "US"
    digikey_currency: str = "USD"
    cache_dir: Path | None = None
    cache_hours: float = 24.0

    def field_name(self, key: str) -> str:
        return self.fields.get(key, DEFAULT_FIELDS.get(key, key))


def default_config_path() -> Path:
    env = os.environ.get("KICAD_LIBRARIAN_CONFIG")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "kicad-librarian" / "config.toml"


def load_config(path: Path | None = None) -> Config:
    return _apply_env(_load_file(path))


def _load_file(path: Path | None = None) -> Config:
    path = path or default_config_path()
    cfg = Config(config_path=path)
    if not path.exists():
        return cfg
    with open(path, "rb") as f:
        data = tomllib.load(f)
    if "kicad_version" in data:
        cfg.kicad_version = str(data["kicad_version"])
    if data.get("library_root"):
        cfg.library_root = Path(os.path.expandvars(str(data["library_root"]))).expanduser()
    cfg.library_root_var = data.get("library_root_var") or None
    for key in ("symbols_subdir", "footprints_subdir", "models_subdir", "symbol_naming"):
        if key in data:
            setattr(cfg, key, str(data[key]))
    if isinstance(data.get("fields"), dict):
        cfg.fields.update({k: str(v) for k, v in data["fields"].items()})
    if isinstance(data.get("required_fields"), list):
        cfg.required_fields = [str(x) for x in data["required_fields"]]
    if isinstance(data.get("categories"), dict):
        if data.get("replace_default_categories"):
            cfg.categories = {}
        for k, v in data["categories"].items():
            cfg.categories[str(k)] = [str(x) for x in v]
    cfg.kicad_cli = data.get("kicad_cli") or None
    mouser = data.get("mouser") or {}
    cfg.mouser_api_key = mouser.get("api_key") or None
    dk = data.get("digikey") or {}
    cfg.digikey_client_id = dk.get("client_id") or None
    cfg.digikey_client_secret = dk.get("client_secret") or None
    cfg.digikey_site = str(dk.get("site", cfg.digikey_site))
    cfg.digikey_currency = str(dk.get("currency", cfg.digikey_currency))
    if data.get("cache_dir"):
        cfg.cache_dir = Path(os.path.expandvars(str(data["cache_dir"]))).expanduser()
    if "cache_hours" in data:
        cfg.cache_hours = float(data["cache_hours"])
    return cfg


def _apply_env(cfg: Config) -> Config:
    """Environment variables override the config file (handy for secrets)."""
    cfg.mouser_api_key = os.environ.get("MOUSER_API_KEY") or cfg.mouser_api_key
    cfg.digikey_client_id = os.environ.get("DIGIKEY_CLIENT_ID") or cfg.digikey_client_id
    cfg.digikey_client_secret = os.environ.get("DIGIKEY_CLIENT_SECRET") or cfg.digikey_client_secret
    if cfg.cache_dir is None:
        cfg.cache_dir = default_config_path().parent / "cache"
    return cfg


# ---------------------------------------------------------------- KiCad paths

def kicad_config_dir(version: str = DEFAULT_KICAD_VERSION) -> Path:
    """Directory holding sym-lib-table, fp-lib-table and kicad_common.json."""
    env = os.environ.get("KICAD_CONFIG_HOME")
    if env:
        base = Path(env).expanduser()
        return base / version if (base / version).exists() else base
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "kicad"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Preferences" / "kicad"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "kicad"
    return base / version


def kicad_path_vars(version: str = DEFAULT_KICAD_VERSION) -> dict[str, str]:
    """Path variables KiCad would use: built-in defaults < kicad_common.json < environment."""
    major = version.split(".")[0]
    out: dict[str, str] = {}
    if sys.platform == "win32":
        share = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "KiCad" / version / "share" / "kicad"
    elif sys.platform == "darwin":
        share = Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport")
    else:
        share = Path("/usr/share/kicad")
    out[f"KICAD{major}_SYMBOL_DIR"] = str(share / "symbols")
    out[f"KICAD{major}_FOOTPRINT_DIR"] = str(share / "footprints")
    out[f"KICAD{major}_3DMODEL_DIR"] = str(share / "3dmodels")
    out[f"KICAD{major}_TEMPLATE_DIR"] = str(share / "template")

    common = kicad_config_dir(version) / "kicad_common.json"
    if common.exists():
        try:
            data = json.loads(common.read_text(encoding="utf-8"))
            vars_ = (data.get("environment") or {}).get("vars") or {}
            out.update({k: str(v) for k, v in vars_.items() if v is not None})
        except (OSError, ValueError):
            pass
    for k, v in os.environ.items():
        if k.startswith("KICAD") or k in out:
            out[k] = v
    return out


_VAR_RE = re.compile(r"\$\{([^}]+)\}|\$\(([^)]+)\)")


def expand_kicad_path(uri: str, variables: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name]
        return os.environ.get(name, m.group(0))

    return _VAR_RE.sub(sub, uri)


def root_var_defined(cfg: Config) -> bool:
    """True when KiCad itself knows library_root_var (Configure Paths or environment)."""
    if not cfg.library_root_var:
        return False
    return cfg.library_root_var in kicad_path_vars(cfg.kicad_version) or cfg.library_root_var in os.environ


def resolve_vars(cfg: Config) -> dict[str, str]:
    """KiCad's path variables, plus library_root_var -> library_root as a fallback
    so the server can find its own libraries even before the user defines the
    variable in KiCad."""
    variables = kicad_path_vars(cfg.kicad_version)
    if cfg.library_root_var and cfg.library_root and cfg.library_root_var not in variables:
        variables[cfg.library_root_var] = str(cfg.library_root)
    return variables


def to_kicad_uri(path: Path, cfg: Config) -> str:
    """Express ``path`` using ${library_root_var} when KiCad knows that variable
    (portable between machines); otherwise use the absolute path so KiCad can
    always resolve it."""
    path = Path(path)
    if cfg.library_root and cfg.library_root_var and root_var_defined(cfg):
        try:
            rel = path.resolve().relative_to(cfg.library_root.resolve())
            return "${" + cfg.library_root_var + "}/" + rel.as_posix()
        except ValueError:
            pass
    return path.as_posix()


def is_within(path: Path, root: Path | None) -> bool:
    if root is None:
        return False
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False
