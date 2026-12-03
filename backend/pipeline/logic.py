"""Pure helpers for model output normalization, and location."""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from typing import Any

from .categories import normalize_category


def bbox_to_pixels(
    bbox: Any, bbox_format: str, width: int, height: int
) -> list[int] | None:
    if (
        bbox_format == "none"
        or not isinstance(bbox, (list, tuple))
        or len(bbox) != 4
    ):
        return None
    try:
        values = [float(value) for value in bbox]
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(value) for value in values):
        return None
    x0, y0, x1, y1 = values
    if bbox_format == "norm1000":
        if any(value < 0 or value > 1000 for value in values):
            return None
        x0, x1 = x0 * width / 1000, x1 * width / 1000
        y0, y1 = y0 * height / 1000, y1 * height / 1000
    elif bbox_format != "pixel":
        return None
    x0, x1 = max(0, min(x0, width)), max(0, min(x1, width))
    y0, y1 = max(0, min(y0, height)), max(0, min(y1, height))
    if x1 <= x0 or y1 <= y0:
        return None
    return [round(x0), round(y0), round(x1), round(y1)]


def source_blocks_for_model(
    source_text: dict[str, Any] | None,
    width: int,
    height: int,
) -> list[dict[str, Any]]:
    if not isinstance(source_text, dict):
        return []
    blocks = source_text.get("blocks", [])
    if not isinstance(blocks, list):
        return []
    result = []
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(
            block.get("text"), str
        ):
            continue
        bbox = bbox_to_pixels(block.get("bbox"), "pixel", width, height)
        if bbox is None:
            continue
        result.append({**block, "bbox": bbox})
    return result


def normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(
        character for character in normalized if character.isalnum()
    )


def _is_text_match(query: str, candidate: str) -> bool:
    query_norm, candidate_norm = (
        normalize_text(query),
        normalize_text(candidate),
    )
    if not query_norm or not candidate_norm:
        return False
    if query_norm in candidate_norm or candidate_norm in query_norm:
        return True
    return (
        difflib.SequenceMatcher(None, query_norm, candidate_norm).ratio()
        >= 0.8
    )


def locate_issue(
    issue: dict[str, Any],
    ocr_blocks: list[dict[str, Any]],
    source_blocks: list[dict[str, Any]],
) -> tuple[list[list[int]] | None, str]:
    ids = issue.get("block_ids", [])
    id_set = (
        {value for value in ids if isinstance(value, str)}
        if isinstance(ids, list)
        else set()
    )
    id_matches = [
        block
        for block in ocr_blocks
        if block.get("id") in id_set and _valid_box(block.get("bbox"))
    ]
    if id_matches:
        return [block["bbox"] for block in id_matches], "ocr"

    original_text = str(issue.get("original_text", ""))
    for blocks, source in (
        (ocr_blocks, "ocr"),
        (source_blocks, "source_text"),
    ):
        matches = [
            block
            for block in blocks
            if _is_text_match(original_text, str(block.get("text", "")))
            and _valid_box(block.get("bbox"))
        ]
        if matches:
            return [block["bbox"] for block in matches], source
    return None, "none"


def _valid_box(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 4
        and all(
            isinstance(item, (int, float)) and math.isfinite(item)
            for item in value
        )
    )


_OCR_MISTAKE_TERMS = (
    "误识别",
    "识别误差",
    "识别错误",
    "转写错误",
    "ocr误差",
    "ocr错误",
    "ocr转写错误",
)
_DROP_RULES = (
    "production_note",
    "ocr_mistake",
    "teaching_blank",
    "decoration",
    "empty_problem",
    "duplicate",
    "invalid_issue",
)
_SOURCE_TEXT_DROP_RULES = ("recognition_artifact", "text_not_in_source")
_MATHTYPE_SOURCE_GAP_CATEGORIES = {"内容缺失", "图文一致性"}
_ZERO_WIDTH = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"}
_PUNCTUATION_WIDTH = str.maketrans(
    {
        "，": ",",
        "。": ".",
        "．": ".",
        "；": ";",
        "：": ":",
        "！": "!",
        "？": "?",
        "、": ",",
        "（": "(",
        "）": ")",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "“": '"',
        "”": '"',
        "［": "[",
        "］": "]",
        "【": "[",
        "】": "]",
        "｛": "{",
        "｝": "}",
    }
)


