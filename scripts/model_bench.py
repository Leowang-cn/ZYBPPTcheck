"""Compare configured OCR and review models on the example PowerPoint."""

from __future__ import annotations

import argparse
import asyncio
import base64
import html
import json
import statistics
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import Settings
from backend.llm.client import LLMError, OpenAICompatibleClient
from backend.pipeline.logic import (
    OCR_PROMPT,
    REVIEW_SYSTEM_PROMPT,
    bbox_to_pixels,
    mask_image_bytes,
    normalize_text,
    review_user_prompt,
    source_blocks_for_model,
)
from scripts.stage3_renderer import WindowsRenderer

PPTX_NAME = "【新版模板-重制审核版】不等式的性质（沪教）v4（定稿）.pptx"


def _iou(left: list[int], right: list[int]) -> float:
    x0, y0 = max(left[0], right[0]), max(left[1], right[1])
    x1, y1 = min(left[2], right[2]), min(left[3], right[3])
    intersection = max(0, x1 - x0) * max(0, y1 - y0)
    area_left = max(1, (left[2] - left[0]) * (left[3] - left[1]))
    area_right = max(1, (right[2] - right[0]) * (right[3] - right[1]))
    return intersection / (area_left + area_right - intersection)


def _text_similarity(left: str, right: str) -> float:
    a, b = normalize_text(left), normalize_text(right)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return min(len(a), len(b)) / max(len(a), len(b))
    return SequenceMatcher(None, a, b).ratio()


def _source_blocks(page: dict[str, Any]) -> list[dict[str, Any]]:
    source = page.get("source_text")
    if not isinstance(source, dict):
        return []
    blocks = source.get("blocks", [])
    return (
        [block for block in blocks if isinstance(block, dict)]
        if isinstance(blocks, list)
        else []
    )


def _match_source(text: str, blocks: list[dict[str, Any]]) -> dict[str, Any] | None:
    ranked = [
        (_text_similarity(text, str(block.get("text", ""))), block)
        for block in blocks
        if isinstance(block.get("text"), str)
    ]
    if not ranked:
        return None
    score, block = max(ranked, key=lambda item: item[0])
    return block if score >= 0.65 else None


def _coordinate_metrics(
    outcomes: list[dict[str, Any]], pages_by_index: dict[int, dict[str, Any]], fmt: str
) -> dict[str, float | int]:
    total_boxes = 0
    inside = 0
    matched = 0
    ious = []
    for outcome in outcomes:
        if not outcome.get("result"):
            continue
        page = pages_by_index[outcome["page_index"]]
        width, height = page["width"], page["height"]
        source = _source_blocks(page)
        for block in outcome["result"].get("blocks", []):
            raw_box = block.get("bbox")
            if not isinstance(raw_box, list):
                continue
            total_boxes += 1
            pixel_box = bbox_to_pixels(raw_box, fmt, width, height)
            if pixel_box is None:
                continue
            inside += 1
            match = _match_source(str(block.get("text", "")), source)
            if match is None:
                continue
            source_box = bbox_to_pixels(match.get("bbox"), "pixel", width, height)
            if source_box is None:
                continue
            matched += 1
            ious.append(_iou(pixel_box, source_box))
    return {
        "boxes": total_boxes,
        "inside": inside,
        "inside_rate": inside / total_boxes if total_boxes else 0.0,
        "matched": matched,
        "match_rate": matched / total_boxes if total_boxes else 0.0,
        "mean_iou": statistics.fmean(ious) if ious else 0.0,
        "iou_count": len(ious),
    }


