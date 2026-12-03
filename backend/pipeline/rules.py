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

RULE_NAMES = (
    "page_numbers",
    "numbering",
    "punctuation",
    "options",
    "placeholders",
    "spacing",
)

_CHINESE = r"\u4e00-\u9fff"
_NUMBER = r"[0-9０-９]+|[一二三四五六七八九十百]+"
_LABEL = re.compile(
    rf"(?:^|\n)\s*(?:不等式的基本|不等式的|不等式|基本)?"
    rf"(性质|例题|例|练习)\s*({_NUMBER})"
)
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_OPTION = re.compile(r"(?<![A-Za-z0-9])([A-F])[．.、:：)）]")
_UNITS = (
    "毫米|厘米|千米|千克|毫升|分钟|小时|米|克|秒|升|"
    "mm|cm|km|kg|mg|min|mL|ml|Hz|m|g|s|h|L|V|A|W|℃|°C|%"
)
_UNIT_SPACING = re.compile(
    rf"(?<![A-Za-z0-9])\d+(?:\.\d+)?([ \t]*)({_UNITS})"
    r"(?![A-Za-z])"
)


@dataclass(frozen=True)
class _Block:
    text: str
    bbox: list[int] | None
    block_id: str | None
    kind: str
    role: str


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
        isinstance(item, (int, float)) and math.isfinite(item)
        for item in value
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
    if not text or re.fullmatch(r"[-—─━_=\s]+", text):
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
        if (
            not isinstance(source.get("text"), str)
            or not source["text"].strip()
        ):
            continue
        source_box = _pixel_box(source.get("bbox"))
        if ocr_box and source_box:
            overlap = max(
                0,
                min(ocr_box[2], source_box[2])
                - max(ocr_box[0], source_box[0]),
            ) * max(
                0,
                min(ocr_box[3], source_box[3])
                - max(ocr_box[1], source_box[1]),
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
        source_blocks = (
            source.get("blocks", []) if isinstance(source, dict) else []
        )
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
        raw_blocks = source_blocks + [
            block
            for block in ocr_blocks
            if not _covered_by_source(block, source_blocks)
        ]
        blocks = [
            _Block(
                text=str(block["text"]),
                bbox=_pixel_box(block.get("bbox")),
                block_id=str(block["id"]) if block.get("id") else None,
                kind=str(block.get("type", "text")),
                role=str(block.get("role", "")),
            )
            for block in raw_blocks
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
        "category": category,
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


def _page_number(block: _Block, page: _Page) -> tuple[int, int | None] | None:
    text = block.text.strip()
    footer = (
        block.bbox is not None
        and page.height > 0
        and block.bbox[1] >= page.height * 0.8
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


def _page_numbers(pages: list[_Page]) -> list[dict[str, Any]]:
    issues = []
    seen: dict[int, int] = {}
    previous: tuple[int, int] | None = None
    for page in pages:
        for block in page.blocks:
            value = _page_number(block, page)
            if value is None:
                continue
            number, total = value
            reasons = []
            if number in seen:
                reasons.append(
                    f"显示页码 {number} 已在第 {seen[number]} 页出现"
                )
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


def _numbering(pages: list[_Page]) -> list[dict[str, Any]]:
    issues = []
    labels: dict[str, tuple[int, int]] = {}
    for page in pages:
        circled: int | None = None
        for block in page.blocks:
            if block.kind == "formula":
                continue
            events: list[tuple[str, int]] = [
                ("例" if label == "例题" else label, _number(number))
                for label, number in _LABEL.findall(block.text)
            ]
            # Circled numbers inside answer combinations are references, e.g.
            # A.①② B.①③, rather than a list whose order should be checked.
            if not _OPTION.search(block.text):
                events.extend(
                    ("圈号", _CIRCLED.index(char) + 1)
                    for char in block.text
                    if char in _CIRCLED
                )
            for label, number in events:
                previous = (
                    (page.index, circled)
                    if label == "圈号"
                    else labels.get(label)
                )
                if previous and previous[1] is not None:
                    old = previous[1]
                    if number != old + 1:
                        kind = (
                            "重复"
                            if number == old
                            else ("顺序颠倒" if number < old else "跳号")
                        )
                        issues.append(
                            _issue(
                                page,
                                block,
                                "numbering",
                                "编号连续性",
                                f"{label}编号{kind}",
                                f"前一编号为第 {previous[0]} 页的 "
                                f"{label}{old}，"
                                f"当前为 {label}{number}",
                                "核对是否为延续讲解，并检查编号顺序。",
                            )
                        )
                if label == "圈号":
                    circled = number
                else:
                    labels[label] = (page.index, number)
    return issues


def _punctuation(pages: list[_Page]) -> list[dict[str, Any]]:
    issues = []
    pairs = {"“": "”", "「": "」", "（": "）", "【": "】", "(": ")", "[": "]"}
    closes = set(pairs.values())
    mixed = re.compile(rf"[{_CHINESE}][ \t]*[,;:!?]|[,;:!?][ \t]*[{_CHINESE}]")
    for page in pages:
        stack: list[tuple[str, _Block]] = []
        unmatched: dict[int, tuple[_Block, list[str]]] = {}
        for block in page.blocks:
            if block.kind == "formula":
                continue
            # Intervals intentionally pair different bracket styles.
            text = re.sub(
                r"[\[(（][^\n\u4e00-\u9fff]{1,30},"
                r"[^\n\u4e00-\u9fff]{1,30}[\])）]",
                "",
                block.text,
            )
            for char in text:
                if char in pairs:
                    stack.append((char, block))
                elif char in closes:
                    if stack and pairs[stack[-1][0]] == char:
                        stack.pop()
                    else:
                        unmatched.setdefault(id(block), (block, []))[1].append(
                            char
                        )
            matches = mixed.findall(text)
            if matches:
                issues.append(
                    _issue(
                        page,
                        block,
                        "punctuation",
                        "标点与全半角",
                        "中文句子中混用英文标点",
                        "原文包含：" + "、".join(dict.fromkeys(matches)),
                        "核对英文标点是否应改为对应中文全角标点。",
                    )
                )
        for char, block in stack:
            unmatched.setdefault(id(block), (block, []))[1].append(char)
        for block, chars in unmatched.values():
            issues.append(
                _issue(
                    page,
                    block,
                    "punctuation",
                    "标点配对",
                    "引号或括号未正确配对",
                    "整页配对检查发现未匹配符号：" + " ".join(chars),
                    "对照原课件补全或调整成对标点。",
                )
            )
    return issues


def _options(pages: list[_Page]) -> list[dict[str, Any]]:
    issues = []
    for page in pages:
        page_text = "\n".join(block.text for block in page.blocks)
        explicit_count = re.search(r"([二三四五六2-6])\s*个选项", page_text)
        expected_count = _number(explicit_count[1]) if explicit_count else 4
        expected = set("ABCDEF"[:expected_count])
        events: list[tuple[str, _Block]] = []
        for block in page.blocks:
            labels = _OPTION.findall(block.text)
            if re.fullmatch(r"\s*[A-F]\s*", block.text):
                labels = [block.text.strip()]
            events.extend((label, block) for label in labels)
        if not events:
            continue
        question = bool(
            re.search(
                r"选择|选项|下列|有几[个种项]|哪一|正确的|错误的", page_text
            )
        )
        if len(events) < 2 and not (question or explicit_count):
            continue
        groups: list[list[tuple[str, _Block]]] = [[]]
        for event in events:
            if event[0] == "A" and len(groups[-1]) > 1:
                groups.append([])
            groups[-1].append(event)
        for group in groups:
            labels = [label for label, _ in group]
            missing = sorted(expected.difference(labels))
            repeated = sorted(
                label for label in set(labels) if labels.count(label) > 1
            )
            extra = sorted(set(labels).difference(expected))
            if not (missing or repeated or extra):
                continue
            reasons = [
                f"本题检测到选项 {'/'.join(labels)}，应有 {expected_count} 个"
            ]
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


def _placeholders(pages: list[_Page]) -> list[dict[str, Any]]:
    issues = []
    explicit = re.compile(
        r"\bTODO\b|[？?]{3,}|单击此处添加|在此处输入|"
        r"(?:待补充|待替换|待完善|占位符|请输入标题)",
        re.IGNORECASE,
    )
    template = re.compile(
        r"(?:标题|副标题|作者|日期|占位|待填写)\s*[:：]?\s*[_＿—-]{3,}"
    )
    answer_blank = re.compile(
        r"答案|填空|填入|补全|在横线上|请.{0,8}填写|(?:答|解)\s*[:：]"
    )
    assignment = re.compile(r"填空|填入|补全|在横线上|请.{0,12}填写")
    for page in pages:
        # Instructions and their answer boxes are often separate PPT shapes.
        # Explicit drafting markers still report even on an exercise page.
        exercise_page = any(
            assignment.search(item.text) for item in page.blocks
        )
        for block in page.blocks:
            markers = explicit.findall(block.text)
            if (
                not markers
                and template.search(block.text)
                and not answer_blank.search(block.text)
                and not exercise_page
            ):
                markers = ["模板字段后的连续空白横线"]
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


def _spacing(pages: list[_Page]) -> list[dict[str, Any]]:
    issues = []
    patterns = {
        "中文与数字": re.compile(rf"[{_CHINESE}]([ \t]*)\d"),
        "数字与中文": re.compile(rf"\d([ \t]*)[{_CHINESE}]"),
        "中文与字母": re.compile(
            rf"[{_CHINESE}]([ \t]*)[A-Za-z]|[A-Za-z]([ \t]*)[{_CHINESE}]"
        ),
        "数字与单位": _UNIT_SPACING,
    }
    for page in pages:
        for name, pattern in patterns.items():
            examples: dict[bool, tuple[_Block, str]] = {}
            for block in page.blocks:
                if block.kind == "formula":
                    continue
                for match in pattern.finditer(block.text):
                    # The letter/Chinese pattern has two alternatives.
                    whitespace = match.group(1)
                    if whitespace is None:
                        whitespace = match.group(2)
                    examples.setdefault(bool(whitespace), (block, match[0]))
            if len(examples) == 2:
                compact = examples[False][1]
                spaced_block, spaced = examples[True]
                issues.append(
                    _issue(
                        page,
                        spaced_block,
                        "spacing",
                        "全半角与空格",
                        f"同一页{name}之间的空格不一致",
                        f"本页同时出现“{compact}”与“{spaced}”两种格式",
                        "按本页统一的排版规范核对空格。",
                    )
                )
    return issues


def run_rules(
    pages: list[dict[str, Any]],
    enabled: Mapping[str, bool] | None = None,
) -> list[dict[str, Any]]:
    """Return findings across pages; unspecified switches default to enabled.

    Input OCR boxes must already be in pixel coordinates, as in the worker's
    persisted OCR output. Switch names are enumerated in ``RULE_NAMES``.
    """
    prepared = _pages(pages)
    switches = enabled or {}
    rules = (
        ("page_numbers", _page_numbers),
        ("numbering", _numbering),
        ("punctuation", _punctuation),
        ("options", _options),
        ("placeholders", _placeholders),
        ("spacing", _spacing),
    )
    return [
        issue
        for name, check in rules
        if switches.get(name, True)
        for issue in check(prepared)
    ]
