"""CSV and streaming ZIP export helpers."""

from __future__ import annotations

import csv
import io
import tempfile
import zipfile
from pathlib import Path
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from .annotate import annotate_image
from .models import Courseware, Issue, Page, ReviewJob
from .storage import Storage, safe_filename


CSV_HEADERS = [
    "文件名",
    "页码",
    "问题类型",
    "问题",
    "建议修正",
    "是否人工确认",
]
CONFIRM_LABELS = {"confirmed": "是", "ignored": "已忽略", "pending": "否"}


def _spreadsheet_safe(value: str) -> str:
    if value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def issues_csv(
    session: Session,
    job_id: str,
    only_confirmed: bool = False,
    verbose: bool = False,
) -> bytes:
    query = (
        select(Issue, Courseware, Page)
        .join(Courseware, Issue.courseware_id == Courseware.id)
        .join(Page, Issue.page_id == Page.id)
        .where(Issue.job_id == job_id)
        .order_by(Courseware.display_name, Page.index, Issue.seq)
    )
    if only_confirmed:
        query = query.where(Issue.confirm_state == "confirmed")
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(CSV_HEADERS)
    for issue, courseware, page in session.execute(query):
        problem = issue.problem
        if verbose:
            problem = f"原文：{issue.original_text}；问题：{issue.problem}；"
            problem += f"原因：{issue.reason}"
        writer.writerow(
            [
                _spreadsheet_safe(courseware.display_name),
                page.index,
                _spreadsheet_safe(issue.category),
                _spreadsheet_safe(problem),
                _spreadsheet_safe(issue.suggestion),
                CONFIRM_LABELS.get(issue.confirm_state, "否"),
            ]
        )
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def build_images_zip(
    session: Session,
    job_id: str,
    storage: Storage,
    temp_dir: Path | None = None,
    only_confirmed: bool = False,
) -> Path:
    job = session.get(ReviewJob, job_id)
    if job is None:
        raise LookupError("Job not found")
    handle = tempfile.NamedTemporaryFile(
        prefix="review-images-", suffix=".zip", dir=temp_dir, delete=False
    )
    zip_path = Path(handle.name)
    handle.close()
    try:
        with zipfile.ZipFile(
            zip_path, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            coursewares = session.scalars(
                select(Courseware)
                .where(Courseware.job_id == job_id)
                .order_by(Courseware.display_name)
            ).all()
            for courseware in coursewares:
                courseware_dir = safe_filename(courseware.display_name)
                pages = session.scalars(
                    select(Page)
                    .where(Page.courseware_id == courseware.id)
                    .order_by(Page.index)
                ).all()
                for page in pages:
                    number = f"{page.index:03d}.png"
                    original_bytes = storage.read(page.image_key)
                    archive.writestr(
                        f"{courseware_dir}/原图/{number}",
                        original_bytes,
                    )
                    issues = session.scalars(
                        select(Issue)
                        .where(Issue.page_id == page.id)
                        .order_by(Issue.seq)
                    ).all()
                    regenerate = only_confirmed or any(
                        issue.edited_by_user or issue.source == "manual"
                        for issue in issues
                    )
                    if regenerate:
                        marks = [
                            (issue.seq, issue.bbox)
                            for issue in issues
                            if issue.bbox
                            and (
                                not only_confirmed
                                or issue.confirm_state == "confirmed"
                            )
                        ]
                        annotated_bytes = annotate_image(original_bytes, marks)
                    elif page.annotated_image_key:
                        annotated_bytes = storage.read(
                            page.annotated_image_key
                        )
                    else:
                        continue
                    archive.writestr(
                        f"{courseware_dir}/标注图/{number}",
                        annotated_bytes,
                    )
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    return zip_path


def file_chunks(path: Path, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(chunk_size):
                yield chunk
    finally:
        path.unlink(missing_ok=True)