def _compact(value: str) -> str:
    return "".join(character for character in value if not character.isspace())


def _source_normalize(value: str) -> str:
    normalized = value.translate(_PUNCTUATION_WIDTH)
    result = []
    for character in normalized:
        if character.isspace() or character in _ZERO_WIDTH:
            continue
        codepoint = ord(character)
        if 0xFF01 <= codepoint <= 0xFF5E:
            character = chr(codepoint - 0xFEE0)
        result.append(character)
    return "".join(result)


def _source_blocks(source_text: dict[str, Any]) -> list[str]:
    blocks = source_text.get("blocks", [])
    if not isinstance(blocks, list):
        return []
    return [
        block["text"]
        for block in blocks
        if isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and block["text"].strip()
    ]


def _has_formula_objects(
    source_text: dict[str, Any] | None,
    warnings: list[str] | None,
) -> bool:
    warning_values = list(warnings or [])
    if isinstance(source_text, dict):
        render_warnings = source_text.get("render_warnings", [])
        if isinstance(render_warnings, list):
            warning_values.extend(render_warnings)
        if source_text.get("has_formula_objects") is True:
            return True
        formula_count = source_text.get("formula_count")
        if (
            isinstance(formula_count, (int, float))
            and not isinstance(formula_count, bool)
            and formula_count > 0
        ):
            return True
        formula_objects = source_text.get("formula_objects")
        if isinstance(formula_objects, (list, tuple)) and formula_objects:
            return True
        blocks = source_text.get("blocks", [])
        if isinstance(blocks, list) and any(
            isinstance(block, dict)
            and (
                str(block.get("type") or "").casefold()
                in {"formula", "equation", "mathtype"}
                or str(block.get("kind") or "").casefold()
                in {"formula", "equation", "mathtype"}
            )
            for block in blocks
        ):
            return True
    return any(
        re.search(r"mathtype|公式对象", str(value), re.IGNORECASE)
        for value in warning_values
    )


def _best_source_similarity(query: str, candidate: str) -> float:
    if not query or not candidate:
        return 0.0
    if query in candidate:
        return 1.0
    delta = max(1, round(len(query) * 0.1))
    shortest = max(1, len(query) - delta)
    longest = min(len(candidate), len(query) + delta)
    best = 0.0
    for width in range(shortest, longest + 1):
        for start in range(max(1, len(candidate) - width + 1)):
            window = candidate[start : start + width]
            ratio = difflib.SequenceMatcher(
                None, query, window, autojunk=False
            ).ratio()
            if ratio > best:
                best = ratio
                if best == 1:
                    return best
    return best


def _source_drop_rule(
    issue: dict[str, Any],
    source_text: dict[str, Any] | None,
    warnings: list[str] | None,
    match_threshold: float,
) -> str | None:
    if issue.get("source") == "rule" or "rule" in (
        issue.get("sources") or []
    ):
        return None
    if not isinstance(source_text, dict):
        return None
    if str(source_text.get("kind", "")).lower() not in {"pptx", "dom"}:
        return None
    blocks = _source_blocks(source_text)
    if not blocks:
        return None
    warning_values = list(warnings or [])
    render_warnings = source_text.get("render_warnings", [])
    if isinstance(render_warnings, list):
        warning_values.extend(render_warnings)
    if any("mathtype" in str(item).casefold() for item in warning_values):
        return None

    original = str(issue.get("original_text") or "")
    normalized = _source_normalize(original)
    if not normalized:
        return "text_not_in_source"
    normalized_blocks = [_source_normalize(block) for block in blocks]
    if any(original in block for block in blocks):
        return None
    if any(normalized in block for block in normalized_blocks):
        return "recognition_artifact"
    if any(
        _best_source_similarity(normalized, block) >= match_threshold
        for block in normalized_blocks
    ):
        return "text_not_in_source"
    return "text_not_in_source"


