from scripts.model_bench import infer_bbox_format


def test_bbox_system_is_inferred_against_pptx_text_boxes() -> None:
    page = {
        "index": 1,
        "width": 2000,
        "height": 1000,
        "source_text": {
            "blocks": [{"text": "数学结论成立", "bbox": [1400, 200, 1800, 300]}]
        },
    }
    normalized = [
        {
            "page_index": 1,
            "result": {
                "blocks": [{"text": "数学结论成立", "bbox": [700, 200, 900, 300]}]
            },
        }
    ]
    assert infer_bbox_format(normalized, {1: page})[0] == "norm1000"

    pixel = [
        {
            "page_index": 1,
            "result": {
                "blocks": [{"text": "数学结论成立", "bbox": [1400, 200, 1800, 300]}]
            },
        }
    ]
    assert infer_bbox_format(pixel, {1: page})[0] == "pixel"
