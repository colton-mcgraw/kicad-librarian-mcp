"""Footprint generators for common packages, using IPC-7351-style land math.

All dimensions are in millimetres and are the *nominal* values from the
datasheet's package drawing. Fillet goals are IPC-7351 density level B
(nominal). The result is a sensible starting point; check it against the
manufacturer's recommended land pattern when the datasheet has one.

Packages:
  gullwing  SOIC / SOP / SSOP / TSSOP / MSOP (two rows of gull-wing leads)
  sot23     SOT-23-3/5/6, SOT-23 style (gull-wing, uneven pin counts per side)
  nolead    QFN / DFN / SON (2 or 4 sides, optional exposed pad)
  chip      2-terminal chip parts (0402, 0603, ... or custom length/width)
  header    through-hole pin headers / sockets (1 or 2 rows)
"""

from __future__ import annotations

from dataclasses import dataclass

from .sexpr import Sym

COURTYARD = 0.25
SILK_W = 0.12
FAB_W = 0.1
CRT_W = 0.05

# IPC-7351 nominal (B) fillets: toe, heel, side
GULLWING = (0.35, 0.35, 0.03)
NOLEAD = (0.30, 0.00, 0.00)  # QFN/DFN; heel fillet 0, side 0 (periphery)
CHIP = (0.35, 0.00, 0.00)

# imperial code -> (length, width, terminal length) nominal mm
CHIP_SIZES = {
    "0201": (0.6, 0.3, 0.15), "0402": (1.0, 0.5, 0.25), "0603": (1.6, 0.8, 0.35),
    "0805": (2.0, 1.25, 0.4), "1206": (3.2, 1.6, 0.5), "1210": (3.2, 2.5, 0.5),
    "1812": (4.5, 3.2, 0.6), "2010": (5.0, 2.5, 0.6), "2512": (6.3, 3.2, 0.6),
}


def f(v: float) -> Sym:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return Sym("0" if s in ("-0", "") else s)


@dataclass
class Pad:
    number: str
    x: float
    y: float
    w: float
    h: float
    shape: str = "roundrect"
    kind: str = "smd"
    drill: float = 0.0
    paste: bool = True


def _font(size=1.0, thick=0.15):
    return [Sym("effects"), [Sym("font"), [Sym("size"), f(size), f(size)], [Sym("thickness"), f(thick)]]]


def _line(x1, y1, x2, y2, layer, width):
    return [Sym("fp_line"), [Sym("start"), f(x1), f(y1)], [Sym("end"), f(x2), f(y2)],
            [Sym("stroke"), [Sym("width"), f(width)], [Sym("type"), Sym("solid")]], [Sym("layer"), layer]]


def _rect(x1, y1, x2, y2, layer, width):
    return [Sym("fp_rect"), [Sym("start"), f(x1), f(y1)], [Sym("end"), f(x2), f(y2)],
            [Sym("stroke"), [Sym("width"), f(width)], [Sym("type"), Sym("solid")]],
            [Sym("fill"), Sym("no")], [Sym("layer"), layer]]


def _pad_node(p: Pad) -> list:
    if p.kind == "thru_hole":
        layers = [Sym("layers"), "*.Cu", "*.Mask"]
    else:
        layers = [Sym("layers"), "F.Cu", "F.Mask"] + (["F.Paste"] if p.paste else [])
    node = [Sym("pad"), p.number, Sym(p.kind), Sym(p.shape), [Sym("at"), f(p.x), f(p.y)],
            [Sym("size"), f(p.w), f(p.h)]]
    if p.kind == "thru_hole":
        node.append([Sym("drill"), f(p.drill)])
    node.append(layers)
    if p.shape == "roundrect":
        node.append([Sym("roundrect_rratio"), Sym("0.25")])
    return node


