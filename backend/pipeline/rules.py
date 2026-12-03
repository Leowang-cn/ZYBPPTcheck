"""Deterministic, independently switchable courseware review rules.

Rules use visible source blocks when available and OCR as a fallback. Every
finding quotes a real block and carries either its pixel box or an explicit
page-level location. Rule confidence is metadata, never a filtering condition.
"""

from __future__ import annotations

import math
import re
import unicodedata
from difflib import SequenceMatcher
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .categories import normalize_category

RULE_NAMES = (
    "page_numbers",
    "numbering",
    "punctuation",
    "options",
    "placeholders",
    "spacing",
)
DEFAULT_RULE_THRESHOLDS: dict[str, float] = {
    "page_number_footer_ratio": 0.8,
    "numbering_min_events": 3,
    "numbering_adjacent_min_events": 2,
    "numbering_cluster_gap_ratio": 0.1,
    "numbering_cluster_x_ratio": 0.25,
    "numbering_adjacent_x_ratio": 0.1,
    "punctuation_mixed_min_each": 1,
    "options_min_labels": 2,
    "placeholder_min_underscores": 4,
    "placeholder_min_question_marks": 3,
    "spacing_min_examples_per_style": 1,
    "recognition_match_ratio": 0.9,
}

_CHINESE = r"\u4e00-\u9fff"
_NUMBER = r"[0-9０-９]+|[一二三四五六七八九十百]+"
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_OPTION = re.compile(r"(?<![A-Za-z0-9])([A-F])[．.、:：)）]")
_UNITS = (
    "毫米|厘米|千米|千克|毫升|分钟|小时|米|克|秒|升|"
    "mm|cm|km|kg|mg|min|mL|ml|Hz|m|g|s|h|L|V|A|W|℃|°C|%"
)
_UNIT_SPACING = re.compile(
    rf"(?<![A-Za-z0-9０-９Ａ-Ｚａ-ｚ])[0-9０-９]+(?:[.．][0-9０-９]+)?"
    rf"([ \t]*)({_UNITS})"
    r"(?![A-Za-z])"
)


@dataclass(frozen=True)
class _Block:
    text: str
    bbox: list[int] | None
    block_id: str | None
    kind: str
    role: str
    source_text: bool


@dataclass(frozen=True)
class _Page:
    index: int
    width: int
    height: int
    blocks: list[_Block]


