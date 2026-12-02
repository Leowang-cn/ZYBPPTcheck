"""Pure helpers for model output normalization, location, and image masking."""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from io import BytesIO
from typing import Any

from PIL import Image, ImageDraw


def bbox_to_pixels(
    bbox: Any, bbox_format: str, width: int, height: int
) -> list[int] | None:
    if bbox_format == "none" or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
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


def mask_image_bytes(
    image_bytes: bytes,
    model_config: dict[str, Any],
    regions: tuple[tuple[float, float, float, float], ...],
) -> bytes:
    if model_config.get("region", "domestic") != "overseas" or not regions:
        return image_bytes
    with Image.open(BytesIO(image_bytes)) as opened:
        image = opened.convert("RGB")
    draw = ImageDraw.Draw(image)
    width, height = image.size
    for x0, y0, x1, y1 in regions:
        draw.rectangle(
            (
                round(x0 * width),
                round(y0 * height),
                min(width - 1, round(x1 * width)),
                min(height - 1, round(y1 * height)),
            ),
            fill=(0, 0, 0),
        )
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def source_blocks_for_model(
    source_text: dict[str, Any] | None,
    regions: tuple[tuple[float, float, float, float], ...],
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
        if not isinstance(block, dict) or not isinstance(block.get("text"), str):
            continue
        bbox = bbox_to_pixels(block.get("bbox"), "pixel", width, height)
        if bbox is None or any(
            _overlap_ratio(bbox, region, width, height) > 0 for region in regions
        ):
            continue
        result.append({**block, "bbox": bbox})
    return result


def _overlap_ratio(
    bbox: list[int], region: tuple[float, float, float, float], width: int, height: int
) -> float:
    x0, y0, x1, y1 = bbox
    rx0, ry0, rx1, ry1 = (
        round(region[0] * width),
        round(region[1] * height),
        round(region[2] * width),
        round(region[3] * height),
    )
    intersection = max(0, min(x1, rx1) - max(x0, rx0)) * max(
        0, min(y1, ry1) - max(y0, ry0)
    )
    area = max(1, (x1 - x0) * (y1 - y0))
    return intersection / area


def normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(character for character in normalized if character.isalnum())


def _is_text_match(query: str, candidate: str) -> bool:
    query_norm, candidate_norm = normalize_text(query), normalize_text(candidate)
    if not query_norm or not candidate_norm:
        return False
    if query_norm in candidate_norm or candidate_norm in query_norm:
        return True
    return difflib.SequenceMatcher(None, query_norm, candidate_norm).ratio() >= 0.8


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
    for blocks, source in ((ocr_blocks, "ocr"), (source_blocks, "source_text")):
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
            isinstance(item, (int, float)) and math.isfinite(item) for item in value
        )
    )


_LATEX_COMMAND = re.compile(r"\\[A-Za-z]+")
_SELF_CORRECTION = re.compile(
    r"将\s*[“‘\"「『](.*?)[”’\"」』]\s*误写为\s*"
    r"[“‘\"「『](.*?)[”’\"」』]",
    re.DOTALL,
)
_OCR_MISTAKE_TERMS = (
    "误识别",
    "识别误差",
    "识别错误",
    "转写错误",
    "ocr识别",
    "ocr误差",
    "ocr错误",
    "ocr转写",
)
_DROP_RULES = (
    "production_note",
    "ocr_mistake",
    "no_op",
    "mathtype_missing",
    "latex_ocr_transcription",
    "empty_problem",
    "duplicate",
    "invalid_issue",
)


def _compact(value: str) -> str:
    return "".join(character for character in value if not character.isspace())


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
    if any(term in prompt_text for term in ("制作备注", "备注残留", "备注")):
        return False
    original = _compact(str(issue.get("original_text") or ""))
    _, note_texts = _source_texts(source_text)
    if original and any(
        _compact(note) and (_compact(note) in original or original in _compact(note))
        for note in note_texts
    ):
        return True
    if str(issue.get("category", "")) != "其他":
        return False
    evidence = _compact(
        str(issue.get("problem") or "") + str(issue.get("reason") or "")
    )
    return any(term in evidence for term in ("制作人员", "录制"))


def _is_ocr_mistake(issue: dict[str, Any]) -> bool:
    evidence = _compact(
        str(issue.get("problem") or "") + str(issue.get("reason") or "")
    ).casefold()
    return any(term in evidence for term in _OCR_MISTAKE_TERMS)


def _is_self_correction(problem: str) -> bool:
    match = _SELF_CORRECTION.search(problem)
    return bool(match and _compact(match.group(1)) == _compact(match.group(2)))


