"""Examples of deterministic review rules and their editorial exemptions."""

from typing import Any

import pytest

from backend.pipeline.rules import RULE_NAMES, run_rules


def page(index: int, *texts: str) -> dict[str, Any]:
    return {
        "index": index,
        "width": 1000,
        "height": 600,
        "source_text": {
            "blocks": [
                {"text": text, "bbox": [20, 20 + n * 40, 800, 55 + n * 40]}
                for n, text in enumerate(texts)
            ],
        },
    }


def only(name: str) -> dict[str, bool]:
    return {rule: rule == name for rule in RULE_NAMES}


def test_displayed_page_numbers_find_duplicates_and_jumps() -> None:
    pages = [
        page(1, "1 / 4"),
        page(2, "2 / 4"),
        page(3, "2 / 4"),
        page(4, "5 / 4"),
    ]
    for item in pages:
        item["source_text"]["blocks"][0]["role"] = "page_number"
    issues = run_rules(pages, only("page_numbers"))
    assert [issue["page_index"] for issue in issues] == [3, 4]
    assert "已在第 2 页出现" in issues[0]["evidence"]
    assert "页码不连续" in issues[1]["evidence"]
    assert "超过" in issues[1]["evidence"]


def test_displayed_total_and_bottom_corner_numbers() -> None:
    first, second = page(1, "第1页 共3页"), page(2, "3")
    second["source_text"]["blocks"][0]["bbox"] = [920, 550, 980, 580]
    issues = run_rules([first, second], only("page_numbers"))
    assert len(issues) == 2
    assert "实际渲染 2 页" in issues[0]["evidence"]
    assert "页码不连续" in issues[1]["evidence"]


def test_plain_numbers_in_body_are_not_page_numbers() -> None:
    assert not run_rules([page(1, "3"), page(2, "5")], only("page_numbers"))


def test_page_numbers_must_be_visible_in_source_text() -> None:
    pages = [page(1), page(2)]
    for item, text in zip(pages, ("1/2", "1/2")):
        item["ocr_result"] = {
            "blocks": [
                {"text": text, "bbox": [900, 550, 980, 580]},
            ]
        }
    assert not run_rules(pages, only("page_numbers"))


def test_body_fractions_are_not_displayed_page_numbers() -> None:
    assert not run_rules([page(1, "分数运算", "1/2", "3 / 5")], only("page_numbers"))


def test_fraction_style_page_numbers_in_footer_remain_checked() -> None:
    first, second = page(1, "1/2"), page(2, "1/2")
    for item in (first, second):
        item["source_text"]["blocks"][0]["bbox"] = [900, 550, 980, 580]
    issues = run_rules([first, second], only("page_numbers"))
    assert len(issues) == 1
    assert "已在第 1 页出现" in issues[0]["evidence"]


@pytest.mark.parametrize(
    ("texts", "kind"),
    [
        (["性质1\n性质2\n性质4"], "跳号"),
        (["例1\n例题2\n例3\n例题3"], "重复"),
        (["练习三\n练习一\n练习二"], "顺序颠倒"),
        (["① 第一步\n② 第二步\n④ 第四步"], "跳号"),
    ],
)
def test_numbering_reports_specific_sequence_problems(
    texts: list[str],
    kind: str,
) -> None:
    issues = run_rules([page(1, *texts)], only("numbering"))
    assert len(issues) == 1
    assert kind in issues[0]["problem"]


def test_label_sequences_cross_pages_but_circled_steps_restart() -> None:
    pages = [
        page(1, "性质1\n性质2", "① 一\n② 二"),
        page(2, "性质4", "① 一\n② 二"),
    ]
    issues = run_rules(pages, only("numbering"))
    assert len(issues) == 1
    assert issues[0]["page_index"] == 2
    assert "性质" in issues[0]["problem"]


def test_two_number_events_across_pages_trigger_numbering_check() -> None:
    pages = [page(1, "性质1"), page(2, "性质1")]
    issues = run_rules(pages, only("numbering"))
    assert len(issues) == 1
    assert issues[0]["page_index"] == 2
    assert "重复" in issues[0]["problem"]


