"""Pure pagination decisions, independent of Chromium."""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class PageState:
    counter: tuple[int, int] | None
    page_key: str
    title: str
    phash: int
    title_hash: int
    changed_fraction: float = 0.0
    control_kind: str = "unknown"


def parse_counter(text: str) -> tuple[int, int] | None:
    match = re.search(r"(?<![\d.])(\d{1,4})\s*/\s*(\d{1,4})(?![\d.])", text)
    if not match:
        return None
    current, total = map(int, match.groups())
    return (current, total) if 0 <= current <= total and total > 0 else None


def is_new_page(
    previous: PageState,
    current: PageState,
    hash_threshold: int = 12,
    local_change_threshold: float = 0.35,
) -> bool:
    # Replacement of an iframe/slide is stronger evidence than visual similarity.
    if previous.page_key != current.page_key:
        return True
    if previous.title != current.title:
        return True
    if current.control_kind == "page":
        return current.counter != previous.counter or current.phash != previous.phash
    same_sequence = (
        previous.counter is not None
        and current.counter is not None
        and previous.counter[1] == current.counter[1]
        and current.counter[0] >= previous.counter[0]
    )
    if same_sequence:
        title_fixed = (previous.title_hash ^ current.title_hash).bit_count() <= 3
        close = (previous.phash ^ current.phash).bit_count() <= hash_threshold
        if current.control_kind == "step" or (
            title_fixed and (close or current.changed_fraction < local_change_threshold)
        ):
            return False
    return (previous.phash ^ current.phash).bit_count() > hash_threshold
