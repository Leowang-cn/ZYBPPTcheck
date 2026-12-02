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

from backend.config import Settings
from backend.llm.client import OpenAICompatibleClient
from backend.main import create_app
from backend.pipeline.logic import mask_image_bytes, normalize_text
from scripts.model_bench import PPTX_NAME
from scripts.stage3_renderer import WIN_RUN, WindowsRenderer

MUTATION_CODE = r"""import json, re, sys
from pptx import Presentation

source, target = sys.argv[1:3]
presentation = Presentation(source)

def frames(slide):
    return [shape.text_frame for shape in slide.shapes
            if shape.has_text_frame and shape.text_frame.text.strip()]

visible = 0
candidates = []
for slide in presentation.slides:
    if slide._element.get("show") == "0":
        continue
    visible += 1
    slide_frames = frames(slide)
    all_text = "\n".join(frame.text for frame in slide_frames)
    if "不等式" in all_text:
        score = sum(1 for frame in slide_frames if "。" in frame.text or "，" in frame.text)
        score += sum(1 for frame in slide_frames if re.search(r"\d", frame.text))
        candidates.append((score, visible, slide, slide_frames))
if not candidates:
    print(json.dumps({"error": "no_target"}))
    sys.exit(0)
_, page_index, slide, slide_frames = max(candidates, key=lambda item: item[0])
mutations = []

def replace_first(frame, old, new):
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            if old in run.text:
                run.text = run.text.replace(old, new, 1)
                return True
    if old in frame.text:
        frame.text = frame.text.replace(old, new, 1)
        return True
    return False

typo_frame = max((frame for frame in slide_frames if "不等式" in frame.text),
                 key=lambda frame: len(frame.text))
if not replace_first(typo_frame, "不等式", "不等试"):
    print(json.dumps({"error": "typo_failed"}))
    sys.exit(0)
mutations.append({"kind": "typo", "before": "不等式", "after": "不等试", "frame": typo_frame})

punctuation_frame = next((frame for frame in slide_frames
                          if "。" in frame.text or "，" in frame.text), None)
if punctuation_frame is not None:
    if "。" in punctuation_frame.text:
        before, after = "。", "，"
    else:
        before, after = "，", "。"
    if replace_first(punctuation_frame, before, after):
        mutations.append({"kind": "punctuation", "before": before, "after": after,
                          "frame": punctuation_frame})

number_frame = next((frame for frame in slide_frames
                     if frame is not typo_frame and len(frame.text.strip()) >= 3
                     and re.search(r"\d", frame.text)), None)
if number_frame is not None:
    match = re.search(r"\d", number_frame.text)
    before = match.group(0)
    after = "1" if before != "1" else "2"
    if replace_first(number_frame, before, after):
        mutations.append({"kind": "number", "before": before, "after": after,
                          "frame": number_frame})

if len(mutations) < 2:
    print(json.dumps({"error": "mutation_count"}))
    sys.exit(0)
presentation.save(target)
for item in mutations:
    item["page_index"] = page_index
    item["target_text"] = item.pop("frame").text
print(json.dumps({"page_index": page_index, "mutations": mutations}, ensure_ascii=False))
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
    return after in original and any(
        term in evidence
        for term in ("数字", "数值", "计算", "结论", "大小关系", "公式")
    )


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


def run_acceptance(output_dir: Path, timeout_s: float) -> dict[str, Any]:
    base_settings = Settings.from_env()
    if not base_settings.llm_base_url or not base_settings.llm_api_key:
        raise RuntimeError("LLM_BASE_URL and LLM_API_KEY must be configured")
    if not base_settings.llm_models:
        raise RuntimeError("LLM_MODELS has no configured models")
    ocr_model = base_settings.default_ocr_model
    review_model = base_settings.default_review_model
    if ocr_model not in {str(item.get("name")) for item in base_settings.llm_models}:
        raise RuntimeError("Default OCR model is missing from LLM_MODELS")
    if review_model not in {str(item.get("name")) for item in base_settings.llm_models}:
        raise RuntimeError("Default review model is missing from LLM_MODELS")

    run_id = uuid.uuid4().hex[:12]
    output_dir.mkdir(parents=True, exist_ok=True)
    mutated_path, metadata, _remote_target = None, None, None
    timings: dict[int, dict[str, float]] = {}

    with WindowsRenderer() as renderer:
        mutated_path, metadata, _remote_target = _remote_mutate(
            renderer, run_id, output_dir
        )
        rendered_pages = _render_mutated(renderer, base_settings, mutated_path)
        page_by_index = {int(page["index"]): page for page in rendered_pages}
        target_page = int(metadata["page_index"])
        if target_page not in page_by_index:
            raise RuntimeError("Mutated slide was not rendered")
        for mutation in metadata["mutations"]:
            mutation["bbox"] = _bbox_for_mutation(
                page_by_index[target_page],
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
                        f"Pipeline progress: {reviewed_pages}/{len(rendered_pages)} pages reviewed",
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
            for item in pages_response["items"]:
                detail = client.get(f"/api/pages/{item['id']}").json()
                index = int(detail["index"])
                issues_by_page[index] = detail["issues"]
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
        location_hits = 0
        recalled = 0
        for mutation in metadata["mutations"]:
            candidates = [
                issue
                for issue in issues_by_page.get(target_page, [])
                if _issue_matches(mutation, issue)
            ]
            found = bool(candidates)
            recalled += int(found)
            location_hit = False
            if found and mutation.get("bbox"):
                for issue in candidates:
                    for box in issue.get("bbox") or []:
                        if isinstance(box, list) and len(box) == 4:
                            if _overlap_ratio(box, mutation["bbox"]) >= 0.5:
                                location_hit = True
                                break
                    if location_hit:
                        break
            location_hits += int(location_hit)
            planted_results.append(
                {
                    "kind": mutation["kind"],
                    "before": mutation["before"],
                    "after": mutation["after"],
                    "target_text": mutation["target_text"],
                    "page_index": target_page,
                    "bbox_available": mutation.get("bbox") is not None,
                    "recalled": found,
                    "location_hit": location_hit,
                    "matched_issues": candidates,
                }
            )

        false_positives = sum(
            len(issues)
            for index, issues in issues_by_page.items()
            if index != target_page
        )
        summary = {
            "job_id": job_id,
            "job_status": job["status"],
            "courseware_status": courseware["status"],
            "ocr_model": ocr_model,
            "review_model": review_model,
            "target_page": target_page,
            "planted_error_count": len(metadata["mutations"]),
            "recalled_errors": recalled,
            "recall_rate": recalled / len(metadata["mutations"]),
            "located_errors": location_hits,
            "location_hit_rate": location_hits / recalled if recalled else 0.0,
            "other_page_issue_count": false_positives,
            "total_elapsed_s": round(elapsed_s, 2),
            "planted_errors": planted_results,
            "pages": sorted(page_results, key=lambda item: item["page_index"]),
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
        summary = run_acceptance(args.output_dir, args.timeout)
    except Exception as exc:
        print(f"Stage 3 acceptance failed: {type(exc).__name__}")
        raise SystemExit(1) from None
    print(
        "Planted-error recall: "
        f"{summary['recalled_errors']}/{summary['planted_error_count']} "
        f"({summary['recall_rate']:.1%})"
    )
    print(
        f"Location hit: {summary['located_errors']}/{summary['recalled_errors']} "
        f"({summary['location_hit_rate']:.1%})"
    )
    print(f"Issues on unchanged pages: {summary['other_page_issue_count']}")
    print(f"Summary: {args.output_dir / 'summary.json'}")


if __name__ == "__main__":
    main()
