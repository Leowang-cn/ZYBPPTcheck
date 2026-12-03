from scripts.stage6_1_report import build_report


def summary(issue_count: int, elapsed: float) -> dict:
    return {
        "job_id": f"job-{issue_count}",
        "total_issue_count": issue_count,
        "total_elapsed_s": elapsed,
        "issues": [
            {
                "page_index": 3,
                "seq": 1,
                "category": "知识性错误",
                "original_text": "p ≤ q",
            }
        ],
        "planted_error_count": 4,
        "recalled_errors": 4,
        "located_errors": 4,
        "cross_page_checks": [{"recalled": False}],
    }


def test_stage6_1_report_includes_audit_and_unmet_targets() -> None:
    current = summary(36, 124.55)
    audit = {
        "original": {
            "job_id": "job-36",
            "confirmed_false_positive_lower_bound": 1,
            "pending_review_count": 1,
            "retained_issue_count": 1,
            "false_positives": [
                {
                    "page_index": 3,
                    "seq": 1,
                    "cause": "ocr_transcription",
                    "reason": "图片为严格小于关系。",
                }
            ],
            "pending": [],
            "retained": [],
        }
    }
    report = build_report(
        summary(45, 143.77),
        summary(50, 103.18),
        current,
        summary(42, 109.37),
        {
            "original": {"confirmed_false_positive_lower_bound": 39},
            "mutated": {"confirmed_false_positive_lower_bound": 38},
        },
        audit,
        {"recognition_artifact": 1, "text_not_in_source": 0},
        {"recognition_artifact": 0, "text_not_in_source": 0},
    )
    assert "| 定稿 | 45 | 36 | 39 | 1 |" in report
    assert "p ≤ q" in report
    assert "ocr_transcription" in report
    assert "未达到 15 条以内" in report
    assert "跨页编号 0/1" in report
