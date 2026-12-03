"""Run real dual-model Stage 6 acceptance with isolated local storage."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import Settings  # noqa: E402
from backend.llm.client import OpenAICompatibleClient  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.render_client import RenderClient  # noqa: E402
from scripts.acceptance_stage3 import (  # noqa: E402
    _bbox_for_mutation,
    _issue_matches,
    _overlap_ratio,
    _source_contains,
)
from scripts.model_bench import PPTX_NAME  # noqa: E402

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}
REVIEW_REQUEST = (
    "全面审核：检查错别字、标点与全半角、语病、知识性错误、公式与符号、"
    "数字与单位、图文一致性、题干/选项/答案/解析一致性、编号连续性、"
    "占位符残留。宁可多报，不可漏报；只要能指出原样文字并说明理由就报告，"
    "不允许因把握不大而省略。保留正常教学留白、答案横线和装饰文字的白名单；"
    "不要把 OCR 误识别当作课件错误。"
)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _frame_text(frame: ET.Element) -> str:
    return "\n".join(
        "".join(node.text or "" for node in paragraph.findall(".//a:t", NS))
        for paragraph in frame.findall("a:p", NS)
    )


def _replace_in_frame(frame: ET.Element, before: str, after: str) -> None:
    """Replace the first occurrence across runs while preserving run styles."""
    for paragraph in frame.findall("a:p", NS):
        nodes = paragraph.findall(".//a:t", NS)
        combined = "".join(node.text or "" for node in nodes)
        position = combined.find(before)
        if position < 0:
            continue
        end_position = position + len(before)
        offset = 0
        inserted = False
        for node in nodes:
            original = node.text or ""
            start, end = offset, offset + len(original)
            offset = end
            if end <= position or start >= end_position:
                continue
            replacement = original[: max(0, position - start)]
            if not inserted:
                replacement += after
                inserted = True
            replacement += original[max(0, end_position - start) :]
            node.text = replacement
        return
    raise ValueError("Mutation target was not found in its paragraph")


def mutate_pptx(source: Path, target: Path) -> dict[str, Any]:
    """Apply the five Stage 3 mutations using the standard library."""
    specifications = [
        (
            "single_page",
            "typo",
            8,
            "请判断下面两组不等式是否正确",
            "不等式",
            "不等试",
            "不等式",
            None,
            None,
        ),
        (
            "single_page",
            "knowledge_axis",
            8,
            "数轴上，右边的数比左边的大",
            "数轴上，右边的数比左边的大",
            "数轴上，左边的数比右边的大",
            "数轴关系",
            None,
            None,
        ),
        (
            "single_page",
            "punctuation",
            12,
            "不等式的两边都加（或减）一个数，不等号的方向不变",
            "，",
            "，，",
            "明确重复逗号",
            "一个数，",
            "一个数，，",
        ),
        (
            "single_page",
            "knowledge_direction",
            15,
            "不等号的方向改变",
            "不等号的方向改变",
            "不等号的方向不变",
            "方向结论",
            None,
            None,
        ),
        (
            "cross_page",
            "cross_page_number",
            8,
            "性质2",
            "性质2",
            "性质1",
            "跨页性质编号",
            None,
            None,
        ),
    ]
    with ZipFile(source) as archive:
        entries = {
            entry.filename: archive.read(entry) for entry in archive.infolist()
        }
        slide_names = sorted(
            (
                name
                for name in entries
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
            ),
            key=lambda name: int(re.search(r"(\d+)\.xml", name).group(1)),
        )
        visible = [
            (name, ET.fromstring(entries[name]))
            for name in slide_names
            if ET.fromstring(entries[name]).get("show") != "0"
        ]
        resolved = []
        for spec in specifications:
            page_index, marker = spec[2:4]
            name, slide = visible[page_index - 1]
            frames = slide.findall(".//p:txBody", NS) + slide.findall(
                ".//a:txBody", NS
            )
            matches = [
                frame for frame in frames if marker in _frame_text(frame)
            ]
            if not matches:
                raise ValueError(f"Missing Stage 3 mutation target: {spec[1]}")
            resolved.append((spec, name, slide, matches[0]))
        mutations = []
        for spec, name, slide, frame in resolved:
            scope, kind, index, _, before, after, label, old, new = spec
            _replace_in_frame(frame, old or before, new or after)
            mutations.append(
                {
                    "scope": scope,
                    "kind": kind,
                    "page_index": index,
                    "before": before,
                    "after": after,
                    "target": label,
                    "target_text": _frame_text(frame),
                }
            )
            entries[name] = ET.tostring(
                slide, encoding="utf-8", xml_declaration=True
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(target, "w") as output:
            for entry in archive.infolist():
                output.writestr(entry, entries[entry.filename])
    return {
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "mutated_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "mutations": mutations,
    }


def mutation_matches(mutation: dict[str, Any], issue: dict[str, Any]) -> bool:
    """Require a matching defect, rather than just matching quoted text."""
    if not _issue_matches(mutation, issue):
        return False
    explanation = "".join(
        str(issue.get(field) or "")
        for field in (
            "category",
            "problem",
            "reason",
            "suggestion",
            "evidence",
        )
    )
    kind = mutation["kind"]
    if kind == "knowledge_direction":
        return "负" in explanation and any(
            term in explanation for term in ("改变", "反向", "反转", "翻转")
        )
    if kind == "knowledge_axis":
        return any(
            term in explanation
            for term in ("错误", "应为", "应是", "大于", "小于")
        )
    if kind == "cross_page_number":
        return any(
            term in explanation
            for term in (
                "编号",
                "序号",
                "重复",
                "跳号",
                "顺序",
                "性质2",
                "性质 2",
            )
        )
    return True


def evaluate_mutations(
    metadata: dict[str, Any], pages: list[dict[str, Any]]
) -> dict[str, Any]:
    by_index = {int(page["index"]): page for page in pages}
    results = []
    matched_ids: set[str] = set()
    for mutation in metadata.get("mutations", []):
        page = by_index[int(mutation["page_index"])]
        target_box = _bbox_for_mutation(
            page, mutation["target_text"], mutation["after"]
        )
        candidates = [
            issue
            for issue in page["issues"]
            if mutation_matches(mutation, issue)
        ]
        matched_ids.update(str(issue["id"]) for issue in candidates)
        located = bool(target_box) and any(
            _overlap_ratio(box, target_box) >= 0.5
            for issue in candidates
            for box in issue.get("bbox") or []
            if isinstance(box, list) and len(box) == 4
        )
        results.append(
            {
                **mutation,
                "target_bbox": target_box,
                "recalled": bool(candidates),
                "location_hit": located,
                "matched_issues": candidates,
            }
        )
    single = [item for item in results if item["scope"] == "single_page"]
    recalled = sum(item["recalled"] for item in single)
    located = sum(item["location_hit"] for item in single)
    return {
        "planted_error_count": len(single),
        "recalled_errors": recalled,
        "located_errors": located,
        "recall_rate": recalled / len(single) if single else None,
        "location_hit_rate": located / recalled if recalled else 0.0,
        "location_hit_rate_all_planted": located / len(single)
        if single
        else None,
        "planted_errors": single,
        "cross_page_checks": [
            item for item in results if item["scope"] == "cross_page"
        ],
        "matched_issue_ids": sorted(matched_ids),
    }


def classify_noise(
    issue: dict[str, Any], page: dict[str, Any]
) -> tuple[str, str]:
    """Flag obvious invalid findings; leave other issues for human review."""
    original = str(issue.get("original_text") or "")
    explanation = str(issue.get("problem") or "") + str(
        issue.get("reason") or ""
    )
    if not original.strip():
        return "明显无效", "缺少 original_text，无法定位具体文字。"
    if re.fullmatch(r"[\s_＿—–－-]+", original) and any(
        term in explanation for term in ("缺失", "未填写", "未填", "缺少答案")
    ):
        return "明显无效", "把正常作答横线或教学留白当作缺失。"
    notes = (page.get("source_text") or {}).get("notes", "")
    if isinstance(notes, str) and original.strip() in notes:
        return "明显无效", "把默认无需报告的制作备注当作课件问题。"
    if _source_contains(original, page.get("source_text")):
        return "待人工复核", "被指文字可在源课件找到；文字存在不代表问题成立。"
    ocr = "\n".join(
        str(block.get("text") or "")
        for block in (page.get("ocr_result") or {}).get("blocks", [])
        if isinstance(block, dict)
    )
    compact = "".join(original.split())
    if compact and compact in "".join(ocr.split()):
        return "待对照图片", "仅 OCR 有对应文字，需要排除 OCR 误差。"
    return "待对照图片", "源文本和 OCR 没有原样文字，需要核对图片定位。"


@contextmanager
def instrument_models(output_dir: Path) -> Iterator[dict[str, Any]]:
    """Capture outputs and HTTP attempts without headers or credentials."""
    metrics: dict[str, Any] = {"logical_calls": [], "http_attempts": Counter()}
    original_ocr = OpenAICompatibleClient.ocr
    original_review = OpenAICompatibleClient.review
    original_chat = OpenAICompatibleClient._chat
    original_post = OpenAICompatibleClient._post
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "raw-model-outputs.jsonl").write_text("", encoding="utf-8")

    def append_raw(value: dict[str, Any]) -> None:
        with (output_dir / "raw-model-outputs.jsonl").open(
            "a", encoding="utf-8"
        ) as stream:
            stream.write(json.dumps(value, ensure_ascii=False) + "\n")

    async def timed_ocr(
        self: OpenAICompatibleClient,
        model: str,
        image_bytes: bytes,
        prompt: str,
        bbox_format: str,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        succeeded = False
        try:
            result = await original_ocr(
                self, model, image_bytes, prompt, bbox_format
            )
            succeeded = True
            return result
        finally:
            metrics["logical_calls"].append(
                {
                    "step": "ocr",
                    "model": model,
                    "ok": succeeded,
                    "elapsed_s": round(time.perf_counter() - started, 3),
                }
            )

    async def timed_review(
        self: OpenAICompatibleClient,
        model: str,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes | None,
    ) -> dict[str, Any]:
        match = re.search(r"页码：(\d+)/", user_prompt)
        started = time.perf_counter()
        succeeded = False
        try:
            result = await original_review(
                self, model, system_prompt, user_prompt, image_bytes
            )
            succeeded = True
            return result
        finally:
            metrics["logical_calls"].append(
                {
                    "step": "review",
                    "model": model,
                    "ok": succeeded,
                    "page_index": int(match.group(1)) if match else None,
                    "with_image": image_bytes is not None,
                    "elapsed_s": round(time.perf_counter() - started, 3),
                }
            )

    async def recorded_chat(
        self: OpenAICompatibleClient,
        model: str,
        messages: list[dict[str, Any]],
    ) -> Any:
        response = await original_chat(self, model, messages)
        append_raw(
            {
                "model": model,
                "response_text": response.text,
                "status_code": response.status_code,
                "retry_count": response.retry_count,
            }
        )
        return response

    async def counted_post(
        self: OpenAICompatibleClient,
        endpoint: str,
        payload: dict[str, Any],
    ) -> Any:
        metrics["http_attempts"][str(payload.get("model"))] += 1
        return await original_post(self, endpoint, payload)

    with (
        patch.object(OpenAICompatibleClient, "ocr", timed_ocr),
        patch.object(OpenAICompatibleClient, "review", timed_review),
        patch.object(OpenAICompatibleClient, "_chat", recorded_chat),
        patch.object(OpenAICompatibleClient, "_post", counted_post),
    ):
        yield metrics


def run_deck(
    settings: Settings,
    pptx: Path,
    output_dir: Path,
    timeout_s: float,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    data_dir = (output_dir / "data").resolve()
    settings = replace(
        settings,
        data_dir=data_dir,
        storage_provider="local",
        database_url=f"sqlite:///{data_dir / 'app.sqlite'}",
    )
    with (
        instrument_models(output_dir) as metrics,
        TestClient(create_app(settings)) as client,
    ):
        started = time.perf_counter()
        with pptx.open("rb") as stream:
            response = client.post(
                "/api/jobs",
                data={
                    "title": f"Stage 6 {output_dir.name}",
                    "ocr_model": settings.default_ocr_model,
                    "review_model": settings.default_review_model,
                    "prompt_text": REVIEW_REQUEST,
                    "urls": "[]",
                },
                files={
                    "files": (
                        pptx.name,
                        stream,
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    )
                },
            )
        if response.status_code != 200:
            raise RuntimeError(
                f"Stage 6 job submission failed ({response.status_code})"
            )
        job_id = response.json()["job_id"]
        deadline = time.monotonic() + timeout_s
        last_progress = time.monotonic()
        while time.monotonic() < deadline:
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in {"done", "partial", "failed"}:
                break
            if time.monotonic() - last_progress >= 30:
                reviewed = sum(
                    item["step"] == "review"
                    for item in metrics["logical_calls"]
                )
                print(
                    f"{output_dir.name}: {reviewed} review calls completed",
                    flush=True,
                )
                last_progress = time.monotonic()
            time.sleep(1)
        else:
            raise RuntimeError("Stage 6 acceptance timed out")
        elapsed = time.perf_counter() - started
        courseware = job["coursewares"][0]
        listing = client.get(
            f"/api/coursewares/{courseware['id']}/pages"
        ).json()["items"]
        pages = [
            client.get(f"/api/pages/{item['id']}").json() for item in listing
        ]
        _write_json(output_dir / "pages.json", pages)
        _write_json(output_dir / "job.json", job)
    issues = [
        {**issue, "page_index": page["index"]}
        for page in pages
        for issue in page["issues"]
    ]
    evaluation = evaluate_mutations(metadata, pages) if metadata else {}
    matched = set(evaluation.get("matched_issue_ids", []))
    noise = []
    by_index = {page["index"]: page for page in pages}
    model_failures = [
        item for item in metrics["logical_calls"] if not item["ok"]
    ]
    review_coverage = {
        name: sorted(
            {
                item["page_index"]
                for item in metrics["logical_calls"]
                if item["step"] == "review"
                and item["model"] == name
                and item["ok"]
            }
        )
        for name in (
            settings.default_review_model,
            settings.second_review_model,
        )
    }
    for issue in issues:
        if issue["id"] in matched:
            continue
        classification, reason = classify_noise(
            issue, by_index[issue["page_index"]]
        )
        noise.append(
            {
                **issue,
                "classification": classification,
                "classification_reason": reason,
            }
        )
    summary = {
        "job_id": job_id,
        "job_status": job["status"],
        "courseware_status": courseware["status"],
        "pptx": str(pptx),
        "pptx_sha256": hashlib.sha256(pptx.read_bytes()).hexdigest(),
        "ocr_model": settings.default_ocr_model,
        "review_models": [
            settings.default_review_model,
            settings.second_review_model,
        ],
        "page_count": len(pages),
        "total_issue_count": len(issues),
        "category_distribution": dict(
            Counter(issue["category"] for issue in issues)
        ),
        "source_distribution": dict(
            Counter(
                str(source)
                for issue in issues
                for source in issue.get("sources", [])
            )
        ),
        "dual_model_issue_count": sum(
            len(
                [
                    source
                    for source in issue.get("sources", [])
                    if source != "rule"
                ]
            )
            >= 2
            for issue in issues
        ),
        "obviously_invalid_count": sum(
            item["classification"] == "明显无效" for item in noise
        ),
        "unmatched_issue_count": len(noise),
        "unmatched_issues": noise,
        "total_elapsed_s": round(elapsed, 2),
        "logical_call_counts": dict(
            Counter(
                f"{item['step']}:{item['model']}"
                for item in metrics["logical_calls"]
            )
        ),
        "http_attempt_counts": dict(metrics["http_attempts"]),
        "successful_review_pages": review_coverage,
        "dual_review_complete": all(
            len(indexes) == len(pages) for indexes in review_coverage.values()
        ),
        "model_failures": model_failures,
        "timings": metrics["logical_calls"],
        "failed_pages": [
            page["index"] for page in pages if page["status"] != "done"
        ],
        "issues": issues,
        **evaluation,
    }
    _write_json(output_dir / "summary.json", summary)
    return summary


def write_report(
    output_dir: Path,
    original: dict[str, Any],
    mutated: dict[str, Any],
    baseline_path: Path,
) -> None:
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    manual_path = output_dir / "manual-review.json"
    manual = (
        json.loads(manual_path.read_text(encoding="utf-8"))
        if manual_path.exists()
        else {}
    )

    def with_manual_counts(
        name: str, summary: dict[str, Any]
    ) -> dict[str, Any]:
        reviewed = manual.get(name, {})
        if reviewed.get("job_id") != summary.get("job_id"):
            return summary
        return {
            **summary,
            "obviously_invalid_count": reviewed[
                "confirmed_false_positive_lower_bound"
            ],
            "pending_review_count": reviewed["pending_review_count"],
        }

    historical_invalid = sum(
        item.get("classification") in {"OCR 误差引起", "模型凭空产生"}
        for item in baseline.get("unmatched_issues", [])
    )
    baseline_for_table = {
        **baseline,
        "total_issue_count": sum(
            page["issue_count"] for page in baseline["pages"]
        ),
        "obviously_invalid_count": historical_invalid,
    }

    def row(name: str, summary: dict[str, Any]) -> str:
        planted = summary.get("planted_error_count")
        recalled = summary.get("recalled_errors", 0)
        located = summary.get("located_errors", 0)
        checks = summary.get("cross_page_checks", [])
        cross_hits = sum(item["recalled"] for item in checks)
        invalid = summary["obviously_invalid_count"]
        pending = summary.get(
            "pending_review_count", summary["unmatched_issue_count"] - invalid
        )
        values = [
            name,
            f"{recalled}/{planted}" if planted else "—",
            f"{located}/{recalled}" if planted else "—",
            f"{cross_hits}/{len(checks)}" if checks else "—",
            f"{invalid} / {pending}",
            str(summary["total_issue_count"]),
            str(summary["total_elapsed_s"]),
        ]
        return "| " + " | ".join(values) + " |"

    lines = [
        "# 阶段 6：真实模型验收",
        "",
        (
            f"主模型：{mutated['review_models'][0]}；"
            f"第二模型：{mutated['review_models'][1]}。"
        ),
        (
            "定稿和植错课件均完整运行，不复用 OCR 或模型结果；"
            "请求失败的重试单独计数。"
        ),
        "",
        (
            "| 数据集 | 单页植错召回 | 定位命中/已召回 | 跨页编号召回 | "
            "确认误报下界 / 其他待复核 | 总问题数 | 耗时（秒） |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- |",
        row("阶段 3 植错", baseline_for_table),
        row("阶段 6 定稿", with_manual_counts("original", original)),
        row("阶段 6 植错", with_manual_counts("mutated", mutated)),
        "",
        "“其他待复核”包括真实问题与误报；未匹配植错不等于误报，定稿也不直接视为零问题。",
        (
            "误报数量为逐页对照后可确认的下界，人工判定见 "
            "`manual-review.json`（若存在且 job_id 匹配）。"
            "自动分类保留于各数据集 `summary.json`，所有问题照常显示。"
        ),
        (
            f"历史基线：`{baseline_path.relative_to(ROOT)}`；"
            "其 OCR/模型可能有随机波动。"
        ),
        "",
        "## 定稿类别分布",
        "",
    ]
    lines.extend(
        f"- {name}：{count}"
        for name, count in original["category_distribution"].items()
    )
    lines += ["", "## 植错结果", ""]
    for item in mutated["planted_errors"] + mutated["cross_page_checks"]:
        lines.append(
            f"- 第 {item['page_index']} 页 {item['kind']}："
            f"召回={'是' if item['recalled'] else '否'}，"
            f"定位={'命中' if item['location_hit'] else '未命中'}。"
        )
    lines += ["", "## 请求数量与产物", ""]
    for name, summary in (("定稿", original), ("植错", mutated)):
        logical = json.dumps(
            summary["logical_call_counts"], ensure_ascii=False
        )
        attempts = json.dumps(
            summary["http_attempt_counts"], ensure_ascii=False
        )
        lines.append(
            f"- {name}：逻辑调用 {logical}；HTTP 尝试 {attempts}；"
            f"失败页 {summary['failed_pages']}。"
        )
    lines += [
        (
            "- `original/` 与 `mutated/` 各保留 `summary.json`、`pages.json`、"
            "`job.json`、原始模型输出 `raw-model-outputs.jsonl`、"
            "SQLite 与图片。"
        ),
        (
            "- 本地 ZIP/XML 植错与阶段 3 的五个目标一致，"
            "保留文字 run 格式，无新增依赖。"
        ),
        "",
    ]
    (output_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    _write_json(
        output_dir / "comparison.json",
        {
            "stage3_baseline": str(baseline_path),
            "stage3": baseline,
            "stage6_original": original,
            "stage6_mutated": mutated,
            "manual_review": manual,
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir", type=Path, default=ROOT / "test-output" / "stage6"
    )
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument(
        "--baseline",
        type=Path,
        default=ROOT / "test-output" / "stage3-acceptance" / "summary.json",
    )
    args = parser.parse_args()
    settings = Settings.from_env()
    if not settings.llm_base_url or not settings.llm_api_key:
        raise SystemExit("Real-model credentials are not configured")
    if settings.default_review_model.startswith(
        "fake-"
    ) or settings.default_ocr_model.startswith("fake-"):
        raise SystemExit("Stage 6 requires real OCR and review models")
    if settings.default_review_model == settings.second_review_model:
        raise SystemExit("Stage 6 requires two different review models")
    settings = replace(
        settings, second_review_enabled=True, review_with_image=True
    )
    if not asyncio.run(RenderClient(settings).health()):
        raise SystemExit("Configured renderer is unavailable")
    source = ROOT / "example" / PPTX_NAME
    args.output_dir.mkdir(parents=True, exist_ok=True)
    target = args.output_dir / "stage6-mutated.pptx"
    metadata = mutate_pptx(source, target)
    _write_json(args.output_dir / "mutation-metadata.json", metadata)
    original = run_deck(
        settings, source, args.output_dir / "original", args.timeout
    )
    print(
        f"Original complete: {original['total_issue_count']} issues",
        flush=True,
    )
    mutated = run_deck(
        settings, target, args.output_dir / "mutated", args.timeout, metadata
    )
    write_report(args.output_dir, original, mutated, args.baseline)
    print(
        f"Mutated recall: {mutated['recalled_errors']}/"
        f"{mutated['planted_error_count']}"
    )
    print(f"Report: {args.output_dir / 'report.md'}")
    if any(
        summary["failed_pages"] or not summary["dual_review_complete"]
        for summary in (original, mutated)
    ):
        raise SystemExit("Acceptance incomplete: page/model coverage failed")


if __name__ == "__main__":
    main()