def infer_bbox_format(
    outcomes: list[dict[str, Any]], pages_by_index: dict[int, dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    if not any(
        outcome.get("result")
        and any(block.get("bbox") is not None for block in outcome["result"]["blocks"])
        for outcome in outcomes
    ):
        return "none", {
            "norm1000": _coordinate_metrics(outcomes, pages_by_index, "norm1000")
        }
    candidates = {
        fmt: _coordinate_metrics(outcomes, pages_by_index, fmt)
        for fmt in ("norm1000", "pixel")
    }
    norm, pixel = candidates["norm1000"], candidates["pixel"]
    if not norm["inside"] and not pixel["inside"]:
        return "none", candidates
    if norm["iou_count"] or pixel["iou_count"]:
        norm_score = (norm["mean_iou"], norm["match_rate"], norm["inside_rate"])
        pixel_score = (pixel["mean_iou"], pixel["match_rate"], pixel["inside_rate"])
        return ("pixel" if pixel_score > norm_score else "norm1000"), candidates
    maximum = max(
        float(value)
        for outcome in outcomes
        if outcome.get("result")
        for block in outcome["result"].get("blocks", [])
        for value in (block.get("bbox") or [])
        if isinstance(value, (int, float))
    )
    return ("pixel" if maximum > 1000 else "norm1000"), candidates


def _text_scores(
    outcomes: list[dict[str, Any]], pages_by_index: dict[int, dict[str, Any]]
) -> list[float]:
    scores = []
    for outcome in outcomes:
        if not outcome.get("result"):
            continue
        page = pages_by_index[outcome["page_index"]]
        ocr_text = "\n".join(
            str(block.get("text", "")) for block in outcome["result"].get("blocks", [])
        )
        original = "\n".join(
            str(block.get("text", "")) for block in _source_blocks(page)
        )
        scores.append(_text_similarity(ocr_text, original))
    return scores


def _select_pages(rendered: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    pages = rendered.get("pages", [])
    if not isinstance(pages, list):
        raise RuntimeError("Renderer returned no page list")
    formula_page = next(
        (
            page
            for page in pages
            if any(
                "MathType" in str(warning) or "公式" in str(warning)
                for warning in page.get("warnings", [])
            )
        ),
        None,
    )
    selected: list[dict[str, Any]] = []
    if formula_page is not None:
        selected.append(formula_page)
    for page in pages:
        if page not in selected:
            selected.append(page)
        if len(selected) >= max(limit, 5):
            break
    if len(selected) < 5:
        raise RuntimeError("Example PPTX rendered fewer than five pages")
    return [
        {**page, "total_page_count": len(pages)}
        for page in sorted(selected, key=lambda page: int(page["index"]))
    ]


def render_example(settings: Settings) -> list[dict[str, Any]]:
    pptx_path = ROOT / "example" / PPTX_NAME
    if not pptx_path.is_file():
        raise FileNotFoundError("Example PPTX is missing")
    with WindowsRenderer() as renderer:
        try:
            with pptx_path.open("rb") as stream:
                response = httpx.post(
                    f"{renderer.base_url}/render/pptx",
                    headers={"Authorization": f"Bearer {renderer.token}"},
                    files={"file": (PPTX_NAME, stream, "application/octet-stream")},
                    timeout=settings.render_timeout_s,
                    trust_env=False,
                )
            response.raise_for_status()
            rendered = response.json()
        except (httpx.HTTPError, ValueError):
            raise RuntimeError("Example PPTX rendering failed") from None
    if not isinstance(rendered.get("pages"), list):
        raise RuntimeError("Renderer returned no page list")
    return rendered["pages"]


def _prepare_pages(
    selected: list[dict[str, Any]], report_dir: Path
) -> list[dict[str, Any]]:
    image_dir = report_dir / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    pages = []
    for item in selected:
        raw_bytes = base64.b64decode(item["png_base64"], validate=True)
        index = int(item["index"])
        image_path = image_dir / f"page-{index:03d}.png"
        image_path.write_bytes(raw_bytes)
        pages.append(
            {
                "index": index,
                "width": int(item["width"]),
                "height": int(item["height"]),
                "image": raw_bytes,
                "image_path": image_path,
                "source_text": item.get("source_text"),
                "warnings": item.get("warnings", []),
                "total_page_count": int(item.get("total_page_count", item["index"])),
            }
        )
    return pages


async def run_benchmark(
    settings: Settings, pages: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    client = OpenAICompatibleClient(settings)
    pages_by_index = {page["index"]: page for page in pages}
    configs = {str(model.get("name")): model for model in settings.llm_models}
    ocr_models = [
        name
        for name, config in configs.items()
        if config.get("role") in {"ocr", "both"} and config.get("vision")
    ]
    review_models = [
        name
        for name, config in configs.items()
        if config.get("role") in {"review", "both"}
    ]
    ocr_outcomes: list[dict[str, Any]] = []

    async def run_ocr(model_name: str, page: dict[str, Any]) -> dict[str, Any]:
        config = configs[model_name]
        image = mask_image_bytes(page["image"], config, settings.brand_mask_regions)
        started = time.perf_counter()
        try:
            result = await client.ocr(model_name, image, OCR_PROMPT, "norm1000")
            return {
                "model": model_name,
                "page_index": page["index"],
                "elapsed_s": time.perf_counter() - started,
                "result": result,
                "error": None,
            }
        except LLMError as exc:
            return {
                "model": model_name,
                "page_index": page["index"],
                "elapsed_s": time.perf_counter() - started,
                "result": None,
                "error": exc.code,
            }
        except Exception as exc:
            return {
                "model": model_name,
                "page_index": page["index"],
                "elapsed_s": time.perf_counter() - started,
                "result": None,
                "error": type(exc).__name__,
            }

    tasks = [run_ocr(model, page) for model in ocr_models for page in pages]
    ocr_outcomes = await asyncio.gather(*tasks)
    ocr_formats: dict[str, str] = {}
    ocr_metrics: list[dict[str, Any]] = []
    for model_name in ocr_models:
        outcomes = [item for item in ocr_outcomes if item["model"] == model_name]
        bbox_format, candidates = infer_bbox_format(outcomes, pages_by_index)
        ocr_formats[model_name] = bbox_format
        text_scores = _text_scores(outcomes, pages_by_index)
        coordinate = candidates.get(bbox_format) or candidates.get("norm1000", {})
        successes = [item for item in outcomes if item["result"]]
        ocr_metrics.append(
            {
                "model": model_name,
                "calls": len(outcomes),
                "successes": len(successes),
                "success_rate": len(successes) / len(outcomes) if outcomes else 0.0,
                "avg_s": statistics.fmean(item["elapsed_s"] for item in outcomes)
                if outcomes
                else 0,
                "text_similarity": statistics.fmean(text_scores)
                if text_scores
                else 0.0,
                "bbox_format": bbox_format,
                "bbox_in_range": coordinate.get("inside_rate", 0.0),
                "bbox_match_rate": coordinate.get("match_rate", 0.0),
                "bbox_iou": coordinate.get("mean_iou", 0.0),
                "bbox_iou_count": coordinate.get("iou_count", 0),
                "coordinate_candidates": candidates,
                "outcomes": outcomes,
            }
        )

    for model_name, config in configs.items():
        if config.get("vision"):
            continue
        ocr_formats[model_name] = "none"
        ocr_metrics.append(
            {
                "model": model_name,
                "calls": 0,
                "successes": 0,
                "success_rate": 0.0,
                "avg_s": 0.0,
                "text_similarity": 0.0,
                "bbox_format": "none",
                "bbox_in_range": 0.0,
                "bbox_match_rate": 0.0,
                "bbox_iou": 0.0,
                "bbox_iou_count": 0,
                "coordinate_candidates": {},
                "outcomes": [],
                "unavailable_reason": "text-only model",
            }
        )

    successful_metrics = [item for item in ocr_metrics if item["successes"]]
    ocr_recommendation = max(
        successful_metrics,
        key=lambda item: (
            0.55 * item["text_similarity"]
            + 0.2 * item["bbox_iou"]
            + 0.15 * item["bbox_match_rate"]
            + 0.1 * item["success_rate"]
            - min(item["avg_s"], 120) / 1200
        ),
        default=None,
    )
    review_ocr_model = ocr_recommendation["model"] if ocr_recommendation else None
    review_ocr_by_page = {
        item["page_index"]: item["result"]
        for item in ocr_outcomes
        if item["model"] == review_ocr_model and item["result"]
    }
    if not review_ocr_by_page:
        review_ocr_by_page = {page["index"]: {"blocks": []} for page in pages}

    async def run_review(model_name: str, page: dict[str, Any]) -> dict[str, Any]:
        config = configs[model_name]
        ocr_result = review_ocr_by_page.get(page["index"], {"blocks": []})
        source_blocks = source_blocks_for_model(
            page["source_text"],
            settings.brand_mask_regions,
            page["width"],
            page["height"],
        )
        previous = review_ocr_by_page.get(page["index"] - 1, {"blocks": []})
        following = review_ocr_by_page.get(page["index"] + 1, {"blocks": []})
        user_prompt = review_user_prompt(
            "示例数学课件",
            page["index"],
            page["total_page_count"],
            ocr_result,
            source_blocks,
            "\n".join(str(item.get("text", "")) for item in previous.get("blocks", []))[
                :800
            ],
            "\n".join(
                str(item.get("text", "")) for item in following.get("blocks", [])
            )[:800],
            "检查错别字、标点、语句、数字单位、数学知识和题目答案一致性。",
        )
        image = None
        if settings.review_with_image and config.get("vision"):
            image = mask_image_bytes(page["image"], config, settings.brand_mask_regions)
        started = time.perf_counter()
        try:
            result = await client.review(
                model_name, REVIEW_SYSTEM_PROMPT, user_prompt, image
            )
            return {
                "model": model_name,
                "page_index": page["index"],
                "elapsed_s": time.perf_counter() - started,
                "result": result,
                "source_blocks": source_blocks,
                "ocr_result": ocr_result,
                "error": None,
            }
        except LLMError as exc:
            return {
                "model": model_name,
                "page_index": page["index"],
                "elapsed_s": time.perf_counter() - started,
                "result": None,
                "source_blocks": source_blocks,
                "ocr_result": ocr_result,
                "error": exc.code,
            }
        except Exception as exc:
            return {
                "model": model_name,
                "page_index": page["index"],
                "elapsed_s": time.perf_counter() - started,
                "result": None,
                "source_blocks": source_blocks,
                "ocr_result": ocr_result,
                "error": type(exc).__name__,
            }

    review_outcomes = await asyncio.gather(
        *(run_review(model, page) for model in review_models for page in pages)
    )
    review_metrics = []
    for model_name in review_models:
        outcomes = [item for item in review_outcomes if item["model"] == model_name]
        successes = [item for item in outcomes if item["result"]]
        issues = [
            issue for item in successes for issue in item["result"].get("issues", [])
        ]
        grounded = 0
        for item in successes:
            for issue in item["result"].get("issues", []):
                if _match_source(issue.get("original_text", ""), item["source_blocks"]):
                    grounded += 1
        review_metrics.append(
            {
                "model": model_name,
                "calls": len(outcomes),
                "successes": len(successes),
                "success_rate": len(successes) / len(outcomes) if outcomes else 0.0,
                "avg_s": statistics.fmean(item["elapsed_s"] for item in outcomes)
                if outcomes
                else 0,
                "issue_count": len(issues),
                "grounded_rate": grounded / len(issues) if issues else None,
                "outcomes": outcomes,
            }
        )
    return ocr_metrics, review_metrics, ocr_formats


def _recommendations(
    ocr_metrics: list[dict[str, Any]], review_metrics: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str, str]:
    ocr = max(
        (item for item in ocr_metrics if item["successes"]),
        key=lambda item: (
            0.55 * item["text_similarity"]
            + 0.2 * item["bbox_iou"]
            + 0.15 * item["bbox_match_rate"]
            + 0.1 * item["success_rate"]
            - min(item["avg_s"], 120) / 1200
        ),
        default=None,
    )
    review = max(
        (item for item in review_metrics if item["successes"]),
        key=lambda item: (
            0.45 * item["success_rate"]
            + 0.35
            * (item["grounded_rate"] if item["grounded_rate"] is not None else 0.5)
            + 0.2 / (1 + item["issue_count"] / max(1, item["calls"]))
            - min(item["avg_s"], 120) / 1200
        ),
        default=None,
    )
    ocr_reason = (
        f"字符相似度 {ocr['text_similarity']:.1%}，bbox 平均 IoU "
        f"{ocr['bbox_iou']:.3f}，匹配率 {ocr['bbox_match_rate']:.1%}，"
        f"平均 {ocr['avg_s']:.2f}s/页。"
        if ocr
        else "没有视觉模型成功返回可校验的 OCR JSON。"
    )
    if review and review["issue_count"]:
        review_reason = (
            f"JSON 成功率 {review['success_rate']:.1%}，原文可定位问题比例 "
            f"{review['grounded_rate']:.1%}，共报 {review['issue_count']} 条，"
            f"平均 {review['avg_s']:.2f}s/页。"
        )
    elif review:
        review_reason = (
            f"JSON 成功率 {review['success_rate']:.1%}，采样页未报问题，"
            f"平均 {review['avg_s']:.2f}s/页；召回还需以植入错误验收。"
        )
    else:
        review_reason = "没有审核模型成功返回可校验的审核 JSON。"
    return ocr, review, ocr_reason, review_reason


def build_report(
    output_path: Path,
    pages: list[dict[str, Any]],
    ocr_metrics: list[dict[str, Any]],
    review_metrics: list[dict[str, Any]],
    ocr_formats: dict[str, str],
) -> tuple[str, str]:
    recommended_ocr, recommended_review, ocr_reason, review_reason = _recommendations(
        ocr_metrics, review_metrics
    )
    ocr_name = recommended_ocr["model"] if recommended_ocr else "无"
    review_name = recommended_review["model"] if recommended_review else "无"
    rows = []
    for item in ocr_metrics:
        if item.get("unavailable_reason"):
            rows.append(
                "<tr>"
                f"<th>{html.escape(item['model'])}</th>"
                "<td>none</td><td>N/A (text-only)</td><td>N/A</td>"
                "<td>N/A</td><td>N/A</td><td>N/A</td><td>N/A</td>"
                "</tr>"
            )
            continue
        rows.append(
            "<tr>"
            f"<th>{html.escape(item['model'])}</th>"
            f"<td>{html.escape(ocr_formats.get(item['model'], 'none'))}</td>"
            f"<td>{item['successes']}/{item['calls']} ({item['success_rate']:.0%})</td>"
            f"<td>{item['avg_s']:.2f}s</td>"
            f"<td>{item['text_similarity']:.1%}</td>"
            f"<td>{item['bbox_in_range']:.1%}</td>"
            f"<td>{item['bbox_match_rate']:.1%}</td>"
            f"<td>{item['bbox_iou']:.3f} ({item['bbox_iou_count']})</td>"
            "</tr>"
        )
    review_rows = []
    for item in review_metrics:
        grounded_rate = (
            f"{item['grounded_rate']:.1%}"
            if item["grounded_rate"] is not None
            else "N/A (no issues)"
        )
        review_rows.append(
            "<tr>"
            f"<th>{html.escape(item['model'])}</th>"
            f"<td>{item['successes']}/{item['calls']} ({item['success_rate']:.0%})</td>"
            f"<td>{item['avg_s']:.2f}s</td>"
            f"<td>{item['issue_count']}</td>"
            f"<td>{grounded_rate}</td>"
            "</tr>"
        )
    details = []
    for item in ocr_metrics:
        for outcome in item["outcomes"]:
            page = next(p for p in pages if p["index"] == outcome["page_index"])
            blocks = outcome["result"].get("blocks", []) if outcome["result"] else []
            block_text = "\n".join(str(block.get("text", "")) for block in blocks)
            details.append(
                f"<details><summary>OCR {html.escape(item['model'])} · 第 {page['index']} 页"
                f" · {outcome['elapsed_s']:.2f}s · {html.escape(outcome['error'] or '成功')}</summary>"
                f"<img src='images/{page['image_path'].name}' alt='page {page['index']}'>"
                f"<pre>{html.escape(block_text)}</pre></details>"
            )
    for item in review_metrics:
        for outcome in item["outcomes"]:
            issues = outcome["result"].get("issues", []) if outcome["result"] else []
            details.append(
                f"<details><summary>审核 {html.escape(item['model'])} · 第 {outcome['page_index']} 页"
                f" · {outcome['elapsed_s']:.2f}s · {html.escape(outcome['error'] or f'{len(issues)} 条')}</summary>"
                f"<pre>{html.escape(json.dumps(issues, ensure_ascii=False, indent=2))}</pre></details>"
            )
    page_labels = ", ".join(str(page["index"]) for page in pages)
    formula_pages = [
        str(page["index"])
        for page in pages
        if any(
            "MathType" in str(warning) or "公式" in str(warning)
            for warning in page["warnings"]
        )
    ]
    document = f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>Model benchmark</title>
<style>
body{{font:14px/1.5 system-ui,sans-serif;margin:24px;color:#20252b}}h1{{font-size:24px}}
table{{border-collapse:collapse;width:100%;margin:16px 0 30px}}th,td{{border:1px solid #ccd2d8;padding:7px 9px;text-align:left}}
thead{{background:#edf3f1}}details{{border-top:1px solid #ccd2d8;padding:9px 0}}summary{{cursor:pointer;font-weight:600}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f6;padding:12px;max-width:1100px}}
img{{max-width:540px;max-height:320px;object-fit:contain;vertical-align:top;margin:8px 16px 8px 0}}
.recommend{{padding:12px 0;border-top:3px solid #32876e}}.muted{{color:#58636b}}
</style><body>
<h1>ZYBPPTcheck 模型实测</h1>
<p class="muted">示例 PPTX：{html.escape(PPTX_NAME)}；采样页：{page_labels}；公式页：{", ".join(formula_pages) or "渲染器未标出"}</p>
<p class="muted">耗时包含共享并发信号量等待；bbox 坐标体系按源文件文本框匹配与范围实测推断。零问题模型的原文匹配率标为 N/A。</p>
<section class="recommend"><h2>推荐组合</h2>
<p><b>OCR：</b>{html.escape(ocr_name)}。{html.escape(ocr_reason)}</p>
<p><b>审核：</b>{html.escape(review_name)}。{html.escape(review_reason)}</p></section>
<h2>OCR 对比</h2><table><thead><tr><th>模型</th><th>实测坐标系</th><th>JSON 成功</th><th>平均耗时</th><th>文本相似度</th><th>bbox 在范围内</th><th>文本框匹配率</th><th>平均 IoU（匹配数）</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
<h2>审核对比</h2><table><thead><tr><th>模型</th><th>JSON 成功</th><th>平均耗时</th><th>问题数</th><th>原文可定位比例</th></tr></thead><tbody>{"".join(review_rows)}</tbody></table>
<h2>逐页输出</h2>{"".join(details)}</body></html>"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(document, encoding="utf-8")
    return ocr_name, review_name


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pages", type=int, default=5, help="minimum sampled page count"
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=ROOT / "test-output" / "model-bench" / "report.html",
    )
    args = parser.parse_args()
    settings = Settings.from_env()
    if not settings.llm_base_url or not settings.llm_api_key:
        raise SystemExit("LLM_BASE_URL and LLM_API_KEY must be configured")
    if not settings.llm_models:
        raise SystemExit("LLM_MODELS has no configured models")
    rendered_pages = render_example(settings)
    selected = _prepare_pages(
        _select_pages({"pages": rendered_pages}, args.pages), args.report.parent
    )
    ocr_metrics, review_metrics, ocr_formats = asyncio.run(
        run_benchmark(settings, selected)
    )
    ocr_name, review_name = build_report(
        args.report, selected, ocr_metrics, review_metrics, ocr_formats
    )
    print(f"OCR recommendation: {ocr_name}")
    print(f"Review recommendation: {review_name}")
    print(f"HTML report: {args.report}")


if __name__ == "__main__":
    main()
