"""Pick a category library for a part.

Scores each category in ``config.categories`` against what we know about the
part: description, keywords, value, reference prefix and distributor category.
Keywords of the form ``ref:R`` match the symbol's reference designator prefix.
"""

from __future__ import annotations

import re


def classify(cfg_categories: dict[str, list[str]], *, description: str = "",
             keywords: str = "", value: str = "", reference: str = "",
             distributor_category: str = "", name: str = "",
             existing_libraries: list[str] | None = None) -> list[dict]:
    text = " ".join([description, keywords, value, distributor_category, name]).lower()
    text = " " + re.sub(r"[^a-z0-9+\-./ ]", " ", text) + " "
    ref_prefix = re.match(r"[A-Za-z]+", reference or "")
    ref_prefix = ref_prefix.group(0).upper() if ref_prefix else ""

    results = []
    for cat, words in cfg_categories.items():
        score = 0.0
        matched = []
        for w in words:
            if w.startswith("ref:"):
                if ref_prefix and ref_prefix == w[4:].upper():
                    score += 2.0
                    matched.append(w)
                continue
            wl = w.lower()
            if re.search(r"(?<![a-z0-9])" + re.escape(wl.strip()) + r"(?![a-z0-9])", text):
                # distributor category is the strongest signal
                weight = 3.0 if wl.strip() in distributor_category.lower() else 1.0
                score += weight
                matched.append(w)
        if score:
            results.append({"category": cat, "score": score, "matched": matched,
                            "library_exists": bool(existing_libraries and cat in existing_libraries)})
    results.sort(key=lambda r: (-r["score"], not r["library_exists"]))
    return results


def confident(results: list[dict]) -> bool:
    """True when the top pick is clearly ahead of the runner-up."""
    if not results:
        return False
    if len(results) == 1:
        return results[0]["score"] >= 2
    return results[0]["score"] >= 2 and results[0]["score"] >= 1.5 * results[1]["score"]
