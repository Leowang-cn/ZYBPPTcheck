from backend.pipeline.logic import (
    REVIEW_SYSTEM_PROMPT,
    bbox_to_pixels,
    filter_and_dedupe_issues,
    locate_issue,
    ocr_blocks_to_pixels,
)


def test_review_prompt_requires_visual_confirmation() -> None:
    assert "公式和符号的 OCR 转写不可靠" in REVIEW_SYSTEM_PROMPT
    assert "被指错的字词必须在图片里可见" in REVIEW_SYSTEM_PROMPT
    assert "不允许因为把握不大而省略" in REVIEW_SYSTEM_PROMPT
    assert "confidence" in REVIEW_SYSTEM_PROMPT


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
        ("不 等 式", "原词和建议相同"),
        ("情形", "将“情形”误写为“情形”"),
        (r"\not>", "公式写错"),
        ("a", "typo"),
        ("z", "other"),
    ]
    assert dropped == {
        "production_note": 2,
        "ocr_mistake": 1,
        "teaching_blank": 0,
        "decoration": 0,
        "empty_problem": 1,
        "duplicate": 1,
        "invalid_issue": 1,
        "recognition_artifact": 0,
        "text_not_in_source": 0,
        "mathtype_source_gap": 1,
    }


def test_mathtype_source_gap_filter_is_limited_to_two_categories() -> None:
    content_gap = {
        "category": "内容缺失",
        "original_text": "公式为空",
        "problem": "源文本中公式内容缺失",
    }
    visual_gap = {
        "category": "图文一致性",
        "original_text": "图中的公式",
        "problem": "图文不一致",
    }
    knowledge_error = {
        "category": "知识性错误",
        "original_text": "性质2",
        "problem": "性质编号错误",
    }
    formula_warning = ["含 1 个 MathType 公式，原文缺失，依赖 OCR"]

    kept, dropped = filter_and_dedupe_issues(
        [content_gap], warnings=formula_warning
    )
    assert kept == []
    assert dropped["mathtype_source_gap"] == 1

    kept, dropped = filter_and_dedupe_issues([content_gap])
    assert kept[0]["category"] == "内容缺失"
    assert dropped["mathtype_source_gap"] == 0

    kept, dropped = filter_and_dedupe_issues(
        [visual_gap, knowledge_error],
        source_text={"has_formula_objects": True},
    )
    assert [issue["category"] for issue in kept] == ["知识性错误"]
    assert dropped["mathtype_source_gap"] == 1


def test_source_text_drops_fullwidth_ocr_transcription_artifact() -> None:
    issue = {
        "category": "标点与全半角",
        "original_text": "（3）1班活动总分p比2班活动总分q少.",
        "problem": "句末使用了英文句号。",
        "source": "model",
    }
    kept, dropped = filter_and_dedupe_issues(
        [issue],
        source_text={
            "kind": "pptx",
            "blocks": [
                {"text": "（3）1班活动总分p比2班活动总分q少．"}
            ],
        },
    )
    assert kept == []
    assert dropped["recognition_artifact"] == 1
    assert dropped["text_not_in_source"] == 0

    issue["original_text"] = "甲A 3,4"
    kept, dropped = filter_and_dedupe_issues(
        [issue],
        source_text={
            "kind": "dom",
            "blocks": [{"text": "甲Ａ ３，４\u200b"}],
        },
    )
    assert kept == []
    assert dropped["recognition_artifact"] == 1


def test_source_text_drops_unmatched_original_but_respects_guards() -> None:
    issue = {
        "category": "错别字",
        "original_text": "画面中不存在的文字",
        "problem": "内容有误",
        "source": "model",
    }
    eligible = {
        "kind": "pptx",
        "blocks": [{"text": "源课件里的其他内容"}],
    }
    kept, dropped = filter_and_dedupe_issues([issue], source_text=eligible)
    assert kept == []
    assert dropped["text_not_in_source"] == 1

    for source_text, warnings in (
        ({**eligible, "kind": "none"}, []),
        ({"kind": "pptx", "blocks": []}, []),
        (eligible, ["含 1 个 MathType 公式，原文缺失"]),
    ):
        kept, dropped = filter_and_dedupe_issues(
            [issue], source_text=source_text, warnings=warnings
        )
        assert len(kept) == 1
        assert kept[0]["original_text"] == issue["original_text"]
        assert dropped["text_not_in_source"] == 0