def _assemble(name: str, pads: list[Pad], body_w: float, body_h: float, *, descr: str, tags: str,
              smd: bool, pin1: tuple[float, float] | None, model: str | None) -> list:
    xs = [p.x - p.w / 2 for p in pads] + [p.x + p.w / 2 for p in pads] + [-body_w / 2, body_w / 2]
    ys = [p.y - p.h / 2 for p in pads] + [p.y + p.h / 2 for p in pads] + [-body_h / 2, body_h / 2]
    cx1, cx2 = min(xs) - COURTYARD, max(xs) + COURTYARD
    cy1, cy2 = min(ys) - COURTYARD, max(ys) + COURTYARD
    # round courtyard outward to 0.01 mm
    cx1, cy1 = (round(v - 0.005, 2) for v in (cx1, cy1))
    cx2, cy2 = (round(v + 0.005, 2) for v in (cx2, cy2))
    bw, bh = body_w / 2, body_h / 2
    node: list = [
        Sym("footprint"), name,
        [Sym("version"), Sym("20241229")],
        [Sym("generator"), "kicad-librarian"],
        [Sym("layer"), "F.Cu"],
        [Sym("descr"), descr],
        [Sym("tags"), tags],
        [Sym("property"), "Reference", "REF**", [Sym("at"), Sym("0"), f(cy1 - 1.0), Sym("0")],
         [Sym("layer"), "F.SilkS"], _font()],
        [Sym("property"), "Value", name, [Sym("at"), Sym("0"), f(cy2 + 1.0), Sym("0")],
         [Sym("layer"), "F.Fab"], _font()],
        [Sym("attr"), Sym("smd" if smd else "through_hole")],
    ]
    # fab outline with chamfered pin-1 corner
    ch = min(1.0, bw / 2, bh / 2)
    if pin1 is not None:
        node += [
            _line(-bw + ch, -bh, bw, -bh, "F.Fab", FAB_W), _line(bw, -bh, bw, bh, "F.Fab", FAB_W),
            _line(bw, bh, -bw, bh, "F.Fab", FAB_W), _line(-bw, bh, -bw, -bh + ch, "F.Fab", FAB_W),
            _line(-bw, -bh + ch, -bw + ch, -bh, "F.Fab", FAB_W),
        ]
    else:
        node.append(_rect(-bw, -bh, bw, bh, "F.Fab", FAB_W))
    node.append([Sym("fp_text"), Sym("user"), "${REFERENCE}", [Sym("at"), Sym("0"), Sym("0"), Sym("0")],
                 [Sym("layer"), "F.Fab"], _font(min(1.0, max(0.4, bh * 0.6)), 0.1)])
    # silkscreen: body edges that don't touch pads, plus a pin-1 mark
    clear = 0.2 + SILK_W / 2
    pad_boxes = [(p.x - p.w / 2 - clear, p.y - p.h / 2 - clear, p.x + p.w / 2 + clear, p.y + p.h / 2 + clear)
                 for p in pads]
    for y in (-bh - SILK_W, bh + SILK_W):
        segs = _clip_h(-bw, bw, y, pad_boxes)
        node += [_line(a, y, b, y, "F.SilkS", SILK_W) for a, b in segs if b - a > 0.2]
    for x in (-bw - SILK_W, bw + SILK_W):
        segs = _clip_v(-bh, bh, x, pad_boxes)
        node += [_line(x, a, x, b, "F.SilkS", SILK_W) for a, b in segs if b - a > 0.2]
    if pin1 is not None:
        px, py = pin1
        node.append([Sym("fp_circle"), [Sym("center"), f(px), f(py)], [Sym("end"), f(px + 0.15), f(py)],
                     [Sym("stroke"), [Sym("width"), f(0.3)], [Sym("type"), Sym("solid")]],
                     [Sym("fill"), Sym("yes")], [Sym("layer"), "F.SilkS"]])
    node.append(_rect(cx1, cy1, cx2, cy2, "F.CrtYd", CRT_W))
    node += [_pad_node(p) for p in pads]
    node.append([Sym("embedded_fonts"), Sym("no")])
    if model:
        node.append([Sym("model"), model,
                     [Sym("offset"), [Sym("xyz"), Sym("0"), Sym("0"), Sym("0")]],
                     [Sym("scale"), [Sym("xyz"), Sym("1"), Sym("1"), Sym("1")]],
                     [Sym("rotate"), [Sym("xyz"), Sym("0"), Sym("0"), Sym("0")]]])
    return node


def _clip_h(x1, x2, y, boxes):
    segs = [(x1, x2)]
    for bx1, by1, bx2, by2 in boxes:
        if by1 <= y <= by2:
            segs = [s for a, b in segs for s in ((a, min(b, bx1)), (max(a, bx2), b)) if s[1] > s[0]]
    return segs


def _clip_v(y1, y2, x, boxes):
    segs = [(y1, y2)]
    for bx1, by1, bx2, by2 in boxes:
        if bx1 <= x <= bx2:
            segs = [s for a, b in segs for s in ((a, min(b, by1)), (max(a, by2), b)) if s[1] > s[0]]
    return segs