def _source_texts(source_text: dict[str, Any] | None) -> tuple[str, list[str]]:
    if not isinstance(source_text, dict):
        return "", []
    texts: list[str] = []
    notes: list[str] = []
    blocks = source_text.get("blocks", [])
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if not isinstance(text, str) or not text:
                continue
            texts.append(text)
            role = str(block.get("role", "")).casefold()
            block_type = str(block.get("type", "")).casefold()
            if role == "note" or block_type == "note":
                notes.append(text)
    for key in ("notes", "source_notes"):
        value = source_text.get(key)
        if isinstance(value, str) and value:
            texts.append(value)
            notes.append(value)
    return "\n".join(texts), notes


def _is_production_note(
    issue: dict[str, Any],
    prompt_text: str,
    source_text: dict[str, Any] | None,
) -> bool:
    mentions_notes = any(
        term in prompt_text for term in ("制作备注", "备注残留", "备注")
    )
    excludes_notes = re.search(
        r"(?:制作备注|备注残留|备注).{0,8}(?:不报|不报告|无需|忽略)"
        r"|(?:不报|不报告|不要报告|忽略).{0,8}(?:制作备注|备注残留|备注)",
        prompt_text,
    )
    if mentions_notes and not excludes_notes:
        return False
    original = _compact(str(issue.get("original_text") or ""))
    _, note_texts = _source_texts(source_text)
    if original and any(
        _compact(note)
        and (_compact(note) in original or original in _compact(note))
        for note in note_texts
    ):
        return True
    if re.search(r"ppt在此处.*视频|主讲录制|录制注意过渡", original, re.I):
        return True
    if str(issue.get("category", "")) not in {
        "其他",
        "制作备注残留",
        "页面残留",
    }:
        return False
    evidence = _compact(
        str(issue.get("problem") or "") + str(issue.get("reason") or "")
    )
    return any(term in evidence for term in ("制作人员", "录制"))


def _is_ocr_mistake(issue: dict[str, Any]) -> bool:
    evidence = _compact(
        str(issue.get("problem") or "") + "。" + str(issue.get("reason") or "")
    ).casefold()
    for term in _OCR_MISTAKE_TERMS:
        for match in re.finditer(re.escape(term), evidence):
            prefix = re.split(r"[，。；;]", evidence[: match.start()])[-1]
            if not re.search(
                r"(?:不是|并非|不属于|排除|没有|并无|不存在|非|无)"
                r".{0,12}$",
                prefix,
            ):
                return True
    return False


