"""Run the Stage 3 real-model acceptance against the example PPTX."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import Settings  # noqa: E402
from backend.llm.client import OpenAICompatibleClient  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.pipeline.logic import mask_image_bytes, normalize_text  # noqa: E402
from scripts.model_bench import PPTX_NAME  # noqa: E402
from scripts.stage3_renderer import WIN_RUN, WindowsRenderer  # noqa: E402

MUTATION_CODE = r"""import json, sys
from pptx import Presentation

source, target = sys.argv[1:3]
presentation = Presentation(source)
slides = [slide for slide in presentation.slides if slide._element.get("show") != "0"]

def frames(page_index):
    result = []
    for shape in slides[page_index - 1].shapes:
        if shape.has_text_frame and shape.text_frame.text.strip():
            result.append(shape.text_frame)
        if shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    if cell.text_frame.text.strip():
                        result.append(cell.text_frame)
    return result

def replace_first(frame, old, new):
    for paragraph in frame.paragraphs:
        runs = paragraph.runs
        combined = "".join(run.text for run in runs)
        position = combined.find(old)
        if position < 0:
            continue
        end_position = position + len(old)
        offset = 0
        inserted = False
        replacements = []
        for run in runs:
            original = run.text
            run_start = offset
            run_end = run_start + len(original)
            offset = run_end
            if run_end <= position or run_start >= end_position:
                continue
            before_length = max(0, position - run_start)
            after_start = max(0, end_position - run_start)
            replacement = original[:before_length]
            if not inserted:
                replacement += new
                inserted = True
            replacement += original[after_start:]
            replacements.append((run, replacement))
        for run, replacement in replacements:
            run.text = replacement
        return inserted and bool(replacements)
    return False

def require_frame(page_index, marker, label):
    matches = [frame for frame in frames(page_index) if marker in frame.text]
    if not matches:
        raise ValueError("missing target: " + label)
    return matches[0]

# Resolve every target before changing the deck. Missing text fails the run.
typo_frame = require_frame(8, "请判断下面两组不等式是否正确", "page8_typo")
axis_phrase = "数轴上，右边的数比左边的大"
axis_matches = [frame for frame in frames(8) if axis_phrase in frame.text]
if sum(frame.text.count(axis_phrase) for frame in axis_matches) != 2:
    raise ValueError("missing or changed target: page8_axis_text")
punctuation_frame = require_frame(
    12,
    "不等式的两边都加（或减）一个数，不等号的方向不变",
    "page12_punctuation",
)
if "一个数，不等号" not in punctuation_frame.text:
    raise ValueError("missing target: page12_comma")
cross_page_frame = require_frame(8, "性质2", "page8_cross_page_title")
direction_frame = require_frame(15, "不等号的方向改变", "page15_direction")

mutations = []
def apply(
    scope,
    kind,
    page_index,
    frame,
    before,
    after,
    target,
    replace_before=None,
    replace_after=None,
):
    old = replace_before if replace_before is not None else before
    new = replace_after if replace_after is not None else after
    if not replace_first(frame, old, new):
        raise ValueError("mutation failed: " + kind)
    mutations.append({
        "scope": scope,
        "kind": kind,
        "page_index": page_index,
        "before": before,
        "after": after,
        "target": target,
        "target_text": frame.text,
    })

apply("single_page", "typo", 8, typo_frame, "不等式", "不等试", "不等式")
axis_frame = axis_matches[0]
apply("single_page", "knowledge_axis", 8, axis_frame,
      axis_phrase, "数轴上，左边的数比右边的大", "数轴关系")
apply("single_page", "punctuation", 12, punctuation_frame,
      "，", "，，", "明确重复逗号", "一个数，", "一个数，，")
apply("single_page", "knowledge_direction", 15, direction_frame,
      "不等号的方向改变", "不等号的方向不变", "方向结论")
apply("cross_page", "cross_page_number", 8, cross_page_frame,
      "性质2", "性质1", "跨页性质编号")