def _has_latex_without_source(
    original: str, source_text: dict[str, Any] | None
) -> bool:
    commands = _LATEX_COMMAND.findall(original)
    if not commands:
        return False
    source_content, _ = _source_texts(source_text)
    compact_original = _compact(original)
    compact_source = _compact(source_content)
    return compact_original not in compact_source


def filter_and_dedupe_issues(
    issues: list[dict[str, Any]],
    prompt_text: str = "",
    source_text: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    kept = []
    seen: set[tuple[str, str]] = set()
    dropped = dict.fromkeys(_DROP_RULES, 0)
    has_mathtype = any("MathType" in str(warning) for warning in (warnings or []))
    for issue in issues:
        if not isinstance(issue, dict):
            dropped["invalid_issue"] += 1
            continue
        problem = str(issue.get("problem") or "").strip()
        original = str(issue.get("original_text") or "").strip()
        suggestion = str(issue.get("suggestion") or "").strip()
        normalized = {
            **issue,
            "problem": problem,
            "original_text": original,
            "suggestion": suggestion,
        }
        if not problem:
            dropped["empty_problem"] += 1
            continue
        if _is_production_note(normalized, prompt_text, source_text):
            dropped["production_note"] += 1
            continue
        if _is_ocr_mistake(normalized):
            dropped["ocr_mistake"] += 1
            continue
        if _compact(original) == _compact(suggestion) or _is_self_correction(problem):
            dropped["no_op"] += 1
            continue
        if has_mathtype and normalized.get("category") == "内容缺失":
            dropped["mathtype_missing"] += 1
            continue
        if _has_latex_without_source(original, source_text):
            dropped["latex_ocr_transcription"] += 1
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
        str(block.get("text", "")) for block in blocks if isinstance(block, dict)
    )[:limit]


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
        "OCR 结果可能有识别误差；“原文”是课件源文件中提取的内容，"
        "比 OCR 更可靠；两者冲突时以原文为准。",
        "不要把疑似 OCR 识别误差报告为课件错误；如果图片可见，以图片为最终依据。",
        "公式和符号的 OCR 转写不可靠，不得仅凭 OCR 的公式或符号判错。",
        "报告任何问题前，被指错的字词必须在图片里可见。",
        "每条问题都必须先在图片中确认 original_text 原样可见；"
        "若差异只来自 OCR 或源文本抽取，直接忽略。",
        "报告“内容缺失”前必须确认图片对应区域确实没有内容，"
        "不能仅凭 OCR 或 source_text 没提取到文字作判断。",
        "忽略页眉页脚、品牌 Logo、模板装饰文字和页码。",
        "忽略面向制作人员的备注或说明，例如“ppt 在此处分两个视频……”或“备注：……”。",
        "除非审核要求明确出现“制作备注”或“备注残留”，否则一律不报告制作备注。",
        "若明确要求检查，才可将制作备注残留单独报告为“其他”、severity=low。",
        "题目中用于作答的空白横线、未填写选项和故意留空的答案是正常内容，"
        "不得报告为内容缺失。",
        "竖排文字必须按图片里的实际阅读顺序判断；OCR 或源文本的字符顺序、"
        "换行、断行、空格差异不能单独作为错误。",
        "源文本缺少公式或 MathType 内容时，若图片中公式可见，不得报告内容缺失。",
        "结合图文上下文判断重合点标注（如 a(b)）的含义，不得只因这种格式判错。",
        "只报告确定的问题；不确定时不报。",
        "每条必须给出课件中图片可见的原样 original_text。",
        "problem、reason、suggestion 各用简短结论，不超过 120 个汉字；"
        "禁止写推测、思考过程、自我对话或备选分析。",
        '只输出严格 JSON，结构为 {"issues":[{"category":"错别字",'
        '"severity":"high|medium|low","original_text":"原样文字",'
        '"problem":"问题说明","reason":"原因","suggestion":"建议修改",'
        '"block_ids":["b1"]}]}。没有问题时输出 {"issues":[]}。',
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
        f"前一页 OCR 摘要：\n{previous_summary or '（无）'}\n"
        f"后一页 OCR 摘要：\n{next_summary or '（无）'}\n\n"
        f"OCR 结果：\n{numbered or '（无）'}\n\n"
        "原文（课件源文件提取，比 OCR 更可靠；公式以 LaTeX 给出）：\n"
        f"{source_lines}{notes}\n\n审核要求：\n{prompt_text.strip()}"
    )