def filter_and_dedupe_issues(
    issues: list[dict[str, Any]],
    prompt_text: str = "",
    source_text: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    source_match_threshold: float = 0.9,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    kept = []
    seen: set[tuple[str, str]] = set()
    dropped = dict.fromkeys(
        (*_DROP_RULES, *_SOURCE_TEXT_DROP_RULES, "mathtype_source_gap"), 0
    )
    formula_page = _has_formula_objects(source_text, warnings)
    for issue in issues:
        if not isinstance(issue, dict):
            dropped["invalid_issue"] += 1
            continue
        problem = str(issue.get("problem") or "").strip()
        original = str(issue.get("original_text") or "").strip()
        suggestion = str(issue.get("suggestion") or "").strip()
        normalized = {
            **issue,
            "category": normalize_category(issue.get("category")),
            "problem": problem,
            "original_text": original,
            "suggestion": suggestion,
        }
        # A source may mention OCR while an independent source confirms the
        # defect. Keep the combined finding available for human review.
        variants = [normalized, *normalized.get("variants", [])]
        if not problem:
            dropped["empty_problem"] += 1
            continue
        if (
            formula_page
            and normalized["category"] in _MATHTYPE_SOURCE_GAP_CATEGORIES
        ):
            dropped["mathtype_source_gap"] += 1
            continue
        if _is_production_note(normalized, prompt_text, source_text):
            dropped["production_note"] += 1
            continue
        if re.fullmatch(r"[\s_＿—─━（）()\-]+", original):
            dropped["teaching_blank"] += 1
            continue
        if re.fullmatch(r"(?:100\s*)?作业帮", original):
            dropped["decoration"] += 1
            continue
        if all(_is_ocr_mistake(item) for item in variants):
            dropped["ocr_mistake"] += 1
            continue
        source_rule = _source_drop_rule(
            normalized, source_text, warnings, source_match_threshold
        )
        if source_rule:
            dropped[source_rule] += 1
            continue
        key = (original, problem)
        if key in seen:
            dropped["duplicate"] += 1
            continue
        seen.add(key)
        kept.append(normalized)
    return kept, dropped


def ocr_blocks_to_pixels(
    blocks: list[dict[str, Any]], bbox_format: str, width: int, height: int
) -> list[dict[str, Any]]:
    result = []
    for index, raw in enumerate(blocks, 1):
        if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
            continue
        item = {**raw, "id": str(raw.get("id") or f"b{index}")}
        bbox = bbox_to_pixels(raw.get("bbox"), bbox_format, width, height)
        if bbox is None:
            item.pop("bbox", None)
        else:
            item["bbox"] = bbox
        result.append(item)
    return result


def ocr_text_summary(result: dict[str, Any] | None, limit: int = 800) -> str:
    if not isinstance(result, dict):
        return ""
    blocks = result.get("blocks", [])
    if not isinstance(blocks, list):
        return ""
    return "\n".join(
        str(block.get("text", ""))
        for block in blocks
        if isinstance(block, dict)
    )[:limit]


def _outline_lines(
    ocr_result: dict[str, Any] | None,
    source_text: dict[str, Any] | None,
) -> tuple[str, list[str]]:
    source = source_text if isinstance(source_text, dict) else {}
    ocr = ocr_result if isinstance(ocr_result, dict) else {}
    blocks = source.get("blocks") or ocr.get("blocks") or []
    visible = [
        block
        for block in blocks
        if isinstance(block, dict)
        and block.get("role") not in {"note", "decoration", "logo", "brand"}
        and block.get("type") not in {"note", "decoration", "logo"}
        and str(block.get("text") or "").strip()
    ]
    title_blocks = [
        block
        for block in visible
        if block.get("role") == "title" or block.get("type") == "title"
    ]
    title = str((title_blocks or visible or [{}])[0].get("text") or "")
    title = next(
        (line.strip() for line in title.splitlines() if line.strip()), ""
    )
    numbered = []
    for block in visible:
        for line in str(block.get("text") or "").splitlines():
            if re.match(
                r"\s*(?:性质|例题?|练习)\s*[0-9０-９一二三四五六七八九十]"
                r"|\s*[①②③④⑤⑥⑦⑧⑨⑩]"
                r"|\s*[（(]?\d+[）).、]",
                line,
            ):
                numbered.append(line.strip()[:120])
    return title[:120], list(dict.fromkeys(numbered))


def page_title(
    ocr_result: dict[str, Any] | None,
    source_text: dict[str, Any] | None = None,
) -> str:
    return _outline_lines(ocr_result, source_text)[0]


def page_outline(
    ocr_result: dict[str, Any] | None,
    source_text: dict[str, Any] | None = None,
) -> str:
    title, numbered = _outline_lines(ocr_result, source_text)
    return "\n".join(
        dict.fromkeys([f"标题：{title or '（未提取到标题）'}", *numbered])
    )


OCR_PROMPT = (
    "你是一个精确的文字识别引擎。请识别图片中所有可见文字，"
    "包括标题、正文、选项、表格、图中标注和公式。\n"
    "按阅读顺序输出 JSON：\n"
    '{"blocks":[{"text":"...","bbox":[x0,y0,x1,y1],'
    '"type":"text|formula|table|figure_label"}]}\n'
    "要求：\n"
    "1. 逐字照录，不要纠正错别字、标点或公式，原样保留。\n"
    "2. 公式用 LaTeX 表示，放在 text 中，type=formula。\n"
    "3. bbox 为该文字块在图片中的位置，坐标归一化到 0-1000 的整数，"
    "(x0,y0) 为左上角。\n"
    "4. 不要输出任何 JSON 以外的内容。"
)


REVIEW_SYSTEM_PROMPT = "\n".join(
    (
        "你是资深学科教研员，负责审核教学课件。",
        "只报告当前页上的文字；邻页摘要和全课件标题仅用于参照，"
        "不得把邻页的问题写到当前页。",
        "OCR 结果可能有识别误差；“原文”是课件源文件中提取的内容，"
        "比 OCR 更可靠；两者冲突时以原文为准。",
        "不要把疑似 OCR 识别误差报告为课件错误；"
        "如果图片可见，以图片为最终依据。",
        "公式和符号的 OCR 转写不可靠，不得仅凭 OCR 的公式或符号判错。",
        "有图片时，被指错的字词必须在图片里可见；"
        "纯文本审核时，必须引用原文或 OCR 中的具体文字，"
        "不能因未提供图片而省略问题。",
        "有图片时先确认 original_text 原样可见；"
        "若差异只来自 OCR 或源文本抽取，直接忽略。",
        "报告“内容缺失”前必须确认图片对应区域确实没有内容，"
        "不能仅凭 OCR 或 source_text 没提取到文字作判断。",
        "忽略品牌 Logo、模板装饰文字；页码只检查连续性、重号和页数一致性。",
        "忽略面向制作人员的备注或说明，"
        "例如“ppt 在此处分两个视频……”或“备注：……”。",
        "除非审核要求明确要求检查制作备注或备注残留，否则不报告制作备注；"
        "“制作备注默认不报”等否定要求不算要求检查。",
        "若明确要求检查，才可将制作备注残留单独报告为“其他”、severity=low。",
        "题目中用于作答的空白横线、未填写选项和故意留空的答案是正常内容，"
        "不得报告为内容缺失。",
        "竖排文字必须按图片里的实际阅读顺序判断；OCR 或源文本的字符顺序、"
        "换行、断行、空格差异不能单独作为错误。",
        "源文本缺少公式或 MathType 内容时，"
        "若图片中公式可见，不得报告内容缺失。",
        "结合图文上下文判断重合点标注（如 a(b)）的含义，"
        "不得只因这种格式判错。",
        "宁可多报，不能漏报。只要能指出具体的原样文字并说明理由就报告；"
        "不允许因为把握不大而省略，不要通过自检删掉候选问题。",
        "全面覆盖：错别字、标点与全半角、语病、知识性错误、公式与符号、"
        "数字与单位、图文一致性、题干/选项/答案/解析一致性、编号连续性、"
        "页面残留（占位符，以及审核要求明确指定时的制作备注）。",
        "每条必须给出课件中的原样 original_text，并用 block_ids 定位；"
        "涉及整页关系时给出具体文字并在 reason 中明确说明涉及整页。",
        "confidence 为 0–1 的自评值，仅用于排序，不影响是否报告；"
        "不确定数值时可省略（默认 0.5）。evidence 为简短依据，可空。",
        "problem、reason、suggestion 各用简短结论，不超过 120 个汉字；"
        "避免思考过程、自我对话或冗长备选分析；有疑点时简述理由供人工复查。",
        '只输出严格 JSON，结构为 {"issues":[{"category":"错别字",'
        '"severity":"high|medium|low","original_text":"原样文字",'
        '"problem":"问题说明","reason":"原因","suggestion":"建议修改",'
        '"block_ids":["b1"],"confidence":0.5,"evidence":"简短依据"}]}。'
        '没有问题时输出 {"issues":[]}。',
    )
)


def review_user_prompt(
    courseware_name: str,
    page_index: int,
    page_count: int,
    ocr_result: dict[str, Any],
    source_blocks: list[dict[str, Any]],
    previous_summary: str,
    next_summary: str,
    prompt_text: str,
    source_notes: str = "",
    page_titles: str = "",
) -> str:
    numbered = "\n".join(
        f"[{block.get('id', '')}] {block.get('text', '')}"
        for block in ocr_result.get("blocks", [])
        if isinstance(block, dict)
    )
    source_lines = (
        "\n".join(str(block.get("text", "")) for block in source_blocks)
        or "（无可用原文）"
    )
    notes = f"\n源文件备注：\n{source_notes}" if source_notes else ""
    return (
        f"课件：{courseware_name}\n页码：{page_index}/{page_count}\n"
        f"全课件页标题清单：\n{page_titles or '（无）'}\n\n"
        f"前 2 页标题与编号摘要：\n{previous_summary or '（无）'}\n"
        f"后 2 页标题与编号摘要：\n{next_summary or '（无）'}\n\n"
        f"OCR 结果：\n{numbered or '（无）'}\n\n"
        "原文（课件源文件提取，比 OCR 更可靠；公式以 LaTeX 给出）：\n"
        f"{source_lines}{notes}\n\n审核要求：\n{prompt_text.strip()}"
    )
