"""Keep acceptance scoring specific to planted defects."""

from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from scripts.acceptance_stage6 import (
    NS,
    _frame_text,
    _replace_in_frame,
    classify_noise,
    evaluate_mutations,
    mutate_pptx,
    mutation_matches,
)


def test_mutation_preserves_runs_and_changes_only_first_match() -> None:
    frame = ET.fromstring(
        f'<p:txBody xmlns:p="{NS["p"]}" xmlns:a="{NS["a"]}">'
        '<a:p><a:r><a:rPr b="1"/><a:t>不等</a:t></a:r>'
        '<a:r><a:rPr i="1"/><a:t>式与不等式</a:t></a:r></a:p>'
        "</p:txBody>"
    )
    _replace_in_frame(frame, "不等式", "不等试")
    assert _frame_text(frame) == "不等试与不等式"
    properties = frame.findall(".//a:rPr", NS)
    assert properties[0].get("b") == "1"
    assert properties[1].get("i") == "1"


def test_all_five_stage3_mutations_are_applied_without_dependencies(
    tmp_path: Path,
) -> None:
    texts = {
        8: [
            "请判断下面两组不等式是否正确",
            "数轴上，右边的数比左边的大",
            "数轴上，右边的数比左边的大",
            "不等式的基本性质2",
        ],
        12: ["不等式的两边都加（或减）一个数，不等号的方向不变"],
        15: ["不等式的两边都乘一个负数，不等号的方向改变"],
    }
    source, target = tmp_path / "source.pptx", tmp_path / "mutated.pptx"
    with ZipFile(source, "w") as archive:
        archive.writestr("unchanged.bin", b"keep original assets")
        for index in range(1, 18):
            slide = ET.Element(f"{{{NS['p']}}}sld")
            for text in texts.get(index, [f"第{index}页"]):
                frame = ET.SubElement(slide, f"{{{NS['p']}}}txBody")
                paragraph = ET.SubElement(frame, f"{{{NS['a']}}}p")
                run = ET.SubElement(paragraph, f"{{{NS['a']}}}r")
                ET.SubElement(run, f"{{{NS['a']}}}t").text = text
            archive.writestr(
                f"ppt/slides/slide{index}.xml", ET.tostring(slide)
            )
    metadata = mutate_pptx(source, target)
    assert len(metadata["mutations"]) == 5
    assert {item["kind"] for item in metadata["mutations"]} == {
        "typo",
        "knowledge_axis",
        "punctuation",
        "knowledge_direction",
        "cross_page_number",
    }
    assert metadata["source_sha256"] != metadata["mutated_sha256"]
    with ZipFile(target) as archive:
        assert archive.read("unchanged.bin") == b"keep original assets"
        slide8 = ET.fromstring(archive.read("ppt/slides/slide8.xml"))
        frames = [
            _frame_text(frame) for frame in slide8.findall(".//p:txBody", NS)
        ]
        assert "请判断下面两组不等试是否正确" in frames
        assert frames.count("数轴上，左边的数比右边的大") == 1
        assert frames.count("数轴上，右边的数比左边的大") == 1
        assert "不等式的基本性质1" in frames


def test_number_and_direction_recall_require_reporting_the_actual_defect() -> (
    None
):
    number = {"kind": "cross_page_number", "before": "性质2", "after": "性质1"}
    harmless = {
        "original_text": "不等式性质1",
        "category": "格式",
        "problem": "文字字体大小不一致。",
    }
    assert not mutation_matches(number, harmless)
    assert mutation_matches(
        number,
        {
            **harmless,
            "problem": "与前页编号重复，应为性质2。",
        },
    )
    direction = {
        "kind": "knowledge_direction",
        "before": "不等号的方向改变",
        "after": "不等号的方向不变",
    }
    assert not mutation_matches(
        direction,
        {
            "original_text": "不等号的方向不变",
            "problem": "标点应改变。",
        },
    )
    assert mutation_matches(
        direction,
        {
            "original_text": "不等号的方向不变",
            "problem": "乘负数后不等号方向应改变。",
        },
    )


def test_recall_and_localization_are_scored_separately() -> None:
    mutation = {
        "kind": "typo",
        "scope": "single_page",
        "page_index": 8,
        "before": "不等式",
        "after": "不等试",
        "target": "不等式",
        "target_text": "请判断不等试是否正确",
    }
    issue = {
        "id": "reported",
        "original_text": "不等试",
        "category": "错别字",
        "problem": "应为不等式",
        "bbox": [[500, 500, 600, 600]],
    }
    page = {
        "index": 8,
        "issues": [issue],
        "source_text": {
            "blocks": [
                {
                    "text": mutation["target_text"],
                    "bbox": [10, 10, 100, 100],
                }
            ]
        },
    }
    result = evaluate_mutations({"mutations": [mutation]}, [page])
    assert result["recall_rate"] == 1
    assert result["location_hit_rate"] == 0
    assert result["location_hit_rate_all_planted"] == 0
    issue["bbox"] = [[10, 10, 100, 100]]
    assert (
        evaluate_mutations({"mutations": [mutation]}, [page])[
            "location_hit_rate"
        ]
        == 1
    )


def test_unmatched_grounded_issue_is_not_automatically_a_false_positive() -> (
    None
):
    issue = {"original_text": "不等式", "problem": "概念有误"}
    page = {"source_text": {"blocks": [{"text": "不等式的性质"}]}}
    assert classify_noise(issue, page)[0] == "待人工复核"
    assert (
        classify_noise(
            {
                "original_text": "________",
                "problem": "此处缺少答案",
            },
            page,
        )[0]
        == "明显无效"
    )
    assert (
        classify_noise(
            {
                "original_text": "未提取公式",
                "problem": "公式错误",
            },
            page,
        )[0]
        == "待对照图片"
    )
