"""Single-process asyncio worker for queued review jobs."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from datetime import datetime, timezone
from io import BytesIO
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ..annotate import annotate_image
from ..config import Settings
from ..llm.fake import FakeLLM
from ..models import Courseware, Issue, Page, ReviewJob, new_id
from ..render_client import CookieInvalidError, RenderClient, RenderServiceError
from ..storage import Storage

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
            self._values[courseware_id] = (cookie, time.monotonic() + self.ttl_s)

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
        self.fake_llm = FakeLLM()

    async def run(self) -> None:
        while True:
            job_id = await self.queue.get()
            try:
                await self.process(job_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Job processing failed")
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
                {"status": "running", "completed": 0, "total": len(courseware_ids)},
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
                except Exception:
                    errors.append("课件处理失败")
                    self._set_courseware_error(courseware_id, "课件处理失败")
                    logger.exception("Courseware processing failed")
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
            render_data = await self.render.render_url(source_url or "", cookie)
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

        for item in rendered_pages:
            index = int(item.get("index", 0))
            if index < 1:
                continue
            with self.sessions() as session:
                existing = session.scalar(
                    select(Page).where(
                        Page.courseware_id == courseware_id, Page.index == index
                    )
                )
                if existing and existing.status == "done":
                    continue
            page_bytes = base64.b64decode(item["png_base64"], validate=True)
            image = Image.open(BytesIO(page_bytes))
            image.load()
            width, height = image.size
            source_text = item.get("source_text")
            ocr_result = self.fake_llm.ocr(width, height)
            review_raw = self.fake_llm.review(ocr_result)
            issue_rows: list[Issue] = []
            marks: list[tuple[int, list]] = []
            for seq, raw_issue in enumerate(review_raw.get("issues", []), start=1):
                block_ids = set(raw_issue.get("block_ids", []))
                matched = next(
                    (
                        block
                        for block in ocr_result["blocks"]
                        if block["id"] in block_ids
                    ),
                    None,
                )
                bbox = [matched["bbox"]] if matched else None
                if not raw_issue.get("problem") or (
                    raw_issue.get("original_text") == raw_issue.get("suggestion")
                ):
                    continue
                issue_rows.append(
                    Issue(
                        id=new_id(),
                        page_id="",
                        courseware_id=courseware_id,
                        job_id=job_id,
                        seq=seq,
                        category=str(raw_issue.get("category", "其他")),
                        severity=str(raw_issue.get("severity", "low")),
                        original_text=str(raw_issue.get("original_text", "")),
                        problem=str(raw_issue["problem"]),
                        reason=str(raw_issue.get("reason", "")),
                        suggestion=str(raw_issue.get("suggestion", "")),
                        bbox=bbox,
                        bbox_source="ocr" if bbox else "none",
                        confirm_state="pending",
                        updated_at=_now(),
                    )
                )
                if bbox:
                    marks.append((seq, bbox))

            image_key = f"jobs/{job_id}/{courseware_id}/pages/{index:03d}.png"
            thumb_key = f"jobs/{job_id}/{courseware_id}/thumbs/{index:03d}.jpg"
            annotated_key = f"jobs/{job_id}/{courseware_id}/annotated/{index:03d}.png"
            annotated_bytes = annotate_image(page_bytes, marks)
            thumb = image.copy()
            thumb.thumbnail((480, 480))
            thumb_out = BytesIO()
            thumb.convert("RGB").save(thumb_out, format="JPEG", quality=85)
            await asyncio.to_thread(self.storage.put, image_key, page_bytes)
            await asyncio.to_thread(self.storage.put, thumb_key, thumb_out.getvalue())
            await asyncio.to_thread(self.storage.put, annotated_key, annotated_bytes)

            with self.sessions() as session:
                page = session.scalar(
                    select(Page).where(
                        Page.courseware_id == courseware_id, Page.index == index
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
                        status="done",
                    )
                    session.add(page)
                else:
                    page.width = width
                    page.height = height
                    page.image_key = image_key
                    page.thumb_key = thumb_key
                    page.status = "done"
                    page.error = None
                page.annotated_image_key = annotated_key
                page.source_text = source_text
                page.ocr_result = ocr_result
                page.review_raw = review_raw
                page.issues.clear()
                for issue in issue_rows:
                    issue.page_id = page.id
                    session.add(issue)
                session.commit()

        self._set_courseware_done(courseware_id)

    def _set_courseware_error(self, courseware_id: str, error: str) -> None:
        with self.sessions() as session:
            courseware = session.get(Courseware, courseware_id)
            if courseware:
                courseware.status = "failed"
                courseware.error = error
                session.commit()

    def _set_courseware_done(self, courseware_id: str) -> None:
        with self.sessions() as session:
            courseware = session.get(Courseware, courseware_id)
            if courseware:
                courseware.status = "done"
                courseware.error = None
                session.commit()

    async def _finish_job(self, job_id: str, errors: list[str]) -> None:
        with self.sessions() as session:
            job = session.get(ReviewJob, job_id)
            if job is None:
                return
            statuses = list(
                session.scalars(
                    select(Courseware.status).where(Courseware.job_id == job_id)
                ).all()
            )
            if statuses and all(status == "done" for status in statuses):
                job.status = "done"
            elif statuses and any(status == "done" for status in statuses):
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