def test_same_column_number_events_skip_an_intervening_other_column() -> None:
    first, intervening, last = (
        page(6, "性质1"),
        page(7, "性质1"),
        page(8, "性质1"),
    )
    first["source_text"]["blocks"][0]["bbox"] = [200, 20, 400, 50]
    intervening["source_text"]["blocks"][0]["bbox"] = [600, 20, 800, 50]
    last["source_text"]["blocks"][0]["bbox"] = [205, 20, 405, 50]
    issues = run_rules([first, intervening, last], only("numbering"))
    assert len(issues) == 1
    assert issues[0]["page_index"] == 8
    assert "重复" in issues[0]["problem"]


def test_two_number_events_on_one_page_do_not_trigger_numbering_check() -> None:
    assert not run_rules([page(1, "性质1", "性质3")], only("numbering"))


def test_three_number_events_on_one_page_trigger_numbering_check() -> None:
    issues = run_rules(
        [page(1, "性质1", "性质3", "性质4")], only("numbering")
    )
    assert len(issues) == 1
    assert "跳号" in issues[0]["problem"]


def test_normal_numbered_reference_is_not_a_new_numbered_item() -> None:
    assert not run_rules(
        [page(1, "性质1", "性质2", "根据性质1可以证明")],
        only("numbering"),
    )


def test_numbering_must_be_visible_in_source_text() -> None:
    item = page(1)
    item["ocr_result"] = {
        "blocks": [{"text": "性质1\n性质3\n性质4", "bbox": [20, 20, 800, 180]}]
    }
    assert not run_rules([item], only("numbering"))


def test_circled_answer_combinations_are_not_sequential_items() -> None:
    assert not run_rules([page(1, "A.①② B.①③ C.②③ D.①②③")], only("numbering"))


def test_pairing_across_blocks_and_math_intervals() -> None:
    good = page(1, "他说：“正确结论。”", "范围：(0,1]。")
    assert not run_rules([good], only("punctuation"))
    split = page(1, "他说：“正确", "结论。”")
    assert len(run_rules([split], only("punctuation"))) == 2
    bad = page(2, "【方法（第一步】", "他说「结论。")
    issues = run_rules([bad], only("punctuation"))
    assert len(issues) == 2
    assert all(issue["category"] == "标点与格式" for issue in issues)


def test_english_punctuation_inside_chinese_is_reported() -> None:
    issues = run_rules(
        [
            page(
                1,
                "已知:两个数：求它们的和,结果正确，结论。",
                "网址 https://example.com",
            )
        ],
        only("punctuation"),
    )
    assert len(issues) == 1
    assert issues[0]["original_text"] == ("已知:两个数：求它们的和,结果正确，结论。")


def test_mixed_english_punctuation_must_be_in_one_paragraph() -> None:
    assert not run_rules(
        [page(1, "已知:两个数", "求它们的和，结果正确。")],
        only("punctuation"),
    )
    assert not run_rules([page(1, "已知:两个数，求它们的和。")], only("punctuation"))


def test_options_find_missing_and_duplicate_labels() -> None:
    issues = run_rules(
        [page(1, "下列正确的有几个？", "A. 1", "C. 2", "C. 3", "D. 4")],
        only("options"),
    )
    assert len(issues) == 1
    assert "缺少 B" in issues[0]["evidence"]
    assert "重复 C" in issues[0]["evidence"]


def test_option_rule_ignores_answer_marker_and_three_complete_choices() -> None:
    assert not run_rules([page(1, "下列正确的有几个？", "B")], only("options"))
    assert not run_rules(
        [page(1, "下列正确的有几个？", "A.甲 B.乙 C.丙")],
        only("options"),
    )


def test_explicit_option_count_and_multiple_complete_questions() -> None:
    assert not run_rules(
        [page(1, "本题有三个选项。", "A.甲 B.乙 C.丙")],
        only("options"),
    )
    assert not run_rules(
        [page(1, "A.甲 B.乙 C.丙 D.丁", "A.一 B.二 C.三 D.四")],
        only("options"),
    )


