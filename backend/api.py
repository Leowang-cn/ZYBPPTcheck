"""Public REST API for jobs, prompts, pages, issues, and exports."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .export import build_images_zip, file_chunks, issues_csv
from .llm.client import LLMError
from .models import Courseware, Issue, Page, PromptTemplate, ReviewJob, new_id
from .storage import safe_filename

router = APIRouter(prefix="/api")

ISSUE_CATEGORIES = {
    "错别字",
    "标点",
    "语病",
    "知识性",
    "知识性错误",
    "公式与符号",
    "数字与单位",
    "图文一致性",
    "题答不一致",
    "编号连续性",
    "页码与页数",
    "页面残留",
    "内容缺失",
    "格式",
    "其他",
    "标点与全半角",
    "标点配对",
    "选项完整性",
    "全半角与空格",
    "公式错误",
}
RENDER_DISTORTION_MESSAGE = (
    "该页含公式对象，转换后可能有排版失真，请对照原课件核对"
)
ISSUE_CONTENT_FIELDS = {
    "category",
    "severity",
    "original_text",
    "problem",
    "reason",
    "suggestion",
}
ISSUE_FIELDS = ISSUE_CONTENT_FIELDS | {"confirm_state", "reviewer_note"}


def _validated_issue_fields(
    data: dict[str, Any], existing_category: str | None = None
) -> dict[str, Any]:
    if not data or set(data) - ISSUE_FIELDS:
        raise HTTPException(status_code=400, detail="问题字段无效")
    choices = {
        "category": ISSUE_CATEGORIES
        | ({existing_category} if existing_category else set()),
        "severity": {"high", "medium", "low"},
        "confirm_state": {"pending", "confirmed", "ignored"},
    }
    for field, value in data.items():
        if field == "reviewer_note" and value is None:
            continue
        if not isinstance(value, str) or len(value) > 2000:
            raise HTTPException(
                status_code=400, detail=f"{field} 无效或超过 2000 字"
            )
        if field in choices and value not in choices[field]:
            raise HTTPException(status_code=400, detail=f"{field} 无效")
    return data


BUILTIN_TEMPLATES = {
    "通用审校": (
        "检查错别字、标点符号（中英文混用、全半角、"
        "引号配对）、"
        "语句通顺和数字与单位格式。"
    ),
    "学科知识审核": (
        "检查概念定义、定理表述、公式推导、计算结果，以及图文是否一致。"
    ),
    "题目与答案一致性": (
        "检查题干、选项、答案和解析之间是否矛盾，答案是否正确，并结合前后页。"
    ),
    "全面审核": (
        "检查错别字、标点、语句、数字单位、学科知识、"
        "公式推导、"
        "图文一致性及题目与答案一致性。"
    ),
}


def _state(request: Request) -> Any:
    return request.app.state


def _json_time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _issue_json(issue: Issue) -> dict[str, object]:
    return {
        "id": issue.id,
        "page_id": issue.page_id,
        "courseware_id": issue.courseware_id,
        "job_id": issue.job_id,
        "seq": issue.seq,
        "category": issue.category,
        "severity": issue.severity,
        "original_text": issue.original_text,
        "problem": issue.problem,
        "reason": issue.reason,
        "suggestion": issue.suggestion,
        "bbox": issue.bbox,
        "bbox_source": issue.bbox_source,
        "confirm_state": issue.confirm_state,
        "reviewer_note": issue.reviewer_note,
        "updated_at": _json_time(issue.updated_at),
        "source": issue.source,
        "sources": issue.sources or [],
        "confidence": (
            issue.confidence if issue.confidence is not None else 0.5
        ),
        "evidence": issue.evidence,
        "edited_by_user": issue.edited_by_user,
    }


def _page_warnings(page: Page) -> list[str]:
    warnings: list[str] = []
    for data, key in (
        (page.source_text, "render_warnings"),
        (page.review_raw, "warnings"),
    ):
        values = data.get(key, []) if isinstance(data, dict) else []
        if isinstance(values, list):
            warnings.extend(str(value) for value in values if value)
    return list(dict.fromkeys(warnings))


def _render_warning(warnings: list[str]) -> str:
    risk = re.compile(
        r"MathType|公式.*重叠|重叠.*公式|formula.*overlap|overlap.*formula",
        re.IGNORECASE,
    )
    return (
        RENDER_DISTORTION_MESSAGE
        if any(risk.search(warning) for warning in warnings)
        else ""
    )


def _courseware_json(courseware: Courseware) -> dict[str, object]:
    return {
        "id": courseware.id,
        "job_id": courseware.job_id,
        "source_type": courseware.source_type,
        "display_name": courseware.display_name,
        "source_url": courseware.source_url,
        "original_object_key": courseware.original_object_key,
        "page_count": courseware.page_count,
        "status": courseware.status,
        "error": courseware.error,
        "render_meta": courseware.render_meta,
    }


def _job_json(job: ReviewJob) -> dict[str, object]:
    return {
        "id": job.id,
        "title": job.title,
        "prompt_text": job.prompt_text,
        "prompt_template_id": job.prompt_template_id,
        "ocr_model": job.ocr_model,
        "review_model": job.review_model,
        "status": job.status,
        "created_at": _json_time(job.created_at),
        "finished_at": _json_time(job.finished_at),
        "error": job.error,
        "deleted": job.deleted,
    }


def _validate_courseware_url(url: str, allowed_hosts: tuple[str, ...]) -> str:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or host not in allowed_hosts
            or parsed.username
            or parsed.password
        ):
            raise ValueError
        return parsed._replace(fragment="").geturl()
    except (ValueError, UnicodeError):
        raise HTTPException(
            status_code=400, detail="课件 URL 不在允许的域名范围内"
        ) from None


def _prompt_json(template: PromptTemplate) -> dict:
    return {
        "id": template.id,
        "name": template.name,
        "content": template.content,
        "is_builtin": template.is_builtin,
        "created_at": _json_time(template.created_at),
        "updated_at": _json_time(template.updated_at),
    }


async def _request_json(request: Request) -> dict[str, Any]:
    try:
        value = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求格式无效") from None
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="请求格式无效")
    return value


@router.get("/health")
async def health(request: Request) -> dict[str, object]:
    state = _state(request)
    try:
        with state.engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        db_ok = True
    except Exception:
        db_ok = False
    render_ok = await state.render_client.health()
    return {
        "ok": db_ok,
        "db": db_ok,
        "redis": state.progress.available,
        "render_service": render_ok,
        "storage": state.storage.provider,
    }


@router.get("/config/models")
async def models(request: Request) -> dict[str, object]:
    configured = _state(request).settings.llm_models
    if not configured:
        configured = (
            {
                "name": "fake-ocr",
                "role": "ocr",
                "vision": True,
                "region": "domestic",
                "bbox_format": "pixel",
            },
            {
                "name": "fake-review",
                "role": "review",
                "vision": False,
                "region": "domestic",
                "bbox_format": "none",
            },
        )
    safe_models = [
        {
            key: model[key]
            for key in ("name", "role", "vision", "region", "bbox_format")
            if key in model
        }
        for model in configured
    ]
    settings = _state(request).settings
    return {
        "models": safe_models,
        "max_upload_mb": settings.max_upload_mb,
        "default_ocr_model": settings.default_ocr_model,
        "default_review_model": settings.default_review_model,
        "second_review_model": settings.second_review_model,
        "second_review_enabled": settings.second_review_enabled,
    }


@router.get("/prompt-templates")
async def list_prompt_templates(request: Request) -> dict:
    with _state(request).sessions() as session:
        templates = session.scalars(
            select(PromptTemplate).order_by(
                PromptTemplate.is_builtin.desc(), PromptTemplate.name
            )
        ).all()
        return {"items": [_prompt_json(item) for item in templates]}


@router.post("/prompt-templates")
async def create_prompt_template(request: Request) -> dict:
    data = await _request_json(request)
    name, content = data.get("name"), data.get("content")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(content, str)
    ):
        raise HTTPException(status_code=400, detail="name 和 content 为必填项")
    template = PromptTemplate(
        id=new_id(), name=name.strip(), content=content, is_builtin=False
    )
    with _state(request).sessions() as session:
        session.add(template)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise HTTPException(
                status_code=409, detail="模板名称已存在"
            ) from None
        session.refresh(template)
        return _prompt_json(template)


@router.put("/prompt-templates/{template_id}")
async def update_prompt_template(template_id: str, request: Request) -> dict:
    data = await _request_json(request)
    with _state(request).sessions() as session:
        template = session.get(PromptTemplate, template_id)
        if template is None:
            raise HTTPException(status_code=404, detail="模板不存在")
        if "name" in data:
            if not isinstance(data["name"], str) or not data["name"].strip():
                raise HTTPException(status_code=400, detail="模板名称无效")
            template.name = data["name"].strip()
        if "content" in data:
            if not isinstance(data["content"], str):
                raise HTTPException(status_code=400, detail="模板内容无效")
            template.content = data["content"]
        template.updated_at = datetime.now(timezone.utc)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise HTTPException(
                status_code=409, detail="模板名称已存在"
            ) from None
        session.refresh(template)
        return _prompt_json(template)


@router.delete("/prompt-templates/{template_id}")
async def delete_prompt_template(template_id: str, request: Request) -> dict:
    with _state(request).sessions() as session:
        template = session.get(PromptTemplate, template_id)
        if template is None:
            raise HTTPException(status_code=404, detail="模板不存在")
        if template.is_builtin:
            raise HTTPException(status_code=409, detail="内置模板不可删除")
        session.delete(template)
        session.commit()
    return {"ok": True}


@router.post("/jobs")
async def submit_job(request: Request) -> dict:
    state = _state(request)
    try:
        form = await request.form(
            max_files=100,
            max_fields=100,
            max_part_size=state.settings.max_upload_mb * 1024 * 1024,
        )
    except Exception:
        raise HTTPException(status_code=400, detail="提交内容无效") from None

    files = form.getlist("files") + form.getlist("files[]")
    urls_raw = form.get("urls", "[]")
    if isinstance(urls_raw, list):
        urls_raw = urls_raw[0] if urls_raw else "[]"
    try:
        urls = json.loads(str(urls_raw))
    except (json.JSONDecodeError, TypeError):
        raise HTTPException(
            status_code=400, detail="urls 必须为 JSON 数组"
        ) from None
    if not isinstance(urls, list) or any(
        not isinstance(item, dict) for item in urls
    ):
        raise HTTPException(status_code=400, detail="urls 必须为 JSON 数组")
    if not files and not urls:
        raise HTTPException(
            status_code=400, detail="至少提交一个文件或课件 URL"
        )

    upload_limit = state.settings.max_upload_mb * 1024 * 1024
    parsed_files: list[tuple[str, str, bytes]] = []
    total_size = 0
    for upload in files:
        filename = safe_filename(getattr(upload, "filename", "") or "")
        suffix = Path(filename).suffix.lower()
        source_type = {
            ".pptx": "pptx",
            ".html": "html",
            ".htm": "html",
            ".zip": "zip",
        }.get(suffix)
        if source_type is None:
            raise HTTPException(
                status_code=415, detail="仅支持 pptx、html、zip"
            )
        content = await upload.read(upload_limit + 1)
        total_size += len(content)
        if len(content) > upload_limit or total_size > upload_limit:
            raise HTTPException(status_code=413, detail="上传文件超过大小限制")
        parsed_files.append((filename, source_type, content))

    validated_urls: list[tuple[str, str, str]] = []
    shared_cookie = form.get("shared_cookie", "")
    if not isinstance(shared_cookie, str):
        shared_cookie = ""
    for item in urls:
        raw_url = item.get("url")
        if not isinstance(raw_url, str):
            raise HTTPException(status_code=400, detail="课件 URL 无效")
        url = _validate_courseware_url(raw_url, state.settings.allowed_hosts)
        cookie = item.get("cookie") or shared_cookie
        if not isinstance(cookie, str):
            raise HTTPException(status_code=400, detail="Cookie 格式无效")
        parsed = urlsplit(url)
        display_name = safe_filename(
            Path(parsed.path).name or parsed.hostname or "课件链接"
        )
        validated_urls.append((url, display_name, cookie))

    await form.close()
    template_id = str(form.get("prompt_template_id") or "").strip() or None
    prompt_text = str(form.get("prompt_text") or "")
    cookie_entries: list[tuple[str, str]] = []
    with state.sessions() as session:
        if template_id:
            template = session.get(PromptTemplate, template_id)
            if template is None:
                raise HTTPException(status_code=400, detail="审核模板不存在")
            if not prompt_text:
                prompt_text = template.content
        job_id = new_id()
        title = (
            str(form.get("title") or "课件审核").strip()[:255] or "课件审核"
        )
        job = ReviewJob(
            id=job_id,
            title=title,
            prompt_text=prompt_text,
            prompt_template_id=template_id,
            ocr_model=str(
                form.get("ocr_model") or state.settings.default_ocr_model
            ),
            review_model=str(
                form.get("review_model") or state.settings.default_review_model
            ),
            status="queued",
        )
        session.add(job)
        session.flush()
        for filename, source_type, content in parsed_files:
            courseware_id = new_id()
            extension = Path(filename).suffix.lower()
            key = f"jobs/{job_id}/{courseware_id}/original{extension}"
            await asyncio.to_thread(state.storage.put, key, content)
            session.add(
                Courseware(
                    id=courseware_id,
                    job_id=job_id,
                    source_type=source_type,
                    display_name=filename,
                    original_object_key=key,
                    status="queued",
                )
            )
        for url, display_name, cookie in validated_urls:
            courseware_id = new_id()
            session.add(
                Courseware(
                    id=courseware_id,
                    job_id=job_id,
                    source_type="url",
                    display_name=display_name,
                    source_url=url,
                    status="queued",
                )
            )
            cookie_entries.append((courseware_id, cookie))
        session.commit()
    for courseware_id, cookie in cookie_entries:
        state.cookies.put(courseware_id, cookie)
    state.queue.put_nowait(job_id)
    return {"job_id": job_id}


def _job_summaries(session: Session, jobs: list[ReviewJob]) -> list[dict]:
    job_ids = [job.id for job in jobs]
    courseware_counts = {
        job_id: (total, completed)
        for job_id, total, completed in session.execute(
            select(
                Courseware.job_id,
                func.count(),
                func.sum(
                    case(
                        (
                            Courseware.status.in_(
                                ["done", "failed", "partial"]
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
            )
            .where(Courseware.job_id.in_(job_ids))
            .group_by(Courseware.job_id)
        )
    }
    issue_counts = dict(
        session.execute(
            select(Issue.job_id, func.count())
            .where(Issue.job_id.in_(job_ids))
            .group_by(Issue.job_id)
        ).all()
    )
    results = []
    for job in jobs:
        total, completed = courseware_counts.get(job.id, (0, 0))
        results.append(
            {
                **_job_json(job),
                "courseware_count": total,
                "issue_count": issue_counts.get(job.id, 0),
                "progress": {
                    "status": job.status,
                    "completed": completed,
                    "total": total,
                },
            }
        )
    return results


@router.get("/jobs")
async def list_jobs(
    request: Request, limit: int = 50, offset: int = 0
) -> dict:
    if not 1 <= limit <= 200 or offset < 0:
        raise HTTPException(status_code=400, detail="limit 或 offset 无效")
    state = _state(request)
    with state.sessions() as session:
        jobs = session.scalars(
            select(ReviewJob)
            .where(ReviewJob.deleted.is_(False))
            .order_by(ReviewJob.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
        total = (
            session.scalar(
                select(func.count())
                .select_from(ReviewJob)
                .where(ReviewJob.deleted.is_(False))
            )
            or 0
        )
        items = _job_summaries(session, jobs)
    for item in items:
        item["progress"] = (
            await state.progress.get(item["id"]) or item["progress"]
        )
    return {"items": items, "total": total}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, request: Request) -> dict:
    state = _state(request)
    with state.sessions() as session:
        job = session.get(ReviewJob, job_id)
        if job is None or job.deleted:
            raise HTTPException(status_code=404, detail="任务不存在")
        coursewares = session.scalars(
            select(Courseware)
            .where(Courseware.job_id == job_id)
            .order_by(Courseware.display_name)
        ).all()
        counts = {
            courseware.id: session.scalar(
                select(func.count())
                .select_from(Page)
                .where(Page.courseware_id == courseware.id)
            )
            or 0
            for courseware in coursewares
        }
        result = _job_summaries(session, [job])[0]
        result["coursewares"] = [
            {
                **_courseware_json(courseware),
                "page_count_saved": counts[courseware.id],
            }
            for courseware in coursewares
        ]
    result["progress"] = await state.progress.get(job_id) or result["progress"]
    return result


@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: str, request: Request) -> dict:
    state = _state(request)
    body = await request.body()
    retry_data: dict = {}
    if body:
        try:
            retry_data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(
                status_code=400, detail="请求格式无效"
            ) from None
        if not isinstance(retry_data, dict):
            raise HTTPException(status_code=400, detail="请求格式无效")
    shared_cookie = retry_data.get("shared_cookie", "")
    cookie_map = retry_data.get("cookies", {})
    if not isinstance(shared_cookie, str) or not isinstance(cookie_map, dict):
        raise HTTPException(status_code=400, detail="重试 Cookie 参数无效")
    with state.sessions() as session:
        job = session.get(ReviewJob, job_id)
        if job is None or job.deleted:
            raise HTTPException(status_code=404, detail="任务不存在")
        if job.status in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="任务仍在执行中")
        coursewares = session.scalars(
            select(Courseware).where(Courseware.job_id == job_id)
        ).all()
        retry_cookies: list[tuple[str, str]] = []
        for courseware in coursewares:
            if courseware.status != "done":
                if courseware.source_type == "url":
                    cookie = cookie_map.get(courseware.id) or shared_cookie
                    if not isinstance(cookie, str) or not cookie:
                        raise HTTPException(
                            status_code=400,
                            detail="重试 URL 课件时需重新提供 Cookie",
                        )
                    retry_cookies.append((courseware.id, cookie))
                courseware.status = "queued"
                courseware.error = None
                for page in courseware.pages:
                    if page.status != "done":
                        page.status = "queued"
                        page.error = None
        job.status = "queued"
        job.error = None
        job.finished_at = None
        session.commit()
    for courseware_id, cookie in retry_cookies:
        state.cookies.put(courseware_id, cookie)
    state.queue.put_nowait(job_id)
    return {"job_id": job_id, "status": "queued"}


@router.delete("/jobs/{job_id}")
async def delete_job(job_id: str, request: Request) -> dict:
    state = _state(request)
    with state.sessions() as session:
        job = session.get(ReviewJob, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        courseware_ids = list(
            session.scalars(
                select(Courseware.id).where(Courseware.job_id == job_id)
            ).all()
        )
        job.deleted = True
        session.commit()
    state.cookies.delete_job(courseware_ids)
    return {"ok": True}


@router.get("/coursewares/{courseware_id}/pages")
async def list_pages(courseware_id: str, request: Request) -> dict:
    state = _state(request)
    with state.sessions() as session:
        courseware = session.get(Courseware, courseware_id)
        if courseware is None:
            raise HTTPException(status_code=404, detail="课件不存在")
        pages = session.scalars(
            select(Page)
            .where(Page.courseware_id == courseware_id)
            .order_by(Page.index)
        ).all()
        items = []
        for page in pages:
            issue_count = (
                session.scalar(
                    select(func.count())
                    .select_from(Issue)
                    .where(Issue.page_id == page.id)
                )
                or 0
            )
            items.append(
                {
                    "id": page.id,
                    "index": page.index,
                    "width": page.width,
                    "height": page.height,
                    "thumb_url": f"/api/pages/{page.id}/image?kind=thumb",
                    "issue_count": issue_count,
                    "confirmed_count": session.scalar(
                        select(func.count())
                        .select_from(Issue)
                        .where(
                            Issue.page_id == page.id,
                            Issue.confirm_state == "confirmed",
                        )
                    )
                    or 0,
                    "status": page.status,
                    "error": page.error,
                    "warnings": _page_warnings(page),
                    "render_warning": _render_warning(_page_warnings(page)),
                }
            )
        return {"items": items, "total": len(items)}


@router.get("/pages/{page_id}")
async def get_page(page_id: str, request: Request) -> dict:
    state = _state(request)
    with state.sessions() as session:
        page = session.get(Page, page_id)
        if page is None:
            raise HTTPException(status_code=404, detail="页面不存在")
        issues = session.scalars(
            select(Issue).where(Issue.page_id == page_id).order_by(Issue.seq)
        ).all()
        courseware = session.get(Courseware, page.courseware_id)
        job = session.get(ReviewJob, courseware.job_id)
        warnings = _page_warnings(page)
        review_models = (page.review_raw or {}).get("review_models")
        if not isinstance(review_models, dict):
            review_models = {
                "primary": job.review_model,
                "secondary": state.settings.second_review_model,
            }
        return {
            "id": page.id,
            "courseware_id": page.courseware_id,
            "index": page.index,
            "width": page.width,
            "height": page.height,
            "image_url": f"/api/pages/{page.id}/image?kind=original",
            "annotated_image_url": (
                f"/api/pages/{page.id}/image?kind=annotated"
            ),
            "source_text": page.source_text,
            "ocr_result": page.ocr_result,
            "review_raw": page.review_raw,
            "status": page.status,
            "error": page.error,
            "warnings": warnings,
            "render_warning": _render_warning(warnings),
            "review_models": review_models,
            "issues": [_issue_json(issue) for issue in issues],
        }


@router.post("/pages/{page_id}/rereview")
async def rereview_page(page_id: str, request: Request) -> dict:
    body = await request.body()
    prompt_text = None
    if body:
        data = await _request_json(request)
        if "prompt_text" in data and not isinstance(data["prompt_text"], str):
            raise HTTPException(status_code=400, detail="审核要求格式无效")
        prompt_text = data.get("prompt_text")
    try:
        return await _state(request).worker.rereview_page(page_id, prompt_text)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/pages/{page_id}/image")
async def page_image(
    page_id: str, request: Request, kind: str = "original"
) -> Response:
    state = _state(request)
    if kind not in {"original", "annotated", "thumb"}:
        raise HTTPException(status_code=400, detail="kind 无效")
    with state.sessions() as session:
        page = session.get(Page, page_id)
        if page is None:
            raise HTTPException(status_code=404, detail="页面不存在")
        key = {
            "original": page.image_key,
            "annotated": page.annotated_image_key,
            "thumb": page.thumb_key,
        }[kind]
        if not key:
            raise HTTPException(status_code=404, detail="图片不存在")
        key = str(key)
    if state.storage.provider == "cos":
        return RedirectResponse(
            state.storage.presigned_url(key, expires_s=300), status_code=302
        )
    local_path = state.storage.local_path(key)
    if not local_path.is_file():
        raise HTTPException(status_code=404, detail="图片不存在")
    media_type = "image/jpeg" if kind == "thumb" else "image/png"
    return FileResponse(local_path, media_type=media_type)


@router.patch("/issues/{issue_id}")
async def update_issue(issue_id: str, request: Request) -> dict:
    payload = await _request_json(request)
    with _state(request).sessions() as session:
        issue = session.get(Issue, issue_id)
        if issue is None:
            raise HTTPException(status_code=404, detail="问题不存在")
        data = _validated_issue_fields(payload, issue.category)
        page = session.get(Page, issue.page_id)
        if page is None or page.status != "done":
            raise HTTPException(status_code=409, detail="页面尚未完成审核")
        for field, value in data.items():
            if (
                field in ISSUE_CONTENT_FIELDS
                and getattr(issue, field) != value
            ):
                issue.edited_by_user = True
            setattr(issue, field, value)
        issue.updated_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(issue)
        return _issue_json(issue)


@router.post("/pages/{page_id}/issues", status_code=201)
async def create_issue(page_id: str, request: Request) -> dict:
    data = _validated_issue_fields(await _request_json(request))
    if not data.get("problem", "").strip():
        raise HTTPException(status_code=400, detail="问题说明为必填项")
    with _state(request).sessions() as session:
        page = session.get(Page, page_id)
        if page is None:
            raise HTTPException(status_code=404, detail="页面不存在")
        if page.status != "done":
            raise HTTPException(status_code=409, detail="页面尚未完成审核")
        courseware = session.get(Courseware, page.courseware_id)
        seq = (
            session.scalar(
                select(func.max(Issue.seq)).where(Issue.page_id == page_id)
            )
            or 0
        )
        issue = Issue(
            id=new_id(),
            page_id=page_id,
            courseware_id=courseware.id,
            job_id=courseware.job_id,
            seq=seq + 1,
            category=data.pop("category", "其他"),
            severity=data.pop("severity", "medium"),
            source="manual",
            sources=["manual"],
            confidence=0.5,
            edited_by_user=True,
            bbox=None,
            bbox_source="none",
            **data,
        )
        session.add(issue)
        session.commit()
        session.refresh(issue)
        return _issue_json(issue)


@router.post("/issues/bulk")
async def bulk_update_issues(request: Request) -> dict:
    data = await _request_json(request)
    issue_ids = data.get("issue_ids")
    confirm_state = data.get("confirm_state")
    if "reviewer_note" in data:
        _validated_issue_fields({"reviewer_note": data["reviewer_note"]})
    if not isinstance(confirm_state, str):
        raise HTTPException(status_code=400, detail="confirm_state 无效")
    if confirm_state in {"confirm", "ignore"}:
        confirm_state = {"confirm": "confirmed", "ignore": "ignored"}[
            confirm_state
        ]
    if (
        not isinstance(issue_ids, list)
        or any(not isinstance(item, str) for item in issue_ids)
        or confirm_state not in {"confirmed", "ignored"}
    ):
        raise HTTPException(status_code=400, detail="批量问题更新参数无效")
    with _state(request).sessions() as session:
        issues = session.scalars(
            select(Issue).where(Issue.id.in_(issue_ids))
        ).all()
        for issue in issues:
            issue.confirm_state = confirm_state
            issue.updated_at = datetime.now(timezone.utc)
            if isinstance(data.get("reviewer_note"), str):
                issue.reviewer_note = data["reviewer_note"]
        session.commit()
    return {"updated": len(issues)}


@router.get("/jobs/{job_id}/export/issues.csv")
async def export_csv(
    job_id: str, request: Request, only_confirmed: bool = False
) -> StreamingResponse:
    state = _state(request)
    with state.sessions() as session:
        job = session.get(ReviewJob, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        data = issues_csv(
            session,
            job_id,
            only_confirmed=only_confirmed,
            verbose=state.settings.export_csv_verbose,
        )
    return StreamingResponse(
        iter([data]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{job_id}-issues.csv"'
            )
        },
    )


@router.get("/jobs/{job_id}/export/images.zip")
def export_images(
    job_id: str, request: Request, only_confirmed: bool = False
) -> StreamingResponse:
    state = _state(request)
    with state.sessions() as session:
        if session.get(ReviewJob, job_id) is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        zip_path = build_images_zip(
            session,
            job_id,
            state.storage,
            state.settings.data_dir,
            only_confirmed=only_confirmed,
        )
    return StreamingResponse(
        file_chunks(zip_path),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{job_id}-images.zip"'
            )
        },
    )
