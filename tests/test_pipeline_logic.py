from io import BytesIO

from PIL import Image

from backend.pipeline.logic import (
    REVIEW_SYSTEM_PROMPT,
    bbox_to_pixels,
    filter_and_dedupe_issues,
    locate_issue,
    mask_image_bytes,
    ocr_blocks_to_pixels,
    source_blocks_for_model,
)


def png_bytes(size=(100, 100), color=(255, 255, 255)):
    image = Image.new("RGB", size, color)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_review_prompt_requires_visual_confirmation_for_words_and_symbols() -> None:
    assert "公式和符号的 OCR 转写不可靠" in REVIEW_SYSTEM_PROMPT
    assert "被指错的字词必须在图片里可见" in REVIEW_SYSTEM_PROMPT


def test_bbox_coordinate_conversion_for_norm1000_and_pixels() -> None:
    assert bbox_to_pixels([100, 200, 500, 600], "norm1000", 2000, 1000) == [
        200,
        200,
        1000,
        600,
    ]
    assert bbox_to_pixels([10, 20, 50, 60], "pixel", 2000, 1000) == [
        10,
        20,
        50,
        60,
    ]
    assert bbox_to_pixels([0, 0, 1, 1], "none", 100, 100) is None


def test_block_ids_then_fuzzy_text_location() -> None:
    ocr = [
        {"id": "b1", "text": "一元二次不等试", "bbox": [10, 20, 80, 40]},
        {"id": "b2", "text": "结论成立", "bbox": [20, 50, 80, 70]},
    ]
    boxes, source = locate_issue(
        {"block_ids": ["b2"], "original_text": "无关"}, ocr, []
    )
    assert (boxes, source) == ([[20, 50, 80, 70]], "ocr")
    boxes, source = locate_issue(
        {"block_ids": [], "original_text": "一元二次不等式"}, ocr, []
    )
    assert (boxes, source) == ([[10, 20, 80, 40]], "ocr")
    boxes, source = locate_issue(
        {"original_text": "源文件结论"},
        [],
        [{"text": "源文件结论已知", "bbox": [2, 3, 40, 20]}],
    )
    assert (boxes, source) == ([[2, 3, 40, 20]], "source_text")


def test_issue_filtering_and_deduplication() -> None:
    note = "ppt 在此处分两个视频，主讲录制注意过渡"
    issues = [
        {
            "category": "其他",
            "original_text": note,
            "problem": "存在制作备注残留",
            "reason": "制作人员录制提示",
            "suggestion": "",
        },
        {
            "category": "其他",
            "original_text": "内部视频剪辑说明",
            "problem": "页面包含制作人员备注",
            "reason": "录制提示",
            "suggestion": "",
        },
        {
            "category": "错别字",
            "original_text": "≥",
            "problem": "OCR识别将≥误识别为>",
            "reason": "OCR识别误差",
            "suggestion": ">",
        },
        {
            "original_text": "不 等 式",
            "problem": "原词和建议相同",
            "suggestion": "不等式",
        },
        {
            "original_text": "情形",
            "problem": "将“情形”误写为“情形”",
            "suggestion": "情境",
        },
        {
            "category": "内容缺失",
            "original_text": "公式为空",
            "problem": "源文本中公式内容缺失",
            "suggestion": "补公式",
        },
        {
            "category": "公式错误",
            "original_text": r"\not>",
            "problem": "公式写错",
            "suggestion": ">",
        },
        {"original_text": "a", "problem": " typo ", "suggestion": "b"},
        {"original_text": "a", "problem": "typo", "suggestion": "c"},
        {"original_text": "x", "problem": "  ", "suggestion": "y"},
        {"original_text": "z", "problem": "other", "suggestion": "q"},
        None,
    ]
    result, dropped = filter_and_dedupe_issues(
        issues,
        source_text={"blocks": [{"role": "note", "text": note}]},
        warnings=["含 1 个 MathType 公式，原文缺失，依赖 OCR"],
    )
    assert [(item["original_text"], item["problem"]) for item in result] == [
        ("a", "typo"),
        ("z", "other"),
    ]
    assert dropped == {
        "production_note": 2,
        "ocr_mistake": 1,
        "no_op": 2,
        "mathtype_missing": 1,
        "latex_ocr_transcription": 1,
        "empty_problem": 1,
        "duplicate": 1,
        "invalid_issue": 1,
    }


def test_production_notes_are_kept_when_prompt_explicitly_requests_them() -> None:
    note = "ppt 在此处分两个视频，主讲录制注意过渡"
    issues = [
        {
            "category": "其他",
            "original_text": note,
            "problem": "存在制作备注残留",
            "suggestion": "",
        }
    ]
    kept, dropped = filter_and_dedupe_issues(
        issues,
        prompt_text="请检查备注残留。",
        source_text={"notes": note},
    )
    assert len(kept) == 1
    assert dropped["production_note"] == 0


def test_latex_ocr_transcription_is_retained_when_source_contains_it() -> None:
    issue = {
        "category": "公式错误",
        "original_text": r"\not>",
        "problem": "公式写错",
        "suggestion": ">",
    }
    kept, dropped = filter_and_dedupe_issues(
        [issue], source_text={"blocks": [{"text": r"\not>"}]}
    )
    assert kept == [issue]
    assert dropped["latex_ocr_transcription"] == 0


def test_overseas_brand_mask_and_source_text_filter() -> None:
    source = png_bytes()
    domestic = mask_image_bytes(source, {"region": "domestic"}, ((0.8, 0, 1, 0.1),))
    assert domestic == source
    masked = mask_image_bytes(source, {"region": "overseas"}, ((0.8, 0, 1, 0.1),))
    with Image.open(BytesIO(masked)) as image:
        assert image.getpixel((95, 5)) == (0, 0, 0)
        assert image.getpixel((50, 50)) == (255, 255, 255)

    text = {
        "blocks": [
            {"text": "Logo", "bbox": [85, 1, 99, 8]},
            {"text": "正文", "bbox": [10, 30, 50, 40]},
        ]
    }
    regions = ((0.8, 0, 1, 0.1),)
    overseas = source_blocks_for_model(text, regions, 100, 100)
    domestic_blocks = source_blocks_for_model(text, regions, 100, 100)
    assert [item["text"] for item in overseas] == ["正文"]
    assert [item["text"] for item in domestic_blocks] == ["正文"]


def test_ocr_block_ids_are_stable_and_invalid_boxes_removed() -> None:
    blocks = ocr_blocks_to_pixels(
        [
            {"text": "hello", "bbox": [10, 10, 50, 50]},
            {"text": "bad", "bbox": [0, 0, 1001, 2]},
        ],
        "norm1000",
        200,
        100,
    )
    assert blocks[0] == {
        "text": "hello",
        "bbox": [2, 1, 10, 5],
        "id": "b1",
    }
    assert blocks[1] == {"text": "bad", "id": "b2"}
