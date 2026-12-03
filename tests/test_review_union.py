"""The union must improve coverage without dropping low confidence issues."""

from backend.pipeline.union import edit_similarity, merge_issues


def issue(text="不等试的性质", problem="存在错别字，应为不等式", **fields):
    return {
        "page_index": 1,
        "original_text": text,
        "problem": problem,
        "sources": ["model-a"],
        **fields,
    }


def test_union_merges_similar_anchors_and_descriptions_with_provenance():
    results = merge_issues(
        [
            issue(text="不等试的性质说明文字", confidence=0.2, severity="low"),
            issue(
                text="不等试的性质说明文字。",
                sources=["model-b"],
                confidence=0.9,
                severity="high",
                evidence="应为式字",
            ),
        ]
    )
    assert len(results) == 1
    assert results[0]["sources"] == ["model-a", "model-b"]
    assert results[0]["confidence"] == 0.9
    assert results[0]["severity"] == "high"
    assert results[0]["evidence"] == "应为式字"
    assert len(results[0]["variants"]) == 2
    assert edit_similarity("abcdefghij", "abcdefghiZ") == 0.9


def test_distinct_problems_and_pages_never_merge():
    assert (
        len(
            merge_issues(
                [
                    issue(),
                    issue(problem="题目所写的数学结论错误"),
                    issue(page_index=2),
                    issue(text="另一个问题"),
                ]
            )
        )
        == 4
    )


def test_dual_model_first_then_severity_then_confidence_without_filtering():
    results = merge_issues(
        [
            issue(text="low", severity="low", confidence=0),
            issue(text="high", severity="high", confidence=1),
            issue(
                text="dual",
                severity="low",
                confidence=0.1,
                sources=["model-a", "model-b"],
            ),
            issue(text="unknown", severity="high", confidence=None),
        ]
    )
    assert [item["original_text"] for item in results] == [
        "dual",
        "high",
        "unknown",
        "low",
    ]
    assert results[2]["confidence"] == 0.5


def test_independent_models_receive_supported_inputs_and_preserve_failure(
    tmp_path,
):
    import asyncio

    from backend.config import Settings
    from backend.llm.client import LLMError
    from backend.pipeline.worker import JobWorker

    settings = Settings.from_env(
        {"SECOND_REVIEW_MODEL": "model-b"}, tmp_path / "missing.env"
    )
    worker = object.__new__(JobWorker)
    worker.settings = settings
    calls = []

    class Client:
        def model(self, name):
            return {"role": "review", "vision": name == "model-a"}

        async def review(self, model, system, user, image):
            calls.append((model, image))
            if model == "model-b":
                raise LLMError("unavailable", "第二模型暂不可用")
            return {"issues": [issue(confidence=0)]}

    worker.llm = Client()
    record = {
        "source_text": None,
        "width": 100,
        "height": 100,
        "display_name": "test",
        "bytes": b"png",
    }
    result = asyncio.run(
        worker._run_page_reviews(
            {1: record}, {1: {"blocks": []}}, "model-a", "全面审核", 1
        )
    )
    raw, _ = result[1]
    assert calls == [("model-a", b"png"), ("model-b", None)]
    assert raw["issues"][0]["confidence"] == 0
    assert raw["issues"][0]["sources"] == ["model-a"]
    assert raw["model_errors"] == {"model-b": "第二模型暂不可用"}
    assert raw["model_outputs"]["model-a"]["issues"]


def test_symbols_are_preserved_and_different_formulas_never_merge():
    assert (
        len(
            merge_issues(
                [
                    issue(text="1+2=3", problem="公式错误"),
                    issue(
                        text="1-2=3", problem="公式错误", sources=["model-b"]
                    ),
                ]
            )
        )
        == 2
    )
    result = merge_issues(
        [
            issue(text="≥", problem="不等号方向错误"),
            issue(text="≥", problem="不等号方向错误", sources=["model-b"]),
        ]
    )
    assert len(result) == 1
    assert result[0]["sources"] == ["model-a", "model-b"]


def test_independent_confirmation_survives_ocr_claim_in_other_variant():
    from backend.pipeline.logic import filter_and_dedupe_issues

    for reverse in (False, True):
        candidates = [
            issue(problem="不等试字形错误", reason="原文中可见不等试"),
            issue(
                problem="不等试字形错误",
                reason="可能是OCR识别误差",
                sources=["model-b"],
            ),
        ]
        if reverse:
            candidates.reverse()
        merged = merge_issues(candidates)
        kept, _ = filter_and_dedupe_issues(merged)
        assert len(kept) == 1
        assert len(kept[0]["sources"]) == 2
