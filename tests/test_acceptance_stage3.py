from scripts.acceptance_stage3 import (
    MUTATION_CODE,
    _classify_unmatched,
    _issue_matches,
)


def test_planted_error_recall_requires_matching_issue_type() -> None:
    typo = {
        "kind": "typo",
        "before": "不等式",
        "after": "不等试",
    }
    punctuation = {
        "kind": "punctuation",
        "before": "，",
        "after": "，，",
    }
    typo_issue = {
        "category": "错别字",
        "original_text": "请判断两组不等试是否正确。",
        "problem": "“不等试”应为“不等式”。",
        "suggestion": "不等式",
    }
    assert _issue_matches(typo, typo_issue)
    assert not _issue_matches(punctuation, typo_issue)

    punctuation_issue = {
        "category": "标点符号",
        "original_text": "不等式的两边都加（或减）一个数，，不等号的方向不变。",
        "problem": "标点重复，逗号应保留一个。",
        "suggestion": "，",
    }
    assert _issue_matches(punctuation, punctuation_issue)


def test_knowledge_mutations_and_cross_page_check_are_distinct() -> None:
    axis = {
        "kind": "knowledge_axis",
        "before": "数轴上，右边的数比左边的大",
        "after": "数轴上，左边的数比右边的大",
    }
    axis_issue = {
        "category": "知识性错误",
        "original_text": "数轴上，左边的数比右边的大",
        "problem": "数轴上的大小关系表述错误。",
    }
    assert _issue_matches(axis, axis_issue)

    direction = {
        "kind": "knowledge_direction",
        "before": "不等号的方向改变",
        "after": "不等号的方向不变",
    }
    direction_issue = {
        "category": "数学结论",
        "original_text": "不等号的方向不变",
        "problem": "乘负数后不等号方向应改变。",
    }
    assert _issue_matches(direction, direction_issue)

    cross_page = {
        "kind": "cross_page_number",
        "before": "性质2",
        "after": "性质1",
    }
    cross_issue = {
        "category": "知识性错误",
        "original_text": "不等式性质 1",
        "problem": "结合前页，编号应为性质2。",
    }
    assert _issue_matches(cross_page, cross_issue)
    assert 'apply("cross_page", "cross_page_number"' in MUTATION_CODE
    assert 'apply("single_page", "typo"' in MUTATION_CODE


def test_unmatched_classification_distinguishes_ocr_and_hallucination() -> None:
    ocr_error = {
        "original_text": "“≥” “≤” “<”",
        "problem": "该符号列表遗漏了>。",
    }
    assert (
        _classify_unmatched(
            ocr_error,
            {"blocks": []},
            {"blocks": [{"text": "“≥” “≤” “<”也具有传递性."}]},
        )[0]
        == "OCR 误差引起"
    )

    hallucination = {
        "original_text": "不存在的词语",
        "problem": "该词存在错别字。",
    }
    assert _classify_unmatched(hallucination, {"blocks": []}, {"blocks": []})[0] == (
        "模型凭空产生"
    )

    grounded = {
        "original_text": "不等式",
        "problem": "此处概念有误。",
    }
    assert (
        _classify_unmatched(
            grounded,
            {"blocks": [{"text": "不等式的性质"}]},
            {"blocks": []},
        )[0]
        == "有道理的真问题"
    )
