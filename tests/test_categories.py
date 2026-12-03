from backend.pipeline.categories import CATEGORY_ENUM, normalize_category
from backend.pipeline.logic import filter_and_dedupe_issues
from backend.pipeline.rules import run_rules


def test_nearby_model_categories_map_to_the_fixed_enum() -> None:
    assert normalize_category("标点与全半角") == "标点与格式"
    assert normalize_category("全半角与空格") == "标点与格式"
    assert normalize_category("标点符号") == "标点与格式"
    assert normalize_category("编号连续性") == "编号"
    assert normalize_category("编号") == "编号"
    assert normalize_category("模型新增类别") == "其他"
    assert set(map(normalize_category, CATEGORY_ENUM)) == set(CATEGORY_ENUM)


def test_model_and_rule_outputs_are_normalized() -> None:
    model_issues, _ = filter_and_dedupe_issues(
        [
            {
                "category": "标点与全半角",
                "original_text": "已知",
                "problem": "标点错误",
            },
            {
                "category": "未知类别",
                "original_text": "文字",
                "problem": "需要复核",
            },
        ]
    )
    assert [issue["category"] for issue in model_issues] == [
        "标点与格式",
        "其他",
    ]

    rule_issue = run_rules(
        [
            {
                "index": 1,
                "width": 1000,
                "height": 600,
                "source_text": {
                    "blocks": [{"text": "【方法（第一步】", "bbox": [10, 10, 400, 80]}]
                },
            }
        ],
        {"punctuation": True},
    )[0]
    assert rule_issue["category"] == "标点与格式"
