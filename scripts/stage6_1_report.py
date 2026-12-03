"""Build the Stage 6.1 comparison report from acceptance and review data."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.pipeline.categories import CATEGORY_ENUM  # noqa: E402


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _drops(pages: list[dict[str, Any]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for page in pages:
        drops = (page.get("review_raw") or {}).get("filter_drops") or {}
        counts.update({name: int(value) for name, value in drops.items()})
    return dict(counts)


def build_report(
    stage6_original: dict[str, Any],
    stage6_mutated: dict[str, Any],
    stage61_original: dict[str, Any],
    stage61_mutated: dict[str, Any],
    stage6_manual: dict[str, Any],
    stage61_manual: dict[str, Any],
    original_drops: dict[str, int],
    mutated_drops: dict[str, int],
) -> str:
    old_original = stage6_manual.get("original", {})
    old_mutated = stage6_manual.get("mutated", {})
    reviewed = stage61_manual.get("original", {})
    review_matches = reviewed.get("job_id") == stage61_original.get("job_id")
    issues = {
        (int(issue["page_index"]), int(issue["seq"])): issue
        for issue in stage61_original.get("issues", [])
    }

    def issue_label(row: dict[str, Any]) -> str:
        position = (int(row["page_index"]), int(row["seq"]))
        issue = issues.get(position, {})
        original = str(issue.get("original_text") or "").replace("\n", "\\n")
        category = issue.get("category", "未知类别")
        return (
            f"第 {position[0]} 页 #{position[1]} {category}「{original}」："
            f"{row.get('reason', '')}"
        )

    def recall(summary: dict[str, Any]) -> str:
        return f"{summary.get('recalled_errors', 0)}/{summary.get('planted_error_count', 0)}"

    def location(summary: dict[str, Any]) -> str:
        return f"{summary.get('located_errors', 0)}/{summary.get('recalled_errors', 0)}"

    def cross(summary: dict[str, Any]) -> str:
        checks = summary.get("cross_page_checks", [])
        hits = sum(bool(item.get("recalled")) for item in checks)
        return f"{hits}/{len(checks)}"

    current_fp = (
        reviewed.get("confirmed_false_positive_lower_bound", "—")
        if review_matches
        else "job_id 不匹配"
    )
    lines = [
        "# 阶段 6.1：降噪验收",
        "",
        "本轮定稿及植错课件均重新执行 OCR 与双模型审核，未复用阶段 6 结果。",
        "",
        "| 数据集 | 阶段 6 问题数 | 阶段 6.1 问题数 | 阶段 6 误报下界 | 阶段 6.1 误报下界 | 单页召回 | 定位 | 跨页召回 | 耗时（秒） |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        (
            f"| 定稿 | {stage6_original['total_issue_count']} | "
            f"{stage61_original['total_issue_count']} | "
            f"{old_original.get('confirmed_false_positive_lower_bound', '—')} | "
            f"{current_fp} | — | — | — | "
            f"{stage6_original['total_elapsed_s']:.2f} / "
            f"{stage61_original['total_elapsed_s']:.2f} |"
        ),
        (
            f"| 植错 | {stage6_mutated['total_issue_count']} | "
            f"{stage61_mutated['total_issue_count']} | "
            f"{old_mutated.get('confirmed_false_positive_lower_bound', '—')} | "
            f"未人工复核 | {recall(stage6_mutated)} / {recall(stage61_mutated)} | "
            f"{location(stage6_mutated)} / {location(stage61_mutated)} | "
            f"{cross(stage6_mutated)} / {cross(stage61_mutated)} | "
            f"{stage6_mutated['total_elapsed_s']:.2f} / "
            f"{stage61_mutated['total_elapsed_s']:.2f} |"
        ),
        "",
        (
            f"阶段 6.1 定稿人工核对：{reviewed.get('confirmed_false_positive_lower_bound', '—')} "
            f"确认误报，{reviewed.get('pending_review_count', '—')} 待复核，"
            f"{reviewed.get('retained_issue_count', '—')} 保留卡片。"
            if review_matches
            else "阶段 6.1 人工复核 job_id 与本轮定稿不匹配。"
        ),
        "植错集双模型均覆盖 17/17 页；本轮植错集尚未逐条人工复核。",
        "",
        "## 源文过滤计数",
        "",
        f"- 定稿：{json.dumps(original_drops, ensure_ascii=False, sort_keys=True)}",
        f"- 植错：{json.dumps(mutated_drops, ensure_ascii=False, sort_keys=True)}",
        "- 新规则键：recognition_artifact、text_not_in_source。",
        "",
        "## 固定类别",
        "",
        "、".join(CATEGORY_ENUM) + "。",
        "",
        "## 确认误报",
        "",
    ]
    lines.extend(
        f"- {issue_label(row)}（{row.get('cause', '未分类')}）"
        for row in reviewed.get("false_positives", [])
    )
    lines += ["", "## 待复核", ""]
    lines.extend(f"- {issue_label(row)}" for row in reviewed.get("pending", []))
    lines += ["", "## 保留问题", ""]
    lines.extend(f"- {issue_label(row)}" for row in reviewed.get("retained", []))
    lines += [
        "",
        "## 约束结果",
        "",
        (
            f"定稿为 {stage61_original['total_issue_count']} 条，未达到 15 条以内；"
            f"单页植错 {recall(stage61_mutated)}、定位 {location(stage61_mutated)}，"
            f"跨页编号 {cross(stage61_mutated)}。"
        ),
        (
            "跨页植错页只有两个同前缀可见编号，低于规则要求的三个，因此跨页召回目标"
            "与编号阈值约束不能同时满足。本轮未降低阈值。"
        ),
        (
            "源文本过滤只排除机械性无效条目；MathType 警告页按要求关闭，"
            "语义判断与待复核问题继续保留。"
        ),
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage6-dir", type=Path, default=ROOT / "test-output" / "stage6"
    )
    parser.add_argument(
        "--stage61-dir", type=Path, default=ROOT / "test-output" / "stage6-1"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    old, current = args.stage6_dir, args.stage61_dir
    report = build_report(
        _read(old / "original" / "summary.json"),
        _read(old / "mutated" / "summary.json"),
        _read(current / "original" / "summary.json"),
        _read(current / "mutated" / "summary.json"),
        _read(old / "manual-review.json"),
        _read(current / "manual-review.json"),
        _drops(_read(current / "original" / "pages.json")),
        _drops(_read(current / "mutated" / "pages.json")),
    )
    output = args.output or current / "report.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