def _land(span: float, lead_len: float, lead_w: float, fillets) -> tuple[float, float, float]:
    """IPC land for one lead: returns (pad centre distance from origin, pad length, pad width).

    span = tip-to-tip lead span (E), lead_len = foot length (L), lead_w = b."""
    jt, jh, js = fillets
    z = span + 2 * jt
    g = max(span - 2 * lead_len - 2 * jh, 0.2)
    length = (z - g) / 2
    centre = (z + g) / 4
    return round(centre, 3), round(length, 3), round(lead_w + 2 * js, 3)


# ------------------------------------------------------------------ generators

def gullwing(pins: int, pitch: float, span: float, body_length: float, body_width: float,
             lead_length: float, lead_width: float, name: str | None = None,
             exposed_pad: tuple[float, float] | None = None, model: str | None = None) -> tuple[str, list]:
    if pins % 2:
        raise ValueError("gullwing packages need an even pin count")
    per = pins // 2
    cx, plen, pw = _land(span, lead_length, lead_width, GULLWING)
    pw = min(pw, pitch - 0.2)  # keep >=0.2 mm copper gap between pads
    y0 = -(per - 1) * pitch / 2
    pads = [Pad(str(i + 1), -cx, y0 + i * pitch, plen, pw) for i in range(per)]
    pads += [Pad(str(per + i + 1), cx, -y0 - i * pitch, plen, pw) for i in range(per)]
    if exposed_pad:
        pads.append(Pad(str(pins + 1), 0, 0, exposed_pad[0], exposed_pad[1], shape="rect"))
    name = name or (f"SOP-{pins}{'-1EP' if exposed_pad else ''}_{body_width:g}x{body_length:g}mm_P{pitch:g}mm")
    node = _assemble(name, pads, body_width, body_length, smd=True, model=model,
                     pin1=(-cx - plen / 2 - 0.35, y0),
                     descr=f"{pins}-lead gull-wing package, body {body_width:g}x{body_length:g} mm, "
                           f"pitch {pitch:g} mm, span {span:g} mm (generated, IPC-7351 nominal)",
                     tags=f"SOIC SOP SSOP TSSOP MSOP {pins} P{pitch:g}")
    return name, node


def sot23(pins: int = 3, pitch: float = 0.95, span: float = 2.4, body_length: float = 2.9,
          body_width: float = 1.6, lead_length: float = 0.45, lead_width: float = 0.4,
          name: str | None = None, model: str | None = None) -> tuple[str, list]:
    layouts = {3: ([1, 2], [3]), 5: ([1, 2, 3], [4, None, 5]), 6: ([1, 2, 3], [4, 5, 6])}
    if pins not in layouts:
        raise ValueError("sot23 supports 3, 5 or 6 pins")
    left, right = layouts[pins]
    cx, plen, pw = _land(span, lead_length, lead_width, GULLWING)
    pw = min(pw, pitch - 0.2)
    pads = []
    lys = [-pitch / 2, pitch / 2] if len(left) == 2 else [-pitch, 0, pitch]
    for n, y in zip(left, lys):
        pads.append(Pad(str(n), -cx, y, plen, pw))
    rys = [0] if len(right) == 1 else [pitch, 0, -pitch]
    for n, y in zip(right, rys):
        if n is not None:
            pads.append(Pad(str(n), cx, y, plen, pw))
    name = name or f"SOT-23-{pins}"
    node = _assemble(name, pads, body_width, body_length, smd=True, model=model,
                     pin1=(-cx - plen / 2 - 0.35, lys[0]),
                     descr=f"SOT-23-{pins}, body {body_width:g}x{body_length:g} mm (generated, IPC-7351 nominal)",
                     tags=f"SOT-23 SOT23 {pins}")
    return name, node


