from io import BytesIO

from PIL import Image

from backend.pipeline.logic import (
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
    issues = [
        {"original_text": "a", "problem": " typo ", "suggestion": "b"},
        {"original_text": "a", "problem": "typo", "suggestion": "c"},
        {"original_text": "same", "problem": "valid", "suggestion": "same"},
        {"original_text": "x", "problem": "  ", "suggestion": "y"},
        {"original_text": "z", "problem": "other", "suggestion": "q"},
    ]
    result = filter_and_dedupe_issues(issues)
    assert [(item["original_text"], item["problem"]) for item in result] == [
        ("a", "typo"),
        ("z", "other"),
    ]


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
