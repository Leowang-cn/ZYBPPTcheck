"""Regression coverage for editable issues and existing SQLite data."""

import csv
import io
import zipfile

from PIL import Image
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from backend.annotate import annotate_image
from backend.db import create_database
from backend.export import CSV_HEADERS, build_images_zip, issues_csv
from backend.models import Base, Courseware, Issue, Page, ReviewJob
from backend.storage import LocalStorage


def _png_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (200, 160), "white").save(output, format="PNG")
    return output.getvalue()


def _add_page(session: Session) -> Page:
    job = ReviewJob(id="job", title="人工复核", status="done")
    courseware = Courseware(
        id="courseware",
        job_id=job.id,
        source_type="pptx",
        display_name="课件.pptx",
        page_count=1,
    )
    session.add_all([job, courseware])
    session.flush()
    page = Page(
        id="page",
        courseware_id=courseware.id,
        index=1,
        width=200,
        height=160,
        image_key="original.png",
        annotated_image_key="stale.png",
        thumb_key="thumb.jpg",
        status="done",
    )
    session.add(page)
    session.flush()
    return page


def _issue(sequence: int = 1, **values) -> Issue:
    data = {
        "id": f"issue-{sequence}",
        "page_id": "page",
        "courseware_id": "courseware",
        "job_id": "job",
        "seq": sequence,
        "category": "其他",
        "problem": "原始问题",
        "suggestion": "原始建议",
    }
    data.update(values)
    return Issue(**data)


def test_startup_migration_preserves_legacy_rows_and_is_idempotent(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'legacy.sqlite'}"
    legacy_engine = create_engine(database_url)
    Base.metadata.create_all(legacy_engine)
    with Session(legacy_engine) as session:
        _add_page(session)
        session.add(_issue())
        session.commit()
    # Reproduce the schema from before editing metadata was introduced.
    with legacy_engine.begin() as connection:
        for name in ("sources", "confidence", "evidence"):
            connection.exec_driver_sql(f"ALTER TABLE issue DROP COLUMN {name}")
        connection.exec_driver_sql("ALTER TABLE issue DROP COLUMN source")
        connection.exec_driver_sql(
            "ALTER TABLE issue DROP COLUMN edited_by_user"
        )
    legacy_engine.dispose()

    for _ in range(2):
        engine, sessions = create_database(database_url)
        columns = {
            item["name"] for item in inspect(engine).get_columns("issue")
        }
        assert {
            "source",
            "edited_by_user",
            "sources",
            "confidence",
            "evidence",
        } <= columns
        with sessions() as session:
            issue = session.get(Issue, "issue-1")
            assert issue.source == "model"
            assert issue.edited_by_user is False
            assert issue.sources == []
            assert issue.confidence == 0.5
            assert issue.evidence is None
            assert issue.problem == "原始问题"
        engine.dispose()


def test_csv_exports_current_content_with_unchanged_six_columns(tmp_path):
    engine, sessions = create_database(f"sqlite:///{tmp_path / 'csv.sqlite'}")
    try:
        with sessions() as session:
            _add_page(session)
            issue = _issue(original_text="原文", reason="旧原因")
            session.add(issue)
            session.commit()
            issue.category = "错别字"
            issue.problem = "编辑后的问题"
            issue.reason = "编辑后的原因"
            issue.suggestion = "编辑后的建议"
            issue.edited_by_user = True
            session.commit()
            data = issues_csv(session, "job")
            assert data.startswith(b"\xef\xbb\xbf")
            rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
            assert rows == [
                CSV_HEADERS,
                [
                    "课件.pptx",
                    "1",
                    "错别字",
                    "编辑后的问题",
                    "编辑后的建议",
                    "否",
                ],
            ]
            verbose = issues_csv(session, "job", verbose=True).decode(
                "utf-8-sig"
            )
            assert "编辑后的原因" in verbose
            assert "旧原因" not in verbose
    finally:
        engine.dispose()


def test_zip_reannotates_edited_page_from_current_issues(tmp_path):
    engine, sessions = create_database(f"sqlite:///{tmp_path / 'zip.sqlite'}")
    storage = LocalStorage(tmp_path / "objects")
    original = _png_bytes()
    storage.put("original.png", original)
    storage.put("stale.png", annotate_image(original, [(1, [[5, 5, 35, 35]])]))
    current_boxes = [[110, 90, 180, 135]]
    try:
        with sessions() as session:
            _add_page(session)
            session.add(_issue(bbox=current_boxes, edited_by_user=True))
            session.add(_issue(2, source="manual", bbox=None))
            session.commit()
            archive_path = build_images_zip(session, "job", storage, tmp_path)
            try:
                with zipfile.ZipFile(archive_path) as archive:
                    assert archive.read("课件.pptx/原图/001.png") == original
                    annotated = archive.read("课件.pptx/标注图/001.png")
                    assert annotated == annotate_image(
                        original, [(1, current_boxes)]
                    )
                    with Image.open(io.BytesIO(annotated)) as image:
                        assert image.getpixel((10, 10)) == (255, 255, 255)
                        assert image.getpixel((120, 110)) != (255, 255, 255)
            finally:
                archive_path.unlink()
    finally:
        engine.dispose()


def test_manual_issue_without_bbox_regenerates_unmarked_original(tmp_path):
    engine, sessions = create_database(
        f"sqlite:///{tmp_path / 'manual.sqlite'}"
    )
    storage = LocalStorage(tmp_path / "objects")
    original = _png_bytes()
    storage.put("original.png", original)
    storage.put("stale.png", b"obsolete annotation")
    try:
        with sessions() as session:
            _add_page(session)
            session.add(_issue(source="manual", bbox=None))
            session.commit()
            archive_path = build_images_zip(session, "job", storage, tmp_path)
            try:
                with zipfile.ZipFile(archive_path) as archive:
                    annotated = archive.read("课件.pptx/标注图/001.png")
                    assert annotated == annotate_image(original, [])
            finally:
                archive_path.unlink()
    finally:
        engine.dispose()


def test_zip_only_confirmed_filters_boxes_but_keeps_original(tmp_path):
    engine, sessions = create_database(
        f"sqlite:///{tmp_path / 'confirmed.sqlite'}"
    )
    storage = LocalStorage(tmp_path / "objects")
    original = _png_bytes()
    storage.put("original.png", original)
    storage.put("stale.png", b"obsolete annotation")
    confirmed_boxes = [[25, 30, 70, 75]]
    try:
        with sessions() as session:
            _add_page(session)
            session.add(
                _issue(bbox=confirmed_boxes, confirm_state="confirmed")
            )
            session.add(_issue(2, bbox=[[120, 100, 180, 145]]))
            session.add(
                _issue(3, bbox=[[95, 10, 150, 40]], confirm_state="ignored")
            )
            session.commit()
            archive_path = build_images_zip(
                session, "job", storage, tmp_path, only_confirmed=True
            )
            try:
                with zipfile.ZipFile(archive_path) as archive:
                    assert archive.read("课件.pptx/原图/001.png") == original
                    annotated = archive.read("课件.pptx/标注图/001.png")
                    assert annotated == annotate_image(
                        original, [(1, confirmed_boxes)]
                    )
            finally:
                archive_path.unlink()
    finally:
        engine.dispose()
