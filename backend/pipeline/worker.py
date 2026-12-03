"""Single-process asyncio worker for queued review jobs."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ..annotate import annotate_image
from ..config import Settings
from ..llm.client import LLMError, OpenAICompatibleClient
from ..llm.fake import FakeLLM
from ..models import Courseware, Issue, Page, ReviewJob, new_id
from ..render_client import (
    CookieInvalidError,
    RenderClient,
    RenderServiceError,
)
from ..storage import Storage
from .logic import (
    OCR_PROMPT,
    REVIEW_SYSTEM_PROMPT,
    filter_and_dedupe_issues,
    locate_issue,
    ocr_blocks_to_pixels,
    page_outline,
    page_title,
    review_user_prompt,
    source_blocks_for_model,
)
from .union import confidence_value, merge_issues
from .rules import RULE_NAMES, run_rules

logger = logging.getLogger("backend.pipeline")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CookieVault:
    """In-process cookie cache with expiration and explicit task cleanup."""

    def __init__(self, ttl_s: int) -> None:
        self.ttl_s = ttl_s
        self._values: dict[str, tuple[str, float]] = {}

    def put(self, courseware_id: str, cookie: str) -> None:
        if cookie:
            self._values[courseware_id] = (
                cookie,
                time.monotonic() + self.ttl_s,
            )

    def get(self, courseware_id: str) -> str | None:
        item = self._values.get(courseware_id)
        if item is None:
            return None
        value, expires = item
        if expires <= time.monotonic():
            self.delete(courseware_id)
            return None
        return value

    def delete(self, courseware_id: str) -> None:
        self._values.pop(courseware_id, None)

    def delete_job(self, courseware_ids: list[str]) -> None:
        for courseware_id in courseware_ids:
            self.delete(courseware_id)


class ProgressStore:
    def __init__(self, redis_client: Any | None = None) -> None:
        self.redis = redis_client
        self.available = redis_client is not None
        self.memory: dict[str, dict[str, Any]] = {}

    async def set(self, job_id: str, value: dict[str, Any]) -> None:
        self.memory[job_id] = value
        if self.redis is not None and self.available:
            try:
                await self.redis.set(
                    f"job:{job_id}:progress",
                    json.dumps(value, ensure_ascii=False),
                    ex=86400,
                )
            except Exception:
                self.available = False

    async def get(self, job_id: str) -> dict[str, Any] | None:
        if self.redis is not None and self.available:
            try:
                value = await self.redis.get(f"job:{job_id}:progress")
                if value:
                    if isinstance(value, bytes):
                        value = value.decode("utf-8")
                    parsed = json.loads(value)
                    if isinstance(parsed, dict):
                        self.memory[job_id] = parsed
                        return parsed
            except Exception:
                self.available = False
        return self.memory.get(job_id)


class JobWorker:
    def __init__(
        self,
        queue: asyncio.Queue[str],
        sessions: sessionmaker,
        settings: Settings,
        storage: Storage,
        cookies: CookieVault,
        progress: ProgressStore,
    ) -> None:
        self.queue = queue
        self.sessions = sessions
        self.settings = settings
        self.storage = storage
        self.cookies = cookies
        self.progress = progress
        self.render = RenderClient(settings)
        self.llm = OpenAICompatibleClient(settings)
        self.fake_llm = FakeLLM()

    async def run(self) -> None:
        while True:
            job_id = await self.queue.get()
            try:
                await self.process(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(
                    "Job processing failed (type=%s)", type(exc).__name__
                )
                await self._fail_job(job_id, "任务处理失败")
            finally:
                self.queue.task_done()

    async def process(self, job_id: str) -> None:
        with self.sessions() as session:
            job = session.get(ReviewJob, job_id)
            if job is None:
                return
            courseware_ids = list(
                session.scalars(
                    select(Courseware.id).where(Courseware.job_id == job_id)
                ).all()
            )
            if job.deleted:
                self.cookies.delete_job(courseware_ids)
                return
            job.status = "running"
            job.error = None
            session.commit()
            await self.progress.set(
                job_id,
                {
                    "status": "running",
                    "completed": 0,
                    "total": len(courseware_ids),
                },
            )

        errors: list[str] = []
        completed = 0
        try:
            for courseware_id in courseware_ids:
                try:
                    await self._process_courseware(courseware_id)
                except CookieInvalidError as exc:
                    errors.append(str(exc))
                    self._set_courseware_error(courseware_id, str(exc))
                except RenderServiceError as exc:
                    errors.append(exc.message)
                    self._set_courseware_error(courseware_id, exc.message)
                except Exception as exc:
                    errors.append("课件处理失败")
                    self._set_courseware_error(courseware_id, "课件处理失败")
                    logger.error(
                        "Courseware processing failed (type=%s)",
                        type(exc).__name__,
                    )
                completed += 1
                await self.progress.set(
                    job_id,
                    {
                        "status": "running",
                        "completed": completed,
                        "total": len(courseware_ids),
                    },
                )
            await self._finish_job(job_id, errors)
        finally:
            self.cookies.delete_job(courseware_ids)

    async def _process_courseware(self, courseware_id: str) -> None:
        with self.sessions() as session:
            courseware = session.get(Courseware, courseware_id)
            if courseware is None:
                return
            if courseware.status == "done":
                return
            courseware.status = "running"
            courseware.error = None
            source_url = courseware.source_url
            original_key = courseware.original_object_key
            source_type = courseware.source_type
            display_name = courseware.display_name
            job_id = courseware.job_id
            session.commit()

        if source_type == "url":
            cookie = self.cookies.get(courseware_id) or ""
            render_data = await self.render.render_url(
                source_url or "", cookie
            )
        else:
            if not original_key:
                raise RenderServiceError(
                    400, "missing_original", "课件原文件不存在"
                )
            original = await asyncio.to_thread(self.storage.read, original_key)
            render_data = await self.render.render_file(display_name, original)

        rendered_pages = render_data["pages"]
        with self.sessions() as session:
            courseware = session.get(Courseware, courseware_id)
            if courseware is None:
                return
            courseware.page_count = len(rendered_pages)
            courseware.render_meta = render_data.get("meta", {})
            session.commit()

        page_records: dict[int, dict[str, Any]] = {}
        ocr_results: dict[int, dict[str, Any]] = {}
        for item in rendered_pages:
            index = int(item.get("index", 0))
            if index < 1:
                continue
            with self.sessions() as session:
                existing = session.scalar(
                    select(Page).where(
                        Page.courseware_id == courseware_id,
                        Page.index == index,
                    )
                )
                if existing and existing.status == "done":
                    if isinstance(existing.ocr_result, dict):
                        ocr_results[index] = existing.ocr_result
                    continue
            page_bytes = base64.b64decode(item["png_base64"], validate=True)
            with Image.open(BytesIO(page_bytes)) as opened:
                image = opened.copy()
            width, height = image.size
            warnings = item.get("warnings", [])
            source_text = item.get("source_text")
            if isinstance(source_text, dict):
                source_text = {**source_text, "render_warnings": warnings}
            elif warnings:
                source_text = {
                    "kind": "none",
                    "blocks": [],
                    "notes": "",
                    "render_warnings": warnings,
                }
            image_key = f"jobs/{job_id}/{courseware_id}/pages/{index:03d}.png"
            thumb_key = f"jobs/{job_id}/{courseware_id}/thumbs/{index:03d}.jpg"
            thumb = image.copy()
            thumb.thumbnail((480, 480))
            thumb_out = BytesIO()
            thumb.convert("RGB").save(thumb_out, format="JPEG", quality=85)
            await asyncio.to_thread(self.storage.put, image_key, page_bytes)
            await asyncio.to_thread(
                self.storage.put, thumb_key, thumb_out.getvalue()
            )

            with self.sessions() as session:
                page = session.scalar(
                    select(Page).where(
                        Page.courseware_id == courseware_id,
                        Page.index == index,
                    )
                )
                if page is None:
                    page = Page(
                        id=new_id(),
                        courseware_id=courseware_id,
                        index=index,
                        width=width,
                        height=height,
                        image_key=image_key,
                        thumb_key=thumb_key,
                        status="running",
                    )
                    session.add(page)
                else:
                    page.width = width
                    page.height = height
                    page.image_key = image_key
                    page.thumb_key = thumb_key
                    page.status = "running"
                    page.error = None
                page.source_text = source_text
                page.ocr_result = None
                page.review_raw = None
                session.commit()
                page_id = page.id
            page_records[index] = {
                "id": page_id,
                "bytes": page_bytes,
                "width": width,
                "height": height,
                "source_text": source_text,
                "image_key": image_key,
                "thumb_key": thumb_key,
                "job_id": job_id,
                "courseware_id": courseware_id,
                "display_name": display_name,
                "warnings": warnings,
            }

        ocr_model = self._job_model(job_id, "ocr_model")
        review_model = self._job_model(job_id, "review_model")
        prompt_text = self._job_model(job_id, "prompt_text")
        ocr_results.update(await self._run_page_ocr(page_records, ocr_model))
        self._persist_ocr_results(page_records, ocr_results)
        for index, record in page_records.items():
            if index not in ocr_results:
                record["ocr_error"] = (
                    "页面 OCR 失败，已继续按图片和源文件原文审核"
                )
                ocr_results[index] = {"blocks": []}

        reviewable = {
            index: record
            for index, record in page_records.items()
            if index in ocr_results
        }
        rule_issues = self._courseware_rule_issues(courseware_id)
        review_results = await self._run_page_reviews(
            reviewable,
            ocr_results,
            review_model,
            prompt_text,
            len(rendered_pages),
            self._courseware_context(courseware_id),
        )
        for index, record in reviewable.items():
            result = review_results.get(index)
            if isinstance(result, Exception):
                self._set_page_error(
                    record["id"], self._safe_page_error(result, "审核")
                )
                continue
            if result is None:
                continue
            review_raw, source_blocks = result
            review_raw["issues"] = merge_issues(
                [
                    *review_raw.get("issues", []),
                    *rule_issues.get(index, []),
                ]
            )
            await self._save_review_result(
                record,
                ocr_results[index],
                review_raw,
                source_blocks,
                prompt_text,
            )

        with self.sessions() as session:
            statuses = list(
                session.scalars(
                    select(Page.status).where(
                        Page.courseware_id == courseware_id
                    )
                ).all()
            )
            courseware = session.get(Courseware, courseware_id)
            if courseware:
                if statuses and all(status == "done" for status in statuses):
                    courseware.status = "done"
                    courseware.error = None
                elif any(status == "done" for status in statuses):
                    courseware.status = "partial"
                    courseware.error = "部分页面处理失败"
                else:
                    courseware.status = "failed"
                    courseware.error = "页面处理失败"
                session.commit()

    def _job_model(self, job_id: str, field: str) -> str:
        with self.sessions() as session:
            job = session.get(ReviewJob, job_id)
            return str(getattr(job, field, "") if job else "")

    def _courseware_rule_issues(
        self, courseware_id: str
    ) -> dict[int, list[dict[str, Any]]]:
        with self.sessions() as session:
            pages = session.scalars(
                select(Page)
                .where(Page.courseware_id == courseware_id)
                .order_by(Page.index)
            ).all()
            records = [
                {
                    "index": page.index,
                    "width": page.width,
                    "height": page.height,
                    "source_text": page.source_text,
                    "ocr_result": page.ocr_result,
                }
                for page in pages
            ]
        results: dict[int, list[dict[str, Any]]] = {}
        for issue in run_rules(
            records,
            {
                name: name in self.settings.review_enabled_rules
                for name in RULE_NAMES
            },
            dict(self.settings.review_rule_thresholds),
        ):
            results.setdefault(issue["page_index"], []).append(issue)
        return results

    def _courseware_context(
        self, courseware_id: str
    ) -> dict[int, dict[str, Any]]:
        with self.sessions() as session:
            pages = session.scalars(
                select(Page)
                .where(Page.courseware_id == courseware_id)
                .order_by(Page.index)
            ).all()
            return {
                page.index: {
                    "source_text": page.source_text,
                    "ocr_result": page.ocr_result,
                }
                for page in pages
            }

    def _model_config(self, name: str, required_role: str) -> dict[str, Any]:
        if name.startswith("fake-"):
            return {
                "name": name,
                "role": "both",
                "vision": name == "fake-ocr",
                "region": "domestic",
                "bbox_format": "pixel" if name == "fake-ocr" else "none",
            }
        config = self.llm.model(name)
        if not config:
            raise LLMError("llm_model_unconfigured", "所选模型未配置")
        role = config.get("role")
        if role not in {required_role, "both"}:
            raise LLMError(
                "llm_model_role_invalid", "所选模型不支持该处理步骤"
            )
        return config

    async def _run_page_ocr(
        self, records: dict[int, dict[str, Any]], model_name: str
    ) -> dict[int, dict[str, Any] | Exception]:
        async def run_one(
            index: int, record: dict[str, Any]
        ) -> dict[str, Any]:
            config = self._model_config(model_name, "ocr")
            if not config.get("vision", False):
                raise LLMError("llm_model_not_vision", "OCR 模型不支持图片")
            if model_name.startswith("fake-"):
                width, height = record["width"], record["height"]
                raw = await asyncio.to_thread(self.fake_llm.ocr, width, height)
            else:
                raw = await self.llm.ocr(
                    model_name,
                    record["bytes"],
                    OCR_PROMPT,
                    str(config.get("bbox_format", "none")),
                )
            blocks = ocr_blocks_to_pixels(
                raw.get("blocks", []),
                str(config.get("bbox_format", "none")),
                record["width"],
                record["height"],
            )
            return {"blocks": blocks}

        indexes = list(records)
        results = await asyncio.gather(
            *(run_one(index, records[index]) for index in indexes),
            return_exceptions=True,
        )
        output: dict[int, dict[str, Any] | Exception] = {}
        for index, result in zip(indexes, results):
            if isinstance(result, Exception):
                self._set_page_error(
                    records[index]["id"], self._safe_page_error(result, "OCR")
                )
            else:
                output[index] = result
        return output

    def _persist_ocr_results(
        self,
        records: dict[int, dict[str, Any]],
        results: dict[int, dict[str, Any] | Exception],
    ) -> None:
        for index, result in results.items():
            if isinstance(result, Exception):
                continue
            record = records.get(index)
            if record is None:
                continue
            with self.sessions() as session:
                page = session.get(Page, record["id"])
                if page:
                    page.ocr_result = result
                    session.commit()

    async def _run_page_reviews(
        self,
        records: dict[int, dict[str, Any]],
        ocr_results: dict[int, dict[str, Any] | Exception],
        model_name: str,
        prompt_text: str,
        page_count: int,
        context_pages: dict[int, dict[str, Any]] | None = None,
    ) -> dict[int, tuple[dict[str, Any], list[dict[str, Any]]] | Exception]:
        context = context_pages or {
            index: {
                "source_text": records.get(index, {}).get("source_text"),
                "ocr_result": result if isinstance(result, dict) else None,
            }
            for index, result in ocr_results.items()
        }
        titles = "\n".join(
            f"第 {index} 页："
            + page_title(item.get("ocr_result"), item.get("source_text"))
            for index, item in sorted(context.items())
        )

        def summaries(indexes: range) -> str:
            return "\n".join(
                f"第 {index} 页：\n"
                + page_outline(
                    context[index].get("ocr_result"),
                    context[index].get("source_text"),
                )
                for index in indexes
                if index in context
            )

        async def run_one(
            index: int, record: dict[str, Any]
        ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            ocr_result = ocr_results[index]
            if isinstance(ocr_result, Exception):
                raise LLMError("ocr_failed", "页面 OCR 失败")
            source_blocks = source_blocks_for_model(
                record["source_text"],
                record["width"],
                record["height"],
            )
            previous = summaries(range(max(1, index - 2), index))
            following = summaries(
                range(index + 1, min(page_count, index + 2) + 1)
            )
            name = record["display_name"]
            user_prompt = review_user_prompt(
                name,
                index,
                page_count,
                ocr_result,
                source_blocks,
                previous,
                following,
                prompt_text,
                str(record["source_text"].get("notes", ""))
                if isinstance(record["source_text"], dict)
                else "",
                titles,
            )
            model_names = [model_name]
            if self.settings.second_review_enabled:
                second = self.settings.second_review_model
                if (
                    model_name.startswith("fake-")
                    and not self.settings.llm_api_key
                ):
                    second = "fake-review-secondary"
                if second != model_name:
                    model_names.append(second)

            async def review_model(name: str) -> dict[str, Any]:
                config = self._model_config(name, "review")
                image_bytes = None
                if self.settings.review_with_image and config.get(
                    "vision", False
                ):
                    image_bytes = record["bytes"]
                if name.startswith("fake-"):
                    return await asyncio.to_thread(
                        self.fake_llm.review, ocr_result
                    )
                return await self.llm.review(
                    name, REVIEW_SYSTEM_PROMPT, user_prompt, image_bytes
                )

            results = await asyncio.gather(
                *(review_model(name) for name in model_names),
                return_exceptions=True,
            )
            issues: list[dict[str, Any]] = []
            outputs: dict[str, Any] = {}
            errors: dict[str, str] = {}
            if record.get("ocr_error"):
                errors["ocr"] = record["ocr_error"]
            for name, result in zip(model_names, results):
                if isinstance(result, Exception):
                    errors[name] = self._safe_page_error(result, "审核")
                    continue
                outputs[name] = result
                issues.extend(
                    {**issue, "sources": [name], "page_index": index}
                    for issue in result.get("issues", [])
                    if isinstance(issue, dict)
                )
            return {
                "issues": merge_issues(issues),
                "model_outputs": outputs,
                "model_errors": errors,
                "review_models": {
                    "primary": model_name,
                    "secondary": model_names[-1]
                    if len(model_names) > 1
                    else None,
                },
            }, source_blocks

        indexes = list(records)
        results = await asyncio.gather(
            *(run_one(index, records[index]) for index in indexes),
            return_exceptions=True,
        )
        return dict(zip(indexes, results))

    async def _save_review_result(
        self,
        record: dict[str, Any],
        ocr_result: dict[str, Any],
        review_raw: dict[str, Any],
        source_blocks: list[dict[str, Any]],
        prompt_text: str,
    ) -> None:
        clean_issues, drop_counts = filter_and_dedupe_issues(
            review_raw.get("issues", []),
            prompt_text,
            record.get("source_text"),
            record.get("warnings", []),
            source_match_threshold=dict(self.settings.review_rule_thresholds)[
                "recognition_match_ratio"
            ],
        )
        logger.info("Issue filter drop counts: %s", drop_counts)
        issue_rows: list[Issue] = []
        marks: list[tuple[int, list]] = []
        for seq, raw_issue in enumerate(clean_issues, start=1):
            original = str(raw_issue.get("original_text") or "").strip()
            if not original:
                ids = raw_issue.get("block_ids") or []
                anchors = [
                    str(block.get("text") or "")
                    for block in ocr_result.get("blocks", [])
                    if block.get("id") in ids
                ]
                original = "\n".join(text for text in anchors if text.strip())
                if not original:
                    original = (
                        f"第 {self._page_index(record['id'])} 页（整页）"
                    )
                raw_issue["original_text"] = original
            bbox, bbox_source = locate_issue(
                raw_issue, ocr_result.get("blocks", []), source_blocks
            )
            if raw_issue.get("source") == "rule" and raw_issue.get("bbox"):
                bbox, bbox_source = [raw_issue["bbox"]], "rule"
            reason = str(raw_issue.get("reason") or "")
            if not bbox:
                reason = (
                    reason + "；整页核对：未能匹配具体文字框，请对照本页"
                    "检查上述原文及问题。"
                ).lstrip("；")
            issue_rows.append(
                Issue(
                    id=new_id(),
                    page_id=record["id"],
                    courseware_id=record["courseware_id"],
                    job_id=record["job_id"],
                    seq=seq,
                    category=str(raw_issue.get("category", "其他")),
                    severity=str(raw_issue.get("severity", "low")),
                    original_text=original,
                    problem=str(raw_issue.get("problem", "")),
                    reason=reason,
                    suggestion=str(raw_issue.get("suggestion", "")),
                    bbox=bbox,
                    bbox_source=bbox_source,
                    source=str(raw_issue.get("source") or "model"),
                    sources=raw_issue.get("sources") or [],
                    confidence=confidence_value(raw_issue.get("confidence")),
                    evidence=raw_issue.get("evidence"),
                    confirm_state="pending",
                    updated_at=_now(),
                )
            )
            if bbox:
                marks.append((seq, bbox))

        annotated_key = (
            f"jobs/{record['job_id']}/{record['courseware_id']}/"
            f"annotated/{self._page_index(record['id']):03d}.png"
        )
        annotated_bytes = annotate_image(record["bytes"], marks)
        await asyncio.to_thread(
            self.storage.put, annotated_key, annotated_bytes
        )
        with self.sessions() as session:
            page = session.get(Page, record["id"])
            if page:
                page.annotated_image_key = annotated_key
                page.ocr_result = ocr_result
                page.review_raw = {
                    **review_raw,
                    "issues": clean_issues,
                    "filter_drops": drop_counts,
                }
                errors = review_raw.get("model_errors") or {}
                page.status = "failed" if errors else "done"
                page.error = (
                    (
                        "部分模型审核未完成；已保留其他来源的问题："
                        + "；".join(
                            f"{name}: {error}"
                            for name, error in errors.items()
                        )
                    )
                    if errors
                    else None
                )
                page.issues.clear()
                for issue in issue_rows:
                    session.add(issue)
                session.commit()

    def _page_index(self, page_id: str) -> int:
        with self.sessions() as session:
            page = session.get(Page, page_id)
            return page.index if page else 0

    def _set_page_error(self, page_id: str, error: str) -> None:
        with self.sessions() as session:
            page = session.get(Page, page_id)
            if page:
                page.status = "failed"
                page.error = error
                session.commit()

    @staticmethod
    def _safe_page_error(error: Exception, phase: str) -> str:
        if isinstance(error, LLMError):
            return error.message
        return f"页面{phase}失败"

    async def rereview_page(
        self, page_id: str, prompt_text_override: str | None = None
    ) -> dict[str, Any]:
        with self.sessions() as session:
            page = session.get(Page, page_id)
            if page is None:
                raise LookupError("页面不存在")
            if page.status == "running":
                raise RuntimeError("页面仍在处理中")
            courseware = session.get(Courseware, page.courseware_id)
            job = (
                session.get(ReviewJob, courseware.job_id)
                if courseware
                else None
            )
            if courseware is None or job is None:
                raise LookupError("页面所属任务不存在")
            if job.status in {"queued", "running"}:
                raise RuntimeError("课件任务仍在处理中")
            record = {
                "id": page.id,
                "bytes": self.storage.read(page.image_key),
                "width": page.width,
                "height": page.height,
                "source_text": page.source_text,
                "warnings": (
                    page.source_text.get("render_warnings", [])
                    if isinstance(page.source_text, dict)
                    else []
                ),
                "image_key": page.image_key,
                "thumb_key": page.thumb_key,
                "job_id": job.id,
                "courseware_id": courseware.id,
                "display_name": courseware.display_name,
            }
            page_index = page.index
            page_count = courseware.page_count
            ocr_model = job.ocr_model
            review_model = job.review_model
            prompt_text = (
                prompt_text_override
                if prompt_text_override is not None
                else job.prompt_text
            )
            neighbors = session.scalars(
                select(Page).where(
                    Page.courseware_id == courseware.id,
                    Page.index.in_([page_index - 1, page_index + 1]),
                )
            ).all()
            ocr_results = {
                item.index: item.ocr_result
                for item in neighbors
                if isinstance(item.ocr_result, dict)
            }
            current_ocr = page.ocr_result
            page.status = "running"
            page.error = None
            session.commit()

        if not isinstance(current_ocr, dict):
            result = await self._run_page_ocr({page_index: record}, ocr_model)
            current_ocr = result.get(page_index)
            if isinstance(current_ocr, Exception) or current_ocr is None:
                error = (
                    current_ocr
                    if isinstance(current_ocr, Exception)
                    else RuntimeError()
                )
                safe_error = self._safe_page_error(error, "OCR")
                self._set_page_error(page_id, safe_error)
                raise LLMError("rereview_ocr_failed", safe_error)
            ocr_results[page_index] = current_ocr
            self._persist_ocr_results({page_index: record}, ocr_results)
        else:
            ocr_results[page_index] = current_ocr

        results = await self._run_page_reviews(
            {page_index: record},
            ocr_results,
            review_model,
            prompt_text,
            page_count,
            self._courseware_context(record["courseware_id"]),
        )
        result = results.get(page_index)
        if isinstance(result, Exception) or result is None:
            error = result if isinstance(result, Exception) else RuntimeError()
            safe_error = self._safe_page_error(error, "审核")
            self._set_page_error(page_id, safe_error)
            raise LLMError("rereview_failed", safe_error)
        review_raw, source_blocks = result
        rules = self._courseware_rule_issues(record["courseware_id"])
        review_raw["issues"] = merge_issues(
            [
                *review_raw.get("issues", []),
                *rules.get(page_index, []),
            ]
        )
        await self._save_review_result(
            record, current_ocr, review_raw, source_blocks, prompt_text
        )
        with self.sessions() as session:
            page = session.get(Page, page_id)
            issues = (
                [
                    {
                        "id": issue.id,
                        "seq": issue.seq,
                        "category": issue.category,
                        "severity": issue.severity,
                        "original_text": issue.original_text,
                        "problem": issue.problem,
                        "reason": issue.reason,
                        "suggestion": issue.suggestion,
                        "bbox": issue.bbox,
                        "bbox_source": issue.bbox_source,
                        "source": issue.source,
                        "sources": issue.sources,
                        "confidence": issue.confidence,
                        "evidence": issue.evidence,
                    }
                    for issue in page.issues
                ]
                if page
                else []
            )
            courseware = session.get(Courseware, record["courseware_id"])
            job = session.get(ReviewJob, record["job_id"])
            if courseware and job:
                page_statuses = list(
                    session.scalars(
                        select(Page.status).where(
                            Page.courseware_id == courseware.id
                        )
                    ).all()
                )
                if page_statuses and all(
                    status == "done" for status in page_statuses
                ):
                    courseware.status = "done"
                    courseware.error = None
                elif any(status == "done" for status in page_statuses):
                    courseware.status = "partial"
                    courseware.error = "部分页面处理失败"
                else:
                    courseware.status = "failed"
                    courseware.error = "页面处理失败"
                courseware_statuses = list(
                    session.scalars(
                        select(Courseware.status).where(
                            Courseware.job_id == job.id
                        )
                    ).all()
                )
                if courseware_statuses and all(
                    status == "done" for status in courseware_statuses
                ):
                    job.status = "done"
                    job.error = None
                elif any(
                    status in {"done", "partial"}
                    for status in courseware_statuses
                ):
                    job.status = "partial"
                else:
                    job.status = "failed"
                job.finished_at = _now()
                session.commit()
        return {
            "page_id": page_id,
            "status": page.status if page else "failed",
            "issues": issues,
        }

    def _set_courseware_error(self, courseware_id: str, error: str) -> None:
        with self.sessions() as session:
            courseware = session.get(Courseware, courseware_id)
            if courseware:
                courseware.status = "failed"
                courseware.error = error
                session.commit()

    async def _finish_job(self, job_id: str, errors: list[str]) -> None:
        with self.sessions() as session:
            job = session.get(ReviewJob, job_id)
            if job is None:
                return
            statuses = list(
                session.scalars(
                    select(Courseware.status).where(
                        Courseware.job_id == job_id
                    )
                ).all()
            )
            if statuses and all(status == "done" for status in statuses):
                job.status = "done"
            elif statuses and any(
                status in {"done", "partial"} for status in statuses
            ):
                job.status = "partial"
            else:
                job.status = "failed"
            job.error = "; ".join(dict.fromkeys(errors)) or None
            job.finished_at = _now()
            session.commit()
            value = {
                "status": job.status,
                "completed": len(statuses),
                "total": len(statuses),
            }
        await self.progress.set(job_id, value)

    async def _fail_job(self, job_id: str, error: str) -> None:
        with self.sessions() as session:
            job = session.get(ReviewJob, job_id)
            if job:
                job.status = "failed"
                job.error = error
                job.finished_at = _now()
                session.commit()
        await self.progress.set(job_id, {"status": "failed", "error": error})


def recover_interrupted_jobs(sessions: sessionmaker) -> int:
    with sessions() as session:
        jobs = session.scalars(
            select(ReviewJob).where(ReviewJob.status == "running")
        ).all()
        for job in jobs:
            job.status = "failed"
            job.error = "服务重启中断"
            job.finished_at = _now()
        session.commit()
        return len(jobs)