def test_placeholders_preserve_answer_blanks_and_decorations() -> None:
    candidate = page(
        1,
        "TODO: 补充结论",
        "标题：______",
        "待补充？？？",
        "________",
        "答案：________",
        "备注：TODO 修改封面",
    )
    candidate["source_text"]["blocks"].append(
        {"text": "TODO", "role": "decoration", "bbox": [1, 1, 20, 20]}
    )
    issues = run_rules([candidate], only("placeholders"))
    assert [issue["original_text"] for issue in issues] == [
        "TODO: 补充结论",
        "标题：______",
        "待补充？？？",
    ]


def test_placeholder_threshold_keeps_short_underscores_as_answer_blanks() -> None:
    assert not run_rules(
        [page(1, "標題：___", "填空：________", "答案：________")],
        only("placeholders"),
    )


def test_placeholder_threshold_reports_long_underline_outside_answer_context() -> None:
    issues = run_rules([page(1, "课程标题", "______")], only("placeholders"))
    assert [issue["original_text"] for issue in issues] == ["______"]


def test_answer_blank_whitelist_uses_other_blocks_on_page() -> None:
    issues = run_rules(
        [
            page(1, "请给下面文章填写标题", "标题：______"),
            page(2, "填空：", "作者：______", "日期：______", "TODO 补充插图"),
        ],
        only("placeholders"),
    )
    assert [issue["original_text"] for issue in issues] == ["TODO 补充插图"]


def test_spacing_requires_conflicting_styles_on_same_page() -> None:
    assert not run_rules(
        [page(1, "长度3cm", "宽度5cm"), page(2, "长度 3 cm")],
        only("spacing"),
    )
    issues = run_rules([page(1, "长度3cm", "宽度 5 cm")], only("spacing"))
    assert {issue["problem"] for issue in issues} == {
        "同一页中文与数字之间的空格不一致",
        "同一页数字与单位之间的空格不一致",
    }


def test_spacing_does_not_mix_letter_directions_or_single_examples() -> None:
    assert not run_rules([page(1, "a > b 读作 “ a 大于 b ”", "性质2")], only("spacing"))


def test_spacing_uses_authoritative_source_when_ocr_conflicts() -> None:
    candidate = page(1, "长度3cm", "宽度5cm")
    candidate["ocr_result"] = {
        "blocks": [{"text": "宽度 5 cm", "bbox": [20, 60, 800, 95]}]
    }
    assert not run_rules([candidate], only("spacing"))


def test_source_punctuation_overrides_ocr_transcription() -> None:
    candidate = page(1, "已知：三个点。", "长度3cm")
    candidate["ocr_result"] = {
        "blocks": [
            {"text": "已知:三个点", "bbox": [22, 21, 798, 54]},
            {"text": "长度 3 cm", "bbox": [22, 61, 798, 94]},
        ]
    }
    assert not run_rules([candidate])


def test_image_text_is_checked_alongside_source_text() -> None:
    candidate = page(1, "课程标题")
    candidate["ocr_result"] = {
        "blocks": [
            {"id": "b1", "text": "课程标题", "bbox": [22, 21, 798, 54]},
            {"id": "b2", "text": "TODO 替换图片", "bbox": [10, 200, 300, 240]},
        ]
    }
    issues = run_rules([candidate], only("placeholders"))
    assert len(issues) == 1
    assert issues[0]["original_text"] == "TODO 替换图片"
    assert issues[0]["bbox"] == [10, 200, 300, 240]
    assert issues[0]["block_ids"] == ["b2"]


def test_ocr_cannot_reintroduce_source_decoration() -> None:
    candidate = page(1, "TODO")
    candidate["source_text"]["blocks"][0]["role"] = "decoration"
    candidate["ocr_result"] = {
        "blocks": [
            {"text": "TODO", "bbox": [22, 21, 798, 54]},
        ]
    }
    assert not run_rules([candidate], only("placeholders"))


