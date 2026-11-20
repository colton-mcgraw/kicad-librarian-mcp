"""Minimal, lossless-enough S-expression reader/writer for KiCad files.

KiCad files (.kicad_sym, .kicad_mod, sym-lib-table, fp-lib-table) are
S-expressions. We parse them into plain Python lists so we can edit them
without depending on a schema that changes between KiCad versions: any token
we don't understand is carried through untouched.

Representation:
  * a list node      -> ``list`` whose first item is usually a ``Sym`` head
  * a bare token     -> ``Sym`` (str subclass), e.g. ``symbol``, ``1.27``, ``yes``
  * a quoted string  -> plain ``str``
"""

from __future__ import annotations

from typing import Iterator, Union

__all__ = [
    "Sym",
    "Node",
    "parse",
    "dumps",
    "head",
    "find",
    "find_all",
    "value",
    "SExprError",
]


class Sym(str):
    """An unquoted atom (keyword or number) - written back without quotes."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Sym({str.__repr__(self)})"


Atom = Union[Sym, str]
Node = Union[Atom, list]


class SExprError(ValueError):
    pass


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}


def _tokenize(text: str) -> Iterator[tuple[str, str]]:
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "(":
            yield "(", "("
            i += 1
        elif c == ")":
            yield ")", ")"
            i += 1
        elif c == '"':
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise SExprError("unterminated string")
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append(_ESCAPES.get(nxt, "\\" + nxt))
                    i += 2
                elif c == '"':
                    i += 1
                    break
                else:
                    buf.append(c)
                    i += 1
            yield "str", "".join(buf)
        else:
            j = i
            while j < n and text[j] not in ' \t\r\n()"':
                j += 1
            yield "sym", text[i:j]
            i = j


def parse(text: str) -> list:
    """Parse one top-level S-expression."""
    stack: list[list] = []
    root: list | None = None
    for kind, tok in _tokenize(text):
        if kind == "(":
            node: list = []
            if stack:
                stack[-1].append(node)
            stack.append(node)
        elif kind == ")":
            if not stack:
                raise SExprError("unbalanced ')'")
            done = stack.pop()
            if not stack:
                if root is not None:
                    raise SExprError("more than one top-level expression")
                root = done
        else:
            if not stack:
                raise SExprError(f"atom outside list: {tok!r}")
            stack[-1].append(Sym(tok) if kind == "sym" else tok)
    if stack:
        raise SExprError("unbalanced '(' at end of input")
    if root is None:
        raise SExprError("empty input")
    return root


def _quote(s: str) -> str:
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{s}"'


def _atom(a: Atom) -> str:
    if isinstance(a, Sym):
        return str(a)
    if isinstance(a, bool):  # guard against accidental bools
        return "yes" if a else "no"
    if isinstance(a, (int, float)):
        return repr(a)
    return _quote(a)


def _is_flat(node: list) -> bool:
    return not any(isinstance(x, list) for x in node)


def dumps(node: Node, indent: int = 0) -> str:
    """Serialise in KiCad's (8+) tab-indented style.

    Lists with no child lists go on one line; otherwise every child list goes
    on its own line. KiCad accepts any whitespace, and re-formats on save.
    """
    if not isinstance(node, list):
        return _atom(node)
    pad = "\t" * indent
    if _is_flat(node):
        return pad + "(" + " ".join(_atom(x) for x in node) + ")"
    first = True
    line_atoms: list[str] = []
    out_lines: list[str] = []
    for x in node:
        if isinstance(x, list):
            if first:
                out_lines.append(pad + "(" + " ".join(line_atoms))
                first = False
            elif line_atoms:
                out_lines.append(pad + "\t" + " ".join(line_atoms))
            line_atoms = []
            out_lines.append(dumps(x, indent + 1))
        else:
            line_atoms.append(_atom(x))
    if line_atoms:
        out_lines.append(pad + "\t" + " ".join(line_atoms))
    out_lines.append(pad + ")")
    return "\n".join(out_lines)


def head(node: Node) -> str | None:
    if isinstance(node, list) and node and isinstance(node[0], str):
        return str(node[0])
    return None


def find_all(node: list, name: str) -> list[list]:
    return [x for x in node if isinstance(x, list) and head(x) == name]


def find(node: list, name: str) -> list | None:
    for x in node:
        if isinstance(x, list) and head(x) == name:
            return x
    return None


def value(node: list, name: str, default: str | None = None) -> str | None:
    """Value of ``(name value ...)`` child, e.g. ``value(lib, "uri")``."""
    child = find(node, name)
    if child is None or len(child) < 2 or isinstance(child[1], list):
        return default
    return str(child[1])


def walk(node: Node) -> Iterator[list]:
    """Yield every list node, depth first."""
    if isinstance(node, list):
        yield node
        for x in node:
            yield from walk(x)
