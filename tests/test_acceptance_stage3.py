from scripts.acceptance_stage3 import _issue_matches


def test_planted_error_recall_requires_matching_issue_type() -> None:
    typo = {
        "kind": "typo",
        "before": "不等式",
        "after": "不等试",
    }
    punctuation = {
        "kind": "punctuation",
        "before": "，",
        "after": "。",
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
        "original_text": "结论正确。",
        "problem": "此处逗号应改为句号。",
        "suggestion": "。",
    }
    assert _issue_matches(punctuation, punctuation_issue)
