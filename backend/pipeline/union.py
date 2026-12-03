"""Recall-preserving union and ordering of independent review results."""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from typing import Any


def confidence_value(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, number)) if math.isfinite(number) else 0.5


def edit_similarity(left: str, right: str) -> float:
    """Normalized Levenshtein similarity, using only the standard library."""
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    previous = list(range(len(right) + 1))
    for i, character in enumerate(left, 1):
        current = [i]
        for j, other in enumerate(right, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[j] + 1,
                    previous[j - 1] + (character != other),
                )
            )
        previous = current
    return 1.0 - previous[-1] / max(len(left), len(right))


def issue_sort_key(issue: dict[str, Any]) -> tuple[int, int, float]:
    models = set(issue.get("sources") or []) - {"rule", "manual", "model"}
    return (
        -int(len(models) >= 2),
        -{"high": 3, "medium": 2, "low": 1}.get(issue.get("severity"), 1),
        -confidence_value(issue.get("confidence")),
    )


def _same_issue(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left.get("page_index") != right.get("page_index"):
        return False
    original = _normalize(str(left.get("original_text") or ""))
    other = _normalize(str(right.get("original_text") or ""))
    if not original or not other or edit_similarity(original, other) < 0.85:
        return False
    operators = r"[+−\-*/=<>≤≥≠±×÷∈∉]"
    if re.findall(operators, original) != re.findall(operators, other):
        return False
    problem = _normalize(str(left.get("problem") or ""))
    other_problem = _normalize(str(right.get("problem") or ""))
    return bool(problem and other_problem) and (
        difflib.SequenceMatcher(None, problem, other_problem).ratio() >= 0.8
    )


def _normalize(text: str) -> str:
    """Preserve punctuation, operators, and anchors made only of symbols."""
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def merge_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge shared anchors with similar descriptions; keep all variants."""
    merged: list[dict[str, Any]] = []
    for raw in issues:
        if not isinstance(raw, dict):
            continue
        item = {
            **raw,
            "sources": list(dict.fromkeys(raw.get("sources") or [])),
            "confidence": confidence_value(raw.get("confidence")),
        }
        target = next(
            (
                candidate
                for candidate in merged
                if _same_issue(candidate, item)
            ),
            None,
        )
        if target is None:
            merged.append(item)
            continue
        if "variants" not in target:
            target["variants"] = [dict(target)]
        target["variants"].append(dict(item))
        target["sources"] = list(
            dict.fromkeys(target["sources"] + item["sources"])
        )
        target["block_ids"] = list(
            dict.fromkeys(
                (target.get("block_ids") or []) + (item.get("block_ids") or [])
            )
        )
        target["confidence"] = max(target["confidence"], item["confidence"])
        if issue_sort_key({**item, "sources": []}) < issue_sort_key(
            {**target, "sources": []}
        ):
            target["severity"] = item.get("severity", "low")
        for field in ("reason", "evidence", "suggestion"):
            existing, added = target.get(field), item.get(field)
            if added and added != existing:
                target[field] = "；".join(
                    str(text) for text in (existing, added) if text
                )
    return sorted(merged, key=issue_sort_key)