def test_missing_ocr_boxes_preserve_new_content() -> None:
    candidate = page(1, "已知：三个点。")
    candidate["ocr_result"] = {
        "blocks": [
            {"text": "已知:三个点"},
            {"text": "TODO 更新图示"},
        ]
    }
    issues = run_rules([candidate])
    assert [issue["original_text"] for issue in issues] == ["TODO 更新图示"]
    assert "整页" in issues[0]["location_note"]


def test_ocr_fallback_and_page_location_when_bbox_missing() -> None:
    candidate = {
        "index": 2,
        "ocr_result": {"blocks": [{"id": "b4", "text": "TODO 更新图示"}]},
    }
    issues = run_rules([candidate], only("placeholders"))
    assert len(issues) == 1
    issue = issues[0]
    assert issue["source"] == "rule"
    assert issue["sources"] == ["rule"]
    assert issue["block_ids"] == ["b4"]
    assert issue["bbox"] is None
    assert "第 2 页整页" in issue["location_note"]
    assert issue["evidence"] and issue["confidence"] > 0


def test_every_rule_switch_can_disable_findings() -> None:
    pages = [page(1, "TODO ???", "性质1\n性质3", "【缺少右括号")]
    assert run_rules(pages)
    assert not run_rules(pages, {name: False for name in RULE_NAMES})


def test_finding_has_actual_quoted_text_and_pixel_box() -> None:
    text = "示意图 TODO"
    issue = run_rules([page(1, text)], only("placeholders"))[0]
    assert issue["original_text"] == text
    assert issue["bbox"] == [20, 20, 800, 55]
    assert issue["location_note"] == ""


def test_full_nature_title_duplicates_are_checked_not_body_references():
    pages = [
        page(1, "不等式的基本性质1"),
        page(2, "不等式的基本性质1", "正确。依据：性质1，两边同加2。"),
        page(3, "不等式的基本性质2"),
    ]
    issues = run_rules(pages, only("numbering"))
    assert len(issues) == 1
    assert issues[0]["page_index"] == 2
    assert "重复" in issues[0]["problem"]


def test_stage6_real_false_positive_rule_samples_stay_silent() -> None:
    examples = [
        [page(3, "下列正确的式子是", "A. x", "B")],
        [page(7, "不等式的基本性质1"), page(8, "不等式的基本性质2")],
        [page(13, "例1 判断下列变形是否正确")],
        [
            {
                "index": 16,
                "width": 1800,
                "height": 1080,
                "source_text": {
                    "blocks": [
                        {
                            "text": "不等式性质3\n不等式性质4",
                            "bbox": [820, 380, 1130, 530],
                        },
                        {
                            "text": "不等式性质2",
                            "bbox": [290, 400, 545, 490],
                        },
                        {
                            "text": "不等式性质3\n不等式性质5",
                            "bbox": [260, 660, 570, 810],
                        },
                        {
                            "text": "不等式性质2\n不等式性质4",
                            "bbox": [850, 660, 1100, 745],
                        },
                    ]
                },
            }
        ],
        [page(4, "a > b 读作 “ a 大于 b ”")],
        [page(16, "不等式性质2\n不等式性质4")],
    ]
    assert not run_rules(examples[0], only("options"))
    for pages in examples[1:4]:
        assert not run_rules(pages, only("numbering"))
    for pages in examples[4:]:
        assert not run_rules(pages, only("spacing"))


def test_rule_thresholds_are_configurable() -> None:
    candidate = [page(1, "性质1\n性质3")]
    assert not run_rules(candidate, only("numbering"))
    assert (
        len(
            run_rules(
                candidate,
                only("numbering"),
                {"numbering_min_events": 2},
            )
        )
        == 1
    )
    assert not run_rules(
        [page(1, "性质1"), page(2, "性质1")],
        only("numbering"),
        {"numbering_adjacent_min_events": 3},
    )


def test_known_decorative_logo_is_not_used_for_spacing_comparison():
    assert not run_rules([page(1, "1班", "100 作业帮")], only("spacing"))