def nolead(pins: int, pitch: float, body_length: float, body_width: float, terminal_length: float,
           terminal_width: float, sides: int = 4, exposed_pad: tuple[float, float] | None = None,
           name: str | None = None, model: str | None = None) -> tuple[str, list]:
    """QFN (sides=4) or DFN/SON (sides=2). Pins counted counter-clockwise from top-left."""
    if sides not in (2, 4):
        raise ValueError("sides must be 2 (DFN/SON) or 4 (QFN)")
    if pins % sides:
        raise ValueError(f"{pins} pins don't divide evenly over {sides} sides")
    per = pins // sides
    pads: list[Pad] = []
    num = 1
    # left side, top to bottom
    cx, plen, pw = _land(body_width, terminal_length, terminal_width, NOLEAD)
    pw = min(pw, pitch - 0.2)
    y0 = -(per - 1) * pitch / 2
    for i in range(per):
        pads.append(Pad(str(num), -cx, y0 + i * pitch, plen, pw)); num += 1
    if sides == 4:
        cy, plen_b, _ = _land(body_length, terminal_length, terminal_width, NOLEAD)
        x0 = -(per - 1) * pitch / 2
        for i in range(per):  # bottom, left to right
            pads.append(Pad(str(num), x0 + i * pitch, cy, pw, plen_b)); num += 1
    for i in range(per):  # right, bottom to top
        pads.append(Pad(str(num), cx, -y0 - i * pitch, plen, pw)); num += 1
    if sides == 4:
        for i in range(per):  # top, right to left
            pads.append(Pad(str(num), -x0 - i * pitch, -cy, pw, plen_b)); num += 1
    if exposed_pad:
        pads.append(Pad(str(pins + 1), 0, 0, exposed_pad[0], exposed_pad[1], shape="rect"))
    kind = "QFN" if sides == 4 else "DFN"
    ep = f"_EP{exposed_pad[0]:g}x{exposed_pad[1]:g}mm" if exposed_pad else ""
    name = name or (f"{kind}-{pins}{'-1EP' if exposed_pad else ''}_{body_width:g}x{body_length:g}mm"
                    f"_P{pitch:g}mm{ep}")
    node = _assemble(name, pads, body_width, body_length, smd=True, model=model,
                     pin1=(-cx - plen / 2 - 0.3, y0),
                     descr=f"{kind}-{pins}, body {body_width:g}x{body_length:g} mm, pitch {pitch:g} mm"
                           f"{', exposed pad %gx%g mm' % exposed_pad if exposed_pad else ''} "
                           "(generated, IPC-7351 nominal)",
                     tags=f"{kind} {'QFN' if sides == 4 else 'DFN SON'} {pins} P{pitch:g}")
    return name, node


def chip(size: str | None = None, length: float | None = None, width: float | None = None,
         terminal_length: float | None = None, prefix: str = "C", name: str | None = None,
         model: str | None = None) -> tuple[str, list]:
    if size:
        if size not in CHIP_SIZES:
            raise ValueError(f"unknown chip size {size}; known: {sorted(CHIP_SIZES)}")
        length, width, terminal_length = CHIP_SIZES[size]
    if not (length and width and terminal_length):
        raise ValueError("give size (e.g. '0603') or length, width and terminal_length")
    cx, plen, _ = _land(length, terminal_length, width, CHIP)
    pw = round(width + 0.1, 3)
    pads = [Pad("1", -cx, 0, plen, pw), Pad("2", cx, 0, plen, pw)]
    metric = f"{length * 10:02.0f}{width * 10:02.0f}Metric"
    name = name or f"{prefix}_{size or f'{length:g}x{width:g}mm'}_{metric}"
    node = _assemble(name, pads, length, width, smd=True, model=model, pin1=None,
                     descr=f"Chip {prefix}, {length:g}x{width:g} mm (generated, IPC-7351 nominal)",
                     tags=f"{prefix} chip {size or ''}".strip())
    return name, node


def header(pins: int, rows: int = 1, pitch: float = 2.54, drill: float = 1.0, pad: float = 1.7,
           name: str | None = None, model: str | None = None) -> tuple[str, list]:
    if rows not in (1, 2) or pins % rows:
        raise ValueError("rows must be 1 or 2 and divide the pin count")
    per = pins // rows
    pads = []
    for i in range(per):
        for r in range(rows):
            n = i * rows + r + 1
            pads.append(Pad(str(n), r * pitch, i * pitch, pad, pad, kind="thru_hole",
                            shape="rect" if n == 1 else "circle", drill=drill))
    # centre the body on the pads
    bw, bh = rows * pitch, per * pitch
    ox, oy = (rows - 1) * pitch / 2, (per - 1) * pitch / 2
    for p in pads:
        p.x -= ox
        p.y -= oy
    name = name or f"PinHeader_{rows}x{per:02d}_P{pitch:g}mm_Vertical"
    node = _assemble(name, pads, bw, bh, smd=False, model=model, pin1=(-bw / 2 - 0.5, -oy),
                     descr=f"Through-hole pin header, {rows}x{per}, pitch {pitch:g} mm (generated)",
                     tags=f"pin header THT {rows}x{per} {pitch:g}mm")
    return name, node


GENERATORS = {"gullwing": gullwing, "sot23": sot23, "nolead": nolead, "chip": chip, "header": header}