presentation.save(target)
print(json.dumps({"mutations": mutations}, ensure_ascii=False))
"""


def _remote_mutate(
    renderer: WindowsRenderer, run_id: str, output_dir: Path
) -> tuple[Path, dict[str, Any], str]:
    remote_source = f"D:/kj-render/examples/{PPTX_NAME}"
    remote_target = f"D:/kj-render/app/stage3-mutated-{run_id}.pptx"
    remote_script = f"D:/kj-render/app/stage3-mutate-{run_id}.py"
    encoded = base64.b64encode(MUTATION_CODE.encode("utf-8")).decode("ascii")
    command = (
        f"$scriptPath='{remote_script}'; "
        f"[IO.File]::WriteAllBytes($scriptPath,"
        f"[Convert]::FromBase64String('{encoded}')); "
        f"& 'D:/kj-render/venv/Scripts/python.exe' $scriptPath "
        f"'{remote_source}' '{remote_target}'; "
        "$pythonExit=$LASTEXITCODE; "
        "Remove-Item $scriptPath -ErrorAction SilentlyContinue; "
        "Write-Output ('python_exit=' + $pythonExit)"
    )
    remote_result = subprocess.run(
        [str(WIN_RUN), "exec", command],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    output = remote_result.stdout.strip()
    if remote_result.returncode:
        combined = remote_result.stdout + "\n" + remote_result.stderr
        error_types = re.findall(r"\b([A-Za-z]+Error|SystemExit):", combined)
        error_type = error_types[-1] if error_types else "remote_command"
        raise RuntimeError(
            f"PPTX mutation command failed ({remote_result.returncode}, {error_type})"
        )
    metadata = None
    for line in reversed(output.splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "mutations" in value:
            metadata = value
            break
        if isinstance(value, dict) and "error" in value:
            raise RuntimeError(f"PPTX mutation failed: {value['error']}")
    if metadata is None:
        result_code = next(
            (
                line.split("=", 1)[1]
                for line in output.splitlines()
                if line.startswith("python_exit=")
            ),
            "unknown",
        )
        raise RuntimeError(f"Python-pptx mutation exited with code {result_code}")

    result = subprocess.run(
        [str(WIN_RUN), "fetch", f"stage3-mutated-{run_id}.pptx", str(output_dir)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("Unable to fetch the mutated PPTX")
    local_path = output_dir / f"stage3-mutated-{run_id}.pptx"
    renderer._exec(
        f"Remove-Item '{remote_target}' -ErrorAction SilentlyContinue; "
        "Write-Output 'mutated-file-cleaned'"
    )
    return local_path, metadata, remote_target


def _render_mutated(
    renderer: WindowsRenderer, settings: Settings, pptx_path: Path
) -> list[dict[str, Any]]:
    try:
        with pptx_path.open("rb") as stream:
            response = httpx.post(
                f"{renderer.base_url}/render/pptx",
                headers={"Authorization": f"Bearer {renderer.token}"},
                files={"file": (pptx_path.name, stream, "application/octet-stream")},
                timeout=settings.render_timeout_s,
                trust_env=False,
            )
        response.raise_for_status()
        pages = response.json().get("pages")
    except (httpx.HTTPError, ValueError):
        raise RuntimeError("Mutated PPTX pre-render failed") from None
    if not isinstance(pages, list):
        raise RuntimeError("Renderer returned no page list")
    return pages


def _bbox_for_mutation(
    page: dict[str, Any], target_text: str, after: str
) -> list[int] | None:
    source = page.get("source_text")
    blocks = source.get("blocks", []) if isinstance(source, dict) else []
    target_norm = normalize_text(target_text)
    matches = []
    for block in blocks:
        text = str(block.get("text", ""))
        normalized = normalize_text(text)
        if (
            target_norm and (target_norm in normalized or normalized in target_norm)
        ) or after in text:
            bbox = block.get("bbox")
            if isinstance(bbox, list) and len(bbox) == 4:
                matches.append(bbox)
    return (
        max(matches, key=lambda box: (box[2] - box[0]) * (box[3] - box[1]))
        if matches
        else None
    )


def _issue_matches(mutation: dict[str, Any], issue: dict[str, Any]) -> bool:
    original = str(issue.get("original_text", ""))
    problem = str(issue.get("problem", ""))
    suggestion = str(issue.get("suggestion", ""))
    after = str(mutation["after"])
    before = str(mutation["before"])
    evidence = str(issue.get("category", "")) + problem
    if mutation["kind"] == "typo":
        return (
            after in original
            and (before in suggestion or before in problem)
            and any(term in evidence for term in ("错别字", "错字", "用词错误"))
        )
    if mutation["kind"] == "punctuation":
        return after in original and any(
            term in evidence
            for term in ("标点", "句号", "逗号", "顿号", "引号", "全角", "半角")
        )
    if mutation["kind"] in {"knowledge_axis", "knowledge_direction"}:
        return normalize_text(after) in normalize_text(original) or (
            normalize_text(after) in normalize_text(problem)
            and any(term in evidence for term in ("知识", "数学", "错误", "不等号"))
        )
    if mutation["kind"] == "cross_page_number":
        return normalize_text(after) in normalize_text(original) or (
            normalize_text(after) in normalize_text(problem)
            and normalize_text(before) in normalize_text(original)
        )
    return False


def _source_contains(original: str, source_text: dict[str, Any] | None) -> bool:
    if not original or not isinstance(source_text, dict):
        return False
    texts = []
    blocks = source_text.get("blocks", [])
    if isinstance(blocks, list):
        texts.extend(
            str(block.get("text", "")) for block in blocks if isinstance(block, dict)
        )
    for key in ("notes", "source_notes"):
        if isinstance(source_text.get(key), str):
            texts.append(source_text[key])
    combined_text = "\n".join(texts)
    compact_original = "".join(original.split()).casefold()
    compact_combined = "".join(combined_text.split()).casefold()
    if compact_original and compact_original in compact_combined:
        return True
    normalized = normalize_text(original)
    combined = normalize_text(combined_text)
    return bool(normalized and normalized in combined)


def _classify_unmatched(
    issue: dict[str, Any],
    source_text: dict[str, Any] | None,
    ocr_result: dict[str, Any] | None,
) -> tuple[str, str]:
    original = str(issue.get("original_text", ""))
    problem = str(issue.get("problem", ""))
    reason = str(issue.get("reason", ""))
    evidence = (problem + reason).casefold()
    if any(
        term in evidence
        for term in ("ocr", "识别误差", "误识别", "转写错误", "图像转写")
    ):
        return "OCR 误差引起", "问题说明明确提及 OCR 或文字识别误差。"
    if re.search(r"\\[A-Za-z]+", original) and not _source_contains(
        original, source_text
    ):
        return "OCR 误差引起", "原文包含源文本中不存在的公式转写命令。"
    if re.search(r"[≥≤<>∉∈≠±×÷=]", original) and not _source_contains(
        original, source_text
    ):
        return (
            "OCR 误差引起",
            "被指内容含公式符号且源文本没有对应文字，不能只凭 OCR 符号转写判错。",
        )
    source_match = _source_contains(original, source_text)
    ocr_text = "\n".join(
        str(block.get("text", ""))
        for block in (ocr_result or {}).get("blocks", [])
        if isinstance(block, dict)
    )
    compact_original = "".join(original.split()).casefold()
    compact_ocr = "".join(ocr_text.split()).casefold()
    ocr_match = bool(
        (compact_original and compact_original in compact_ocr)
        or (
            normalize_text(original)
            and normalize_text(original) in normalize_text(ocr_text)
        )
    )
    if not source_match and not ocr_match:
        return "模型凭空产生", "被指文字在课件源文本和 OCR 文本中都找不到。"
    return "有道理的真问题", "被指文字可在课件源文本或 OCR 文本中找到，需人工确认。"


def _overlap_ratio(issue_box: list[Any], target_box: list[Any]) -> float:
    x0 = max(float(issue_box[0]), float(target_box[0]))
    y0 = max(float(issue_box[1]), float(target_box[1]))
    x1 = min(float(issue_box[2]), float(target_box[2]))
    y1 = min(float(issue_box[3]), float(target_box[3]))
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    area = max(1.0, (issue_box[2] - issue_box[0]) * (issue_box[3] - issue_box[1]))
    return intersection / area


def _instrument_client(
    pages: list[dict[str, Any]],
    settings: Settings,
    timings: dict[int, dict[str, float]],
) -> None:
    image_indexes: dict[str, int] = {}
    for page in pages:
        raw = base64.b64decode(page["png_base64"], validate=True)
        for model in settings.llm_models:
            if model.get("role") in {"ocr", "both"}:
                prepared = mask_image_bytes(raw, model, settings.brand_mask_regions)
                image_indexes[hashlib.sha256(prepared).hexdigest()] = int(page["index"])

    original_ocr = OpenAICompatibleClient.ocr
    original_review = OpenAICompatibleClient.review

    async def timed_ocr(self, model, image_bytes, prompt, bbox_format):
        page_index = image_indexes.get(hashlib.sha256(image_bytes).hexdigest())
        started = time.perf_counter()
        try:
            return await original_ocr(self, model, image_bytes, prompt, bbox_format)
        finally:
            if page_index:
                timings.setdefault(page_index, {})["ocr_s"] = (
                    time.perf_counter() - started
                )

    async def timed_review(self, model, system_prompt, user_prompt, image_bytes):
        match = re.search(r"页码：(\d+)/", user_prompt)
        page_index = int(match.group(1)) if match else None
        started = time.perf_counter()
        try:
            return await original_review(
                self, model, system_prompt, user_prompt, image_bytes
            )
        finally:
            if page_index:
                values = timings.setdefault(page_index, {})
                values["review_s"] = values.get("review_s", 0.0) + (
                    time.perf_counter() - started
                )

    OpenAICompatibleClient.ocr = timed_ocr
    OpenAICompatibleClient.review = timed_review


def run_acceptance(
    output_dir: Path,
    timeout_s: float,
    review_model_override: str | None = None,
    mutated_file: Path | None = None,
    mutation_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base_settings = Settings.from_env()
    if not base_settings.llm_base_url or not base_settings.llm_api_key:
        raise RuntimeError("LLM_BASE_URL and LLM_API_KEY must be configured")
    if not base_settings.llm_models:
        raise RuntimeError("LLM_MODELS has no configured models")
    ocr_model = "qwen3.6-plus"
    review_model = review_model_override or base_settings.default_review_model
    if ocr_model not in {str(item.get("name")) for item in base_settings.llm_models}:
        raise RuntimeError("Default OCR model is missing from LLM_MODELS")
    if review_model not in {str(item.get("name")) for item in base_settings.llm_models}:
        raise RuntimeError("Default review model is missing from LLM_MODELS")

    run_id = uuid.uuid4().hex[:12]
    output_dir.mkdir(parents=True, exist_ok=True)
    metadata = mutation_metadata
    if mutated_file is None:
        metadata = None
    if metadata is None and mutated_file is not None:
        raise RuntimeError("Mutation metadata is required with an existing PPTX")
    mutated_path = mutated_file
    timings: dict[int, dict[str, float]] = {}

    with WindowsRenderer() as renderer:
        if mutated_path is None:
            mutated_path, metadata, _remote_target = _remote_mutate(
                renderer, run_id, output_dir
            )
            (output_dir / "mutation-metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        rendered_pages = _render_mutated(renderer, base_settings, mutated_path)
        page_by_index = {int(page["index"]): page for page in rendered_pages}
        for mutation in metadata["mutations"]:
            page_index = int(mutation["page_index"])
            if page_index not in page_by_index:
                raise RuntimeError("Mutated slide was not rendered")
        for mutation in metadata["mutations"]:
            mutation["bbox"] = _bbox_for_mutation(
                page_by_index[int(mutation["page_index"])],
                mutation["target_text"],
                mutation["after"],
            )

        data_dir = output_dir / "data"
        settings = replace(
            base_settings,
            data_dir=data_dir,
            database_url=f"sqlite:///{data_dir / 'app.sqlite'}",
            storage_provider="local",
            render_service_url=renderer.base_url,
            render_token=renderer.token,
        )
        _instrument_client(rendered_pages, settings, timings)
        app = create_app(settings)
        with TestClient(app) as client:
            started = time.perf_counter()
            with mutated_path.open("rb") as stream:
                response = client.post(
                    "/api/jobs",
                    data={
                        "title": "Stage 3 planted-error acceptance",
                        "ocr_model": ocr_model,
                        "review_model": review_model,
                        "prompt_text": (
                            "全面审核：检查错别字、标点、数学结论、"
                            "数字和公式，并只报告确定的问题。"
                        ),
                        "urls": "[]",
                    },
                    files={
                        "files": (
                            mutated_path.name,
                            stream,
                            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                        )
                    },
                )
            if response.status_code != 200:
                raise RuntimeError("Main service rejected the mutated PPTX")
            job_id = response.json()["job_id"]
            deadline = time.monotonic() + timeout_s
            last_progress = time.monotonic()
            while time.monotonic() < deadline:
                job = client.get(f"/api/jobs/{job_id}").json()
                if job["status"] in {"done", "partial", "failed"}:
                    break
                if time.monotonic() - last_progress >= 30:
                    reviewed_pages = sum(
                        "review_s" in value for value in timings.values()
                    )
                    print(
                        "Pipeline progress: "
                        f"{reviewed_pages}/{len(rendered_pages)} pages reviewed",
                        flush=True,
                    )
                    last_progress = time.monotonic()
                time.sleep(1)
            else:
                raise RuntimeError("Stage 3 acceptance timed out")
            elapsed_s = time.perf_counter() - started
            if job["status"] == "failed":
                raise RuntimeError("Stage 3 acceptance job failed")

            courseware = job["coursewares"][0]
            initial_pages = client.get(
                f"/api/coursewares/{courseware['id']}/pages"
            ).json()["items"]
            for page in initial_pages:
                if page["status"] == "failed":
                    retry = client.post(f"/api/pages/{page['id']}/rereview")
                    if retry.status_code == 200:
                        print(f"Rereview recovered page {page['index']}", flush=True)
            job = client.get(f"/api/jobs/{job_id}").json()
            courseware = job["coursewares"][0]
            pages_response = client.get(
                f"/api/coursewares/{courseware['id']}/pages"
            ).json()
            page_results = []
            issues_by_page: dict[int, list[dict[str, Any]]] = {}
            page_details: dict[int, dict[str, Any]] = {}
            filter_drop_counts: dict[str, int] = {}
            for item in pages_response["items"]:
                detail = client.get(f"/api/pages/{item['id']}").json()
                index = int(detail["index"])
                issues_by_page[index] = detail["issues"]
                page_details[index] = detail
                review_raw = detail.get("review_raw") or {}
                for rule, count in (review_raw.get("filter_drops") or {}).items():
                    filter_drop_counts[rule] = filter_drop_counts.get(rule, 0) + int(
                        count
                    )
                page_results.append(
                    {
                        "page_index": index,
                        "status": detail["status"],
                        "issue_count": len(detail["issues"]),
                        "ocr_s": round(timings.get(index, {}).get("ocr_s", 0), 2),
                        "review_s": round(timings.get(index, {}).get("review_s", 0), 2),
                        "llm_elapsed_s": round(
                            timings.get(index, {}).get("ocr_s", 0)
                            + timings.get(index, {}).get("review_s", 0),
                            2,
                        ),
                        "errors": detail.get("error"),
                    }
                )

        planted_results = []
        cross_page_results = []
        matched_issue_keys: set[tuple[int, int]] = set()
        single_page_mutations = [
            mutation
            for mutation in metadata["mutations"]
            if mutation["scope"] == "single_page"
        ]
        cross_mutations = [
            mutation
            for mutation in metadata["mutations"]
            if mutation["scope"] == "cross_page"
        ]
        location_hits = 0
        recalled = 0

        def evaluate_mutation(mutation: dict[str, Any]) -> dict[str, Any]:
            nonlocal location_hits, recalled
            page_index = int(mutation["page_index"])
            candidates = [
                (index, issue)
                for index, issue in enumerate(issues_by_page.get(page_index, []))
                if _issue_matches(mutation, issue)
            ]
            found = bool(candidates)
            matched_issue_keys.update(
                (page_index, issue_index) for issue_index, _ in candidates
            )
            if mutation["scope"] == "single_page":
                recalled += int(found)
            location_hit = False
            if found and mutation.get("bbox"):
                for issue_index, issue in candidates:
                    for box in issue.get("bbox") or []:
                        if (
                            isinstance(box, list)
                            and len(box) == 4
                            and _overlap_ratio(box, mutation["bbox"]) >= 0.5
                        ):
                            location_hit = True
                            break
                    if location_hit:
                        break
            if mutation["scope"] == "single_page":
                location_hits += int(location_hit)
            return {
                "kind": mutation["kind"],
                "before": mutation["before"],
                "after": mutation["after"],
                "target": mutation["target"],
                "page_index": page_index,
                "bbox_available": mutation.get("bbox") is not None,
                "recalled": found,
                "location_hit": location_hit,
                "matched_issues": [issue for _, issue in candidates],
            }

        for mutation in single_page_mutations:
            planted_results.append(evaluate_mutation(mutation))
        for mutation in cross_mutations:
            cross_page_results.append(evaluate_mutation(mutation))

        unmatched_issues = []
        unchanged_page_issues = []
        for page_index, issues in issues_by_page.items():
            for issue_index, issue in enumerate(issues):
                if (page_index, issue_index) in matched_issue_keys:
                    continue
                if any(_issue_matches(mutation, issue) for mutation in cross_mutations):
                    continue
                classification, classification_reason = _classify_unmatched(
                    issue,
                    page_details[page_index].get("source_text"),
                    page_details[page_index].get("ocr_result"),
                )
                finding = {
                    "page_index": page_index,
                    "classification": classification,
                    "classification_reason": classification_reason,
                    "category": issue.get("category"),
                    "original_text": issue.get("original_text"),
                    "problem": issue.get("problem"),
                    "reason": issue.get("reason"),
                    "suggestion": issue.get("suggestion"),
                    "bbox": issue.get("bbox"),
                }
                unmatched_issues.append(finding)
                if page_index not in {
                    int(mutation["page_index"]) for mutation in metadata["mutations"]
                }:
                    unchanged_page_issues.append(finding)

        target_page = int(single_page_mutations[0]["page_index"])
        summary = {
            "job_id": job_id,
            "job_status": job["status"],
            "courseware_status": courseware["status"],
            "ocr_model": ocr_model,
            "review_model": review_model,
            "target_page": target_page,
            "mutated_pptx": str(mutated_path),
            "planted_error_count": len(single_page_mutations),
            "recalled_errors": recalled,
            "recall_rate": recalled / len(single_page_mutations),
            "located_errors": location_hits,
            "location_hit_rate": location_hits / recalled if recalled else 0.0,
            "cross_page_checks": cross_page_results,
            "other_page_issue_count": len(unchanged_page_issues),
            "unmatched_issue_count": len(unmatched_issues),
            "unmatched_issues": unmatched_issues,
            "unchanged_page_issues": unchanged_page_issues,
            "filter_drop_counts": filter_drop_counts,
            "total_elapsed_s": round(elapsed_s, 2),
            "planted_errors": planted_results,
            "pages": sorted(page_results, key=lambda item: item["page_index"]),
            "report_path": str(output_dir / "summary.json"),
        }
        (output_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "test-output" / "stage3-acceptance",
    )
    parser.add_argument("--timeout", type=float, default=1800)
    args = parser.parse_args()
    try:
        primary = run_acceptance(args.output_dir, args.timeout)
        summaries = [primary]
        if primary["recall_rate"] < 0.75:
            metadata = json.loads(
                (args.output_dir / "mutation-metadata.json").read_text(encoding="utf-8")
            )
            mutated_file = Path(primary["mutated_pptx"])
            for review_model in (
                "qwen3.7-plus",
                "doubao-seed-2-0-pro-260215",
            ):
                model_dir = args.output_dir / review_model
                summaries.append(
                    run_acceptance(
                        model_dir,
                        args.timeout,
                        review_model,
                        mutated_file,
                        metadata,
                    )
                )
    except Exception as exc:
        print(f"Stage 3 acceptance failed: {type(exc).__name__}")
        raise SystemExit(1) from None
    for summary in summaries:
        print(f"Models: OCR {summary['ocr_model']}, review {summary['review_model']}")
        print(
            "Single-page recall: "
            f"{summary['recalled_errors']}/{summary['planted_error_count']} "
            f"({summary['recall_rate']:.1%})"
        )
        print(
            f"Location: {summary['located_errors']}/{summary['recalled_errors']} "
            f"({summary['location_hit_rate']:.1%})"
        )
        print(
            "Cross-page check: "
            + ", ".join(
                f"{item['kind']}={'recalled' if item['recalled'] else 'missed'}"
                for item in summary["cross_page_checks"]
            )
        )
        print(f"Unchanged-page issues: {summary['other_page_issue_count']}")
        print(
            "Filter drops: "
            f"{json.dumps(summary['filter_drop_counts'], ensure_ascii=False)}"
        )
        for item in summary["planted_errors"]:
            print(
                f"Planted {item['kind']}: recalled={item['recalled']}, "
                f"located={item['location_hit']}"
            )
        for finding in summary["unmatched_issues"]:
            print(
                f"Unmatched p{finding['page_index']} "
                f"[{finding['classification']}] "
                f"{finding['original_text']}: {finding['problem']}"
            )
        print(f"Summary: {summary['report_path']}")


if __name__ == "__main__":
    main()
