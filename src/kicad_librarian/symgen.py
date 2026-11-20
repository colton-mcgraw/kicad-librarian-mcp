"""Generate KiCad box symbols from a pin table.

Pins are placed on a 2.54 mm grid around a rectangle:
  * power inputs named like VCC/VDD/VIN go on top, grounds on the bottom
  * inputs on the left, outputs on the right
  * everything else is split between left and right in pin-number order
A pin's ``side`` (left/right/top/bottom) overrides the automatic choice, and
pins keep the order they were given within a side.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .sexpr import Sym

GRID = 2.54
PIN_LEN = 2.54
FONT = 1.27
CHAR_W = 0.85  # approximate width of one character at 1.27 mm font

PIN_TYPES = {"input", "output", "bidirectional", "tri_state", "passive", "free",
             "unspecified", "power_in", "power_out", "open_collector", "open_emitter",
             "no_connect"}
TYPE_ALIASES = {
    "in": "input", "i": "input", "out": "output", "o": "output", "io": "bidirectional",
    "i/o": "bidirectional", "bidir": "bidirectional", "power": "power_in", "pwr": "power_in",
    "supply": "power_in", "ground": "power_in", "gnd": "power_in", "nc": "no_connect",
    "tristate": "tri_state", "oc": "open_collector", "od": "open_collector",
    "open_drain": "open_collector", "analog": "passive",
}
SIDES = ("left", "right", "top", "bottom")

_GND = re.compile(r"^(A|D|P|E)?(GND|VSS|VEE|PGND|AGND|DGND|EP|EPAD|PAD|THERMAL)\d*$|^V-$", re.I)
_PWR = re.compile(r"^(A|D|P)?(V(CC|DD|IN|BAT|BUS|S|\+|IO|REF|DDIO|CCIO)?|VDDA|VDDIO|AVDD|DVDD|VS\+)\d*$", re.I)


@dataclass
class Pin:
    number: str
    name: str
    type: str = "passive"
    side: str | None = None
    hidden: bool = False


def normalize_pins(raw: list[dict]) -> list[Pin]:
    pins, seen = [], set()
    for i, r in enumerate(raw):
        num = str(r.get("number", "")).strip()
        if not num:
            raise ValueError(f"pin #{i + 1} has no number")
        if num in seen:
            raise ValueError(f"duplicate pin number {num}")
        seen.add(num)
        t = str(r.get("type") or "passive").strip().lower().replace(" ", "_").replace("-", "_")
        t = TYPE_ALIASES.get(t, t)
        if t not in PIN_TYPES:
            raise ValueError(f"pin {num}: unknown type {r.get('type')!r}; use one of {sorted(PIN_TYPES)}")
        side = (r.get("side") or None)
        if side is not None:
            side = str(side).lower()
            if side not in SIDES:
                raise ValueError(f"pin {num}: side must be one of {SIDES}")
        pins.append(Pin(num, str(r.get("name") or "~").strip() or "~", t, side, bool(r.get("hidden"))))
    if not pins:
        raise ValueError("no pins given")
    return pins


def _natural(n: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", n)]


def assign_sides(pins: list[Pin]) -> dict[str, list[Pin]]:
    sides: dict[str, list[Pin]] = {s: [] for s in SIDES}
    rest = []
    for p in pins:
        if p.side:
            sides[p.side].append(p)
        elif p.type in ("power_in", "power_out") and _GND.match(p.name):
            sides["bottom"].append(p)
        elif p.type == "power_in" and _PWR.match(p.name):
            sides["top"].append(p)
        elif p.type == "power_in" and _GND.match(p.name) is None and p.name.upper().startswith("V"):
            sides["top"].append(p)
        elif p.type == "input":
            sides["left"].append(p)
        elif p.type in ("output", "power_out", "open_collector", "open_emitter", "tri_state"):
            sides["right"].append(p)
        elif p.type == "no_connect":
            sides["right"].append(p)
        else:
            rest.append(p)
    rest.sort(key=lambda p: _natural(p.number))
    for p in rest:  # balance left/right
        (sides["left"] if len(sides["left"]) <= len(sides["right"]) else sides["right"]).append(p)
    return sides


def _snap(v: float) -> float:
    return math.ceil(v / GRID - 1e-9) * GRID


def _fmt(v: float) -> Sym:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return Sym("0" if s in ("-0", "") else s)


def _font():
    return [Sym("effects"), [Sym("font"), [Sym("size"), _fmt(FONT), _fmt(FONT)]]]


def _prop(key: str, val: str, x: float, y: float, hidden: bool, justify: str | None = None) -> list:
    eff = _font()
    if justify:
        eff.append([Sym("justify"), Sym(justify)])
    if hidden:
        eff.append([Sym("hide"), Sym("yes")])
    return [Sym("property"), key, val, [Sym("at"), _fmt(x), _fmt(y), Sym("0")], eff]


def build_symbol(name: str, pins_raw: list[dict], *, reference: str = "U", value: str | None = None,
                 footprint: str = "", datasheet: str = "", description: str = "",
                 keywords: str = "", fields: dict[str, str] | None = None) -> tuple[list, dict]:
    """Return (symbol S-expression node, layout summary)."""
    pins = normalize_pins(pins_raw)
    sides = assign_sides(pins)
    longest = {s: max((len(p.name) for p in sides[s] if p.name != "~"), default=0) for s in SIDES}

    rows = max(len(sides["left"]), len(sides["right"]), 1)
    cols = max(len(sides["top"]), len(sides["bottom"]), 0)
    # width: room for left + right names side by side, and for top/bottom pin spacing
    name_w = (longest["left"] + longest["right"]) * CHAR_W + GRID
    width = max(_snap(name_w), _snap((cols + 1) * GRID), 4 * GRID)
    # height: rows of pins, plus room for rotated top/bottom names
    vert_names = (longest["top"] + longest["bottom"]) * CHAR_W
    height = max(_snap((rows + 1) * GRID), _snap(vert_names + 2 * GRID), 4 * GRID)
    # keep width/height an even number of grid steps so pin ends land on grid
    hw, hh = width / 2, height / 2
    # pin ends must sit on the 2.54 mm grid even when the body edge doesn't:
    # extend the pin length (2.54 or 3.81 mm) to reach the next grid line.
    end_x = _snap(hw + PIN_LEN)
    end_y = _snap(hh + PIN_LEN)
    len_x, len_y = round(end_x - hw, 4), round(end_y - hh, 4)

    def column(n: int, span_half: float) -> list[float]:
        """n positions roughly centred on 0, GRID apart, always on the grid."""
        start = (n // 2) * GRID
        return [round(start - i * GRID, 4) for i in range(n)]

    placed = []
    for i, y in enumerate(column(len(sides["left"]), hh)):
        placed.append((sides["left"][i], -end_x, y, 0, len_x))
    for i, y in enumerate(column(len(sides["right"]), hh)):
        placed.append((sides["right"][i], end_x, y, 180, len_x))
    for i, x in enumerate(column(len(sides["top"]), hw)):
        placed.append((sides["top"][len(sides["top"]) - 1 - i], x, end_y, 270, len_y))
    for i, x in enumerate(column(len(sides["bottom"]), hw)):
        placed.append((sides["bottom"][len(sides["bottom"]) - 1 - i], x, -end_y, 90, len_y))

    pin_nodes = []
    for p, x, y, ang, length in placed:
        node = [Sym("pin"), Sym(p.type), Sym("line"), [Sym("at"), _fmt(x), _fmt(y), Sym(str(ang))],
                [Sym("length"), _fmt(length)]]
        if p.hidden:
            node.append([Sym("hide"), Sym("yes")])
        node += [[Sym("name"), p.name, _font()], [Sym("number"), p.number, _font()]]
        pin_nodes.append(node)

    top_y = (end_y + GRID) if sides["top"] else hh + GRID
    bot_y = -(end_y + GRID) if sides["bottom"] else -hh - GRID
    node: list = [
        Sym("symbol"), name,
        [Sym("pin_names"), [Sym("offset"), Sym("0.254")]],
        [Sym("exclude_from_sim"), Sym("no")],
        [Sym("in_bom"), Sym("yes")],
        [Sym("on_board"), Sym("yes")],
        _prop("Reference", reference, -hw, top_y, False, "left"),
        _prop("Value", value or name, -hw, bot_y, False, "left"),
        _prop("Footprint", footprint, 0, 0, True),
        _prop("Datasheet", datasheet or "~", 0, 0, True),
        _prop("Description", description, 0, 0, True),
    ]
    if keywords:
        node.append(_prop("ki_keywords", keywords, 0, 0, True))
    for k, v in (fields or {}).items():
        node.append(_prop(k, v, 0, 0, True))
    node.append([Sym("symbol"), f"{name}_0_1",
                 [Sym("rectangle"), [Sym("start"), _fmt(-hw), _fmt(hh)], [Sym("end"), _fmt(hw), _fmt(-hh)],
                  [Sym("stroke"), [Sym("width"), Sym("0.254")], [Sym("type"), Sym("default")]],
                  [Sym("fill"), [Sym("type"), Sym("background")]]]])
    node.append([Sym("symbol"), f"{name}_1_1", *pin_nodes])
    node.append([Sym("embedded_fonts"), Sym("no")])

    summary = {
        "body_mm": [round(width, 3), round(height, 3)],
        "sides": {s: [f"{p.number}:{p.name}" for p in sides[s]] for s in SIDES if sides[s]},
        "pin_count": len(pins),
    }
    return node, summary