def test_source_text_filter_skips_rule_issues() -> None:
    issue = {
        "category": "编号连续性",
        "original_text": "性质2",
        "problem": "编号跳号",
        "source": "rule",
    }
    kept, dropped = filter_and_dedupe_issues(
        [issue],
        source_text={"kind": "pptx", "blocks": [{"text": "性质3"}]},
    )
    assert len(kept) == 1
    assert kept[0]["source"] == "rule"
    assert dropped["text_not_in_source"] == 0

    issue["source"] = "model"
    issue["sources"] = ["qwen3.6-plus", "rule"]
    kept, dropped = filter_and_dedupe_issues(
        [issue],
        source_text={"kind": "pptx", "blocks": [{"text": "性质3"}]},
    )
    assert len(kept) == 1
    assert dropped["text_not_in_source"] == 0


def test_production_notes_are_kept_when_prompt_explicitly_requests_them() -> (
    None
):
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
    assert len(kept) == 1
    assert kept[0]["category"] == "公式与符号"
    assert kept[0]["original_text"] == issue["original_text"]
    assert not any(dropped.values())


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


def test_confidence_is_optional_and_never_filters_candidates() -> None:
    from backend.llm.client import ReviewIssue

    for value, expected in [
        (None, 0.5),
        ("unknown", 0.5),
        (0.0, 0.0),
        (2, 1.0),
        (float("nan"), 0.5),
    ]:
        issue = ReviewIssue(
            original_text="具体文字", problem="待人工核对", confidence=value
        ).model_dump()
        assert issue["confidence"] == expected
        kept, _ = filter_and_dedupe_issues([issue])
        assert len(kept) == 1
    assert ReviewIssue().confidence == 0.5


def test_context_outlines_include_titles_and_numbering_but_not_body():
    from backend.pipeline.logic import (
        page_outline,
        page_title,
        review_user_prompt,
    )

    source = {
        "blocks": [
            {"text": "不等式的性质", "role": "title"},
            {"text": "很长的正文段落不应出现在邻页摘要中。"},
            {"text": "性质2\n这是性质的详细解释。"},
            {"text": "制作备注", "role": "note"},
        ]
    }
    outline = page_outline(None, source)
    assert page_title(None, source) == "不等式的性质"
    assert "性质2" in outline
    assert "详细解释" not in outline
    assert "正文段落" not in outline
    assert "制作备注" not in outline
    prompt = review_user_prompt(
        "课件",
        3,
        5,
        {"blocks": []},
        [],
        "第1页\n第2页",
        "第4页\n第5页",
        "全面审核",
        page_titles="第1页：导入\n第5页：总结",
    )
    assert "前 2 页标题与编号摘要" in prompt
    assert "后 2 页标题与编号摘要" in prompt
    assert "第5页：总结" in prompt


def test_mentioning_or_negating_ocr_does_not_hide_a_real_defect():
    issue = {
        "original_text": "不等试",
        "problem": "不是OCR识别误差，原文中不等试是错别字",
        "suggestion": "不等式",
    }
    kept, drops = filter_and_dedupe_issues([issue])
    assert len(kept) == 1
    assert kept[0]["category"] == "其他"
    assert kept[0]["original_text"] == issue["original_text"]
    assert drops["ocr_mistake"] == 0


def test_default_notes_exemption_survives_explicit_negative_instruction():
    note = "ppt 在此处分两个视频，主讲录制注意过渡"
    issues = [
        {"category": "其他", "original_text": note, "problem": "制作备注残留"}
    ]
    for prompt in ("全面审核；制作备注默认不报。", "忽略制作备注。"):
        kept, dropped = filter_and_dedupe_issues(
            issues, prompt_text=prompt, source_text={"notes": note}
        )
        assert not kept
        assert dropped["production_note"] == 1


def test_only_explicit_whitelist_exempts_answer_blanks_and_branding():
    issues = [
        {"original_text": text, "problem": "疑似内容缺失"}
        for text in ("______", "（  ）", "100 作业帮", "标题：TODO")
    ]
    kept, _ = filter_and_dedupe_issues(issues)
    assert [item["original_text"] for item in kept] == ["标题：TODO"]


def test_visible_production_notes_keep_their_exemption_in_any_category():
    note = "ppt在此处分两个视频，主讲录制注意过渡"
    issue = {
        "category": "页面残留",
        "original_text": note,
        "problem": "页面包含录制备注",
    }
    kept, dropped = filter_and_dedupe_issues(
        [issue],
        prompt_text="制作备注默认不报",
        source_text={"blocks": [{"text": note}]},
    )
    assert kept == []
    assert dropped["production_note"] == 1