def _pixel_box(value: Any) -> list[int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if not all(
        isinstance(item, (int, float)) and math.isfinite(item) for item in value
    ):
        return None
    if value[2] <= value[0] or value[3] <= value[1]:
        return None
    return [round(item) for item in value]


def _visible_block(raw: dict[str, Any]) -> bool:
    if not isinstance(raw.get("text"), str):
        return False
    role = str(raw.get("role", "")).lower()
    kind = str(raw.get("type", "")).lower()
    if role in {"note", "decoration", "logo", "brand"}:
        return False
    if kind in {"note", "decoration", "logo"}:
        return False
    text = str(raw.get("text", "")).strip()
    if not text or re.fullmatch(r"[-—─━=\s]+", text):
        return False
    if re.fullmatch(r"(?:100\s*)?作业帮", text):
        return False
    return not bool(
        re.match(r"(?:制作备注|备注)\s*[:：]", text)
        or re.search(r"ppt\s*在此处.*视频", text, re.IGNORECASE)
    )


def _covered_by_source(
    ocr: dict[str, Any],
    source_blocks: list[dict[str, Any]],
) -> bool:
    """Do not recheck an OCR transcription of authoritative source content."""
    ocr_box = _pixel_box(ocr.get("bbox"))
    for source in source_blocks:
        if not isinstance(source.get("text"), str) or not source["text"].strip():
            continue
        source_box = _pixel_box(source.get("bbox"))
        if ocr_box and source_box:
            overlap = max(
                0,
                min(ocr_box[2], source_box[2]) - max(ocr_box[0], source_box[0]),
            ) * max(
                0,
                min(ocr_box[3], source_box[3]) - max(ocr_box[1], source_box[1]),
            )
            ocr_area = (ocr_box[2] - ocr_box[0]) * (ocr_box[3] - ocr_box[1])
            if overlap / ocr_area >= 0.75:
                return True
            # Disjoint boxes can contain repeated visible text. Keep them so
            # a genuine repeated label in an image remains reviewable.
            continue
        original = "".join(
            char
            for char in unicodedata.normalize(
                "NFKC", str(source.get("text", ""))
            ).casefold()
            if char.isalnum()
        )
        recognized = "".join(
            char
            for char in unicodedata.normalize(
                "NFKC", str(ocr.get("text", ""))
            ).casefold()
            if char.isalnum()
        )
        if (
            original
            and recognized
            and (
                original == recognized
                or SequenceMatcher(None, original, recognized).ratio() >= 0.85
            )
        ):
            return True
    return False


def _pages(raw_pages: list[dict[str, Any]]) -> list[_Page]:
    result = []
    for raw_page in raw_pages:
        source = raw_page.get("source_text")
        source_blocks = source.get("blocks", []) if isinstance(source, dict) else []
        ocr = raw_page.get("ocr_result")
        ocr_blocks = ocr.get("blocks", []) if isinstance(ocr, dict) else []
        source_blocks = (
            [block for block in source_blocks if isinstance(block, dict)]
            if isinstance(source_blocks, list)
            else []
        )
        ocr_blocks = (
            [block for block in ocr_blocks if isinstance(block, dict)]
            if isinstance(ocr_blocks, list)
            else []
        )
        # Preserve image-only text that has no source text box. In covered
        # regions the source remains authoritative for punctuation/whitespace.
        # Include hidden-role source boxes in coverage to preserve white lists.
        raw_blocks = [
            *((block, True) for block in source_blocks),
            *(
                (block, False)
                for block in ocr_blocks
                if not _covered_by_source(block, source_blocks)
            ),
        ]
        blocks = [
            _Block(
                text=str(block["text"]),
                bbox=_pixel_box(block.get("bbox")),
                block_id=str(block["id"]) if block.get("id") else None,
                kind=str(block.get("type", "text")),
                role=str(block.get("role", "")),
                source_text=source_text,
            )
            for block, source_text in raw_blocks
            if isinstance(block, dict) and _visible_block(block)
        ]
        result.append(
            _Page(
                index=int(raw_page["index"]),
                width=int(raw_page.get("width", 0)),
                height=int(raw_page.get("height", 0)),
                blocks=blocks,
            )
        )
    return sorted(result, key=lambda page: page.index)


def _issue(
    page: _Page,
    block: _Block,
    rule: str,
    category: str,
    problem: str,
    evidence: str,
    suggestion: str,
    severity: str = "low",
) -> dict[str, Any]:
    return {
        "page_index": page.index,
        "rule": rule,
        "category": normalize_category(category),
        "severity": severity,
        "original_text": block.text,
        "problem": problem,
        "reason": evidence,
        "suggestion": suggestion,
        "bbox": block.bbox,
        "block_ids": [block.block_id] if block.block_id else [],
        "location_note": (
            "" if block.bbox else f"第 {page.index} 页整页：请查找上述原样文字"
        ),
        "source": "rule",
        "sources": ["rule"],
        "confidence": 0.8,
        "evidence": evidence,
    }


def _number(value: str) -> int:
    if value.isdecimal():
        return int(value)
    digits = {char: index for index, char in enumerate("零一二三四五六七八九")}
    if "百" in value:
        left, _, right = value.partition("百")
        return digits.get(left, 1) * 100 + (_number(right) if right else 0)
    if "十" in value:
        left, _, right = value.partition("十")
        return digits.get(left, 1) * 10 + digits.get(right, 0)
    return digits.get(value, 0)


def _page_number(
    block: _Block, page: _Page, footer_ratio: float
) -> tuple[int, int | None] | None:
    text = block.text.strip()
    footer = (
        block.bbox is not None
        and page.height > 0
        and block.bbox[1] >= page.height * footer_ratio
    )
    has_page_role = block.role == "page_number"
    explicit = re.fullmatch(
        r"第?\s*(\d+)\s*页(?:\s*[/／，,]?\s*共?\s*(\d+)\s*页)?",
        text,
    )
    if explicit is None and (footer or has_page_role):
        explicit = re.fullmatch(r"(\d+)\s*[/／]\s*(\d+)", text)
    if explicit:
        groups = explicit.groups()
        return int(groups[0]), int(groups[1]) if groups[1] else None
    if (footer or has_page_role) and re.fullmatch(r"\d+", text):
        return int(text), None
    return None


def _page_numbers(pages: list[_Page], footer_ratio: float) -> list[dict[str, Any]]:
    issues = []
    seen: dict[int, int] = {}
    previous: tuple[int, int] | None = None
    for page in pages:
        for block in page.blocks:
            if not block.source_text:
                continue
            value = _page_number(block, page, footer_ratio)
            if value is None:
                continue
            number, total = value
            reasons = []
            if number in seen:
                reasons.append(f"显示页码 {number} 已在第 {seen[number]} 页出现")
            elif previous and number != previous[1] + page.index - previous[0]:
                reasons.append(
                    f"第 {previous[0]} 页显示 {previous[1]}，"
                    f"第 {page.index} 页显示 {number}，页码不连续"
                )
            if total is not None and total != len(pages):
                reasons.append(f"显示总页数 {total}，实际渲染 {len(pages)} 页")
            if total is not None and number > total:
                reasons.append(f"显示页码 {number} 超过显示总页数 {total}")
            if reasons:
                issues.append(
                    _issue(
                        page,
                        block,
                        "page_numbers",
                        "页码与页数",
                        "显示页码或总页数不一致",
                        "；".join(reasons),
                        "核对显示页码、实际页序和总页数。",
                    )
                )
            seen[number] = page.index
            previous = (page.index, number)
            # A footer may be split into multiple equivalent source boxes.
            break
    return issues


@dataclass(frozen=True)
class _NumberEvent:
    page: _Page
    block: _Block
    label: str
    number: int


_NUMBER_LINE = re.compile(
    rf"^\s*(?:不等式的基本|不等式的|不等式|基本)?"
    rf"(性质|例题|例|练习)\s*({_NUMBER})"
)
_CIRCLED_LINE = re.compile(rf"^\s*([{_CIRCLED}])(?:\s|[、.)．]|$)")


def _number_events(page: _Page) -> list[_NumberEvent]:
    events = []
    for block in page.blocks:
        if not block.source_text or block.kind == "formula":
            continue
        for line in block.text.splitlines():
            match = _NUMBER_LINE.match(line)
            if match:
                label = "例" if match[1] == "例题" else match[1]
                events.append(_NumberEvent(page, block, label, _number(match[2])))
                continue
            if not _OPTION.search(block.text):
                circled = _CIRCLED_LINE.match(line)
                if circled:
                    events.append(
                        _NumberEvent(
                            page,
                            block,
                            "圈号",
                            _CIRCLED.index(circled[1]) + 1,
                        )
                    )
    return events


def _event_position(event: _NumberEvent) -> tuple[float, float, float]:
    box = event.block.bbox
    if box is None:
        return (float("inf"), float("inf"), float("inf"))
    return (
        float(box[1]),
        float(box[0]),
        (box[0] + box[2]) / 2,
    )


def _number_clusters(
    events: list[_NumberEvent],
    gap_ratio: float,
    x_ratio: float,
) -> list[list[_NumberEvent]]:
    clusters: list[list[_NumberEvent]] = []
    last_box: list[int] | None = None
    last_center: float | None = None
    for event in sorted(events, key=_event_position):
        box = event.block.bbox
        if not clusters:
            clusters.append([event])
        else:
            same_block = clusters[-1][-1].block is event.block
            if box is None or last_box is None:
                close = same_block
            else:
                gap = max(0, box[1] - last_box[3])
                center = (box[0] + box[2]) / 2
                close = (
                    gap <= event.page.height * gap_ratio
                    and last_center is not None
                    and abs(center - last_center) <= event.page.width * x_ratio
                )
            if close:
                clusters[-1].append(event)
            else:
                clusters.append([event])
        last_box = box
        last_center = (box[0] + box[2]) / 2 if box is not None else None
    return clusters


def _within_column(left: _NumberEvent, right: _NumberEvent, ratio: float) -> bool:
    left_box, right_box = left.block.bbox, right.block.bbox
    if left_box is None or right_box is None:
        return False
    left_center = (left_box[0] + left_box[2]) / 2
    right_center = (right_box[0] + right_box[2]) / 2
    return abs(left_center - right_center) <= left.page.width * ratio


def _sequence_issues(
    events: list[_NumberEvent], seen: set[tuple[int, str, int, int]]
) -> list[dict[str, Any]]:
    issues = []
    ordered = sorted(
        events,
        key=lambda event: (event.page.index, *_event_position(event)),
    )
    for previous, current in zip(ordered, ordered[1:]):
        if current.number == previous.number + 1:
            continue
        signature = (
            current.page.index,
            current.block.block_id or str(id(current.block)),
            current.number,
            previous.number,
        )
        if signature in seen:
            continue
        seen.add(signature)
        kind = (
            "重复"
            if current.number == previous.number
            else ("顺序颠倒" if current.number < previous.number else "跳号")
        )
        issues.append(
            _issue(
                current.page,
                current.block,
                "numbering",
                "编号",
                f"{current.label}编号{kind}",
                f"前一编号为第 {previous.page.index} 页的 "
                f"{previous.label}{previous.number}，"
                f"当前为 {current.label}{current.number}",
                "核对编号所在列表及前后页的连续性。",
            )
        )
    return issues


def _numbering(
    pages: list[_Page], thresholds: Mapping[str, float]
) -> list[dict[str, Any]]:
    minimum = int(thresholds["numbering_min_events"])
    adjacent_minimum = int(thresholds["numbering_adjacent_min_events"])
    gap_ratio = thresholds["numbering_cluster_gap_ratio"]
    x_ratio = thresholds["numbering_cluster_x_ratio"]
    by_page_and_label: dict[tuple[int, str], list[_NumberEvent]] = {}
    for page in pages:
        for event in _number_events(page):
            by_page_and_label.setdefault((page.index, event.label), []).append(event)

    clusters: dict[tuple[int, str], list[list[_NumberEvent]]] = {
        key: _number_clusters(events, gap_ratio, x_ratio)
        for key, events in by_page_and_label.items()
    }
    issues = []
    seen: set[tuple[int, str, int, int]] = set()
    for (page_index, _label), groups in clusters.items():
        for group in groups:
            if len(group) >= minimum:
                issues.extend(_sequence_issues(group, seen))
    for page_index, label in clusters:
        if label == "圈号":
            continue
        for left in clusters[(page_index, label)]:
            # Another column can occupy the intervening slide; compare the
            # next same-column heading within one slide of that gap.
            for page_gap in (1, 2):
                adjacent = clusters.get((page_index + page_gap, label), [])
                matching = [
                    right
                    for right in adjacent
                    if _event_position(left[-1])[2] != float("inf")
                    and _event_position(right[0])[2] != float("inf")
                    and _within_column(
                        left[-1],
                        right[0],
                        thresholds["numbering_adjacent_x_ratio"],
                    )
                ]
                if not matching:
                    continue
                for right in matching:
                    if (
                        len(left) < minimum
                        and len(right) < minimum
                        and len(left) + len(right) >= adjacent_minimum
                    ):
                        issues.extend(_sequence_issues(left + right, seen))
                break
    return issues


def _punctuation(
    pages: list[_Page], thresholds: Mapping[str, float]
) -> list[dict[str, Any]]:
    issues = []
    pairs = {"“": "”", "「": "」", "（": "）", "【": "】", "(": ")", "[": "]"}
    closes = set(pairs.values())
    adjacent_chinese = rf"[{_CHINESE}][ \t]*{{punct}}|{{punct}}[ \t]*[{_CHINESE}]"
    punctuation_pairs = {
        ",": (r"[,]", "，、"),
        ";": (r"[;]", "；"),
        ":": (r"[:]", "："),
        "!": (r"[!]", "！"),
        "?": (r"[?]", "？"),
        ".": (r"(?<![0-9])[.]", "。．"),
    }
    minimum = int(thresholds["punctuation_mixed_min_each"])
    for page in pages:
        source_blocks = [block for block in page.blocks if block.source_text]
        checked_blocks = source_blocks or page.blocks
        for block in checked_blocks:
            if block.kind == "formula":
                continue
            for paragraph in block.text.splitlines():
                if not paragraph.strip():
                    continue
                # Intervals intentionally pair different bracket styles.
                text = re.sub(
                    r"[\[(（][^\n\u4e00-\u9fff]{1,30},"
                    r"[^\n\u4e00-\u9fff]{1,30}[\])）]",
                    "",
                    paragraph,
                )
                stack: list[str] = []
                unmatched = []
                for char in text:
                    if char in pairs:
                        stack.append(char)
                    elif char in closes:
                        if stack and pairs[stack[-1]] == char:
                            stack.pop()
                        else:
                            unmatched.append(char)
                unmatched.extend(stack)
                if unmatched:
                    issues.append(
                        _issue(
                            page,
                            block,
                            "punctuation",
                            "标点与格式",
                            "引号或括号未正确配对",
                            "同一段落配对检查发现未匹配符号：" + " ".join(unmatched),
                            "对照原课件补全或调整成对标点。",
                        )
                    )

                mixed = []
                for name, (english, chinese) in punctuation_pairs.items():
                    english_count = len(
                        re.findall(adjacent_chinese.format(punct=english), text)
                    )
                    chinese_count = len(
                        re.findall(
                            adjacent_chinese.format(punct=f"[{chinese}]"),
                            text,
                        )
                    )
                    if english_count >= minimum and chinese_count >= minimum:
                        mixed.append(name)
                if mixed:
                    issues.append(
                        _issue(
                            page,
                            block,
                            "punctuation",
                            "标点与格式",
                            "同一段落中同类标点的中英文格式不一致",
                            "同类标点同时出现中英文形式：" + "、".join(mixed),
                            "核对同类标点是否应统一为中文格式。",
                        )
                    )
    return issues


def _options(
    pages: list[_Page], thresholds: Mapping[str, float]
) -> list[dict[str, Any]]:
    issues = []
    for page in pages:
        page_text = "\n".join(block.text for block in page.blocks)
        explicit_count = re.search(r"([二三四五六2-6])\s*个选项", page_text)
        requested = bool(
            re.search(
                r"请选择|請選擇|请选(?:择)?|選出|选出|"
                r"下列.{0,12}(?:正确|错误|符合|不正确)|"
                r"哪一项|哪些项|哪几个选项",
                page_text,
            )
        )
        if not requested:
            continue
        events: list[tuple[str, _Block]] = []
        for block in page.blocks:
            labels = _OPTION.findall(block.text)
            if re.fullmatch(r"\s*[A-F]\s*", block.text):
                labels = [block.text.strip()]
            events.extend((label, block) for label in labels)
        if len(events) < int(thresholds["options_min_labels"]):
            continue
        if not any(label in "ABCD" for label, _ in events):
            continue
        expected_count = (
            _number(explicit_count[1])
            if explicit_count
            else max(ord(label) - ord("A") + 1 for label, _ in events)
        )
        expected = set("ABCDEF"[:expected_count])
        groups: list[list[tuple[str, _Block]]] = [[]]
        for event in events:
            if event[0] == "A" and len(groups[-1]) > 1:
                groups.append([])
            groups[-1].append(event)
        for group in groups:
            labels = [label for label, _ in group]
            missing = sorted(expected.difference(labels))
            repeated = sorted(label for label in set(labels) if labels.count(label) > 1)
            extra = sorted(set(labels).difference(expected))
            if not (missing or repeated or extra):
                continue
            reasons = [f"本题检测到选项 {'/'.join(labels)}，应有 {expected_count} 个"]
            if missing:
                reasons.append("缺少 " + "/".join(missing))
            if repeated:
                reasons.append("重复 " + "/".join(repeated))
            if extra:
                reasons.append("多出 " + "/".join(extra))
            issues.append(
                _issue(
                    page,
                    group[0][1],
                    "options",
                    "选项完整性",
                    "选项数量或标号不完整",
                    "；".join(reasons),
                    "核对题干要求及 A/B/C/D 等选项是否齐全。",
                    severity="medium",
                )
            )
    return issues


def _placeholders(
    pages: list[_Page], thresholds: Mapping[str, float]
) -> list[dict[str, Any]]:
    issues = []
    explicit = re.compile(
        rf"\bTODO\b|[？?]{{{int(thresholds['placeholder_min_question_marks'])},}}",
        re.IGNORECASE,
    )
    underline = re.compile(
        rf"[_＿]{{{int(thresholds['placeholder_min_underscores'])},}}"
    )
    template = re.compile(r"(?:标题|副标题|作者|日期|占位|待填写)\s*[:：]?")
    answer_blank = re.compile(
        r"答案|填空|填入|补全|在横线上|请.{0,8}填写|(?:答|解)\s*[:：]"
    )
    assignment = re.compile(r"填空|填入|补全|在横线上|请.{0,12}填写")
    for page in pages:
        # Instructions and their answer boxes are often separate PPT shapes.
        # Explicit drafting markers still report even on an exercise page.
        exercise_page = any(assignment.search(item.text) for item in page.blocks)
        page_has_answer_blank = any(
            answer_blank.search(item.text) for item in page.blocks
        )
        for block in page.blocks:
            markers = explicit.findall(block.text)
            if (
                underline.search(block.text)
                and not exercise_page
                and (
                    template.search(block.text)
                    or not (
                        page_has_answer_blank
                        and re.fullmatch(r"\s*[_＿]+\s*", block.text)
                    )
                )
                and not answer_blank.search(block.text)
            ):
                markers.append("连续下划线")
            if markers:
                issues.append(
                    _issue(
                        page,
                        block,
                        "placeholders",
                        "页面残留",
                        "可能存在未替换的占位内容",
                        "原文包含：" + "、".join(dict.fromkeys(markers)),
                        "核对占位内容并替换为正式文字。",
                    )
                )
    return issues


def _spacing(
    pages: list[_Page], thresholds: Mapping[str, float]
) -> list[dict[str, Any]]:
    issues = []
    patterns = {
        "中文与数字": re.compile(rf"[{_CHINESE}]([ \t]*)[0-9０-９]"),
        "数字与中文": re.compile(rf"[0-9０-９]([ \t]*)[{_CHINESE}]"),
        "中文与字母": re.compile(rf"[{_CHINESE}]([ \t]*)[A-Za-zＡ-Ｚａ-ｚ]"),
        "字母与中文": re.compile(rf"[A-Za-zＡ-Ｚａ-ｚ]([ \t]*)[{_CHINESE}]"),
        "数字与单位": _UNIT_SPACING,
    }
    minimum = int(thresholds["spacing_min_examples_per_style"])
    for page in pages:
        source_blocks = [block for block in page.blocks if block.source_text]
        checked_blocks = source_blocks or page.blocks
        for name, pattern in patterns.items():
            examples: dict[bool, list[tuple[_Block, str]]] = {}
            for block in checked_blocks:
                if block.kind == "formula":
                    continue
                for match in pattern.finditer(block.text):
                    examples.setdefault(bool(match.group(1)), []).append(
                        (block, match[0])
                    )
            if all(len(examples.get(style, [])) >= minimum for style in (False, True)):
                compact = examples[False][0][1]
                spaced_block, spaced = examples[True][0]
                issues.append(
                    _issue(
                        page,
                        spaced_block,
                        "spacing",
                        "标点与格式",
                        f"同一页{name}之间的空格不一致",
                        f"本页同时出现“{compact}”与“{spaced}”两种格式",
                        "按本页统一的排版规范核对空格。",
                    )
                )
    return issues


def run_rules(
    pages: list[dict[str, Any]],
    enabled: Mapping[str, bool] | None = None,
    thresholds: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Return findings across pages; unspecified switches default to enabled.

    Input OCR boxes must already be in pixel coordinates, as in the worker's
    persisted OCR output. Switch names are enumerated in ``RULE_NAMES``.
    """
    prepared = _pages(pages)
    switches = enabled or {}
    threshold_values = {**DEFAULT_RULE_THRESHOLDS, **(thresholds or {})}
    rules = (
        (
            "page_numbers",
            lambda: _page_numbers(
                prepared, threshold_values["page_number_footer_ratio"]
            ),
        ),
        ("numbering", lambda: _numbering(prepared, threshold_values)),
        ("punctuation", lambda: _punctuation(prepared, threshold_values)),
        ("options", lambda: _options(prepared, threshold_values)),
        ("placeholders", lambda: _placeholders(prepared, threshold_values)),
        ("spacing", lambda: _spacing(prepared, threshold_values)),
    )
    return [
        issue for name, check in rules if switches.get(name, True) for issue in check()
    ]
