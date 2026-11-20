"""Keyword search over symbols and footprints."""

from __future__ import annotations

import re

from .library import Librarian

_SPLIT = re.compile(r"[\s,;]+")


def _score(query_terms: list[str], fields: list[tuple[str, float]]) -> float:
    total = 0.0
    for term in query_terms:
        best = 0.0
        for text, weight in fields:
            t = text.lower()
            if not t:
                continue
            if t == term:
                best = max(best, 3 * weight)
            elif term in t:
                best = max(best, weight * (1.5 if t.startswith(term) else 1.0))
        if best == 0:
            return 0.0  # every term must match somewhere
        total += best
    return total


def search_symbols(lib: Librarian, query: str, scope: str = "user", limit: int = 25) -> list[dict]:
    terms = [t.lower() for t in _SPLIT.split(query) if t]
    if not terms:
        return []
    cfg = lib.cfg
    hits = []
    for s in lib.iter_symbols(scope):
        fields = [
            (s.name, 3.0),
            (s.get_field("mpn", cfg), 3.0),
            (s.get_field("lcsc", cfg), 3.0),
            (s.get_field("mouser", cfg), 3.0),
            (s.get_field("digikey", cfg), 3.0),
            (s.properties.get("Value", ""), 2.0),
            (s.get_field("manufacturer", cfg), 1.5),
            (s.keywords, 1.5),
            (s.description, 1.0),
            (s.properties.get("Footprint", ""), 1.0),
            (s.library, 0.5),
        ]
        sc = _score(terms, fields)
        if sc:
            d = s.as_dict(cfg)
            d["score"] = round(sc, 2)
            hits.append(d)
    hits.sort(key=lambda d: -d["score"])
    return hits[:limit]


def search_footprints(lib: Librarian, query: str, scope: str = "user", limit: int = 25) -> list[dict]:
    terms = [t.lower() for t in _SPLIT.split(query) if t]
    if not terms:
        return []
    hits = []
    for f in lib.iter_footprints(scope):
        sc = _score(terms, [(f.name, 3.0), (f.tags, 1.5), (f.description, 1.0), (f.library, 0.5)])
        if sc:
            d = f.as_dict()
            d["score"] = round(sc, 2)
            hits.append(d)
    hits.sort(key=lambda d: -d["score"])
    return hits[:limit]
