import csv
import io
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.export import CSV_HEADERS, build_images_zip, file_chunks, issues_csv
from backend.models import Base, Courseware, Issue, Page, ReviewJob
from backend.storage import LocalStorage


def test_csv_has_bom_six_columns_and_confirmation_mapping(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'export.sqlite'}")
    Base.metadata.create_all(engine)
    storage = LocalStorage(tmp_path / "objects")
    with Session(engine) as session:
        job = ReviewJob(id="job-1", title="Export", status="done")
        courseware = Courseware(
            id="cw-1",
            job_id=job.id,
            source_type="pptx",
            display_name="课件.pptx",
            page_count=2,
        )
        session.add_all([job, courseware])
        session.flush()
        states = ["confirmed", "ignored", "pending"]
        for index, state in enumerate(states, start=1):
            session.add(
                Issue(
                    id=f"issue-{index}",
                    page_id=f"page-{index}",
                    courseware_id=courseware.id,
                    job_id=job.id,
                    seq=1,
                    category="其他",
                    severity="low",
                    original_text=f"原文{index}",
                    problem="=SUM(1,1)" if index == 1 else f"问题{index}",
                    reason="原因",
                    suggestion=f"建议{index}",
                    confirm_state=state,
                    updated_at=datetime.now(timezone.utc),
                )
            )
        session.commit()

        data = issues_csv(session, job.id)
        assert data.startswith(b"\xef\xbb\xbf")
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
        assert rows[0] == CSV_HEADERS
        assert all(len(row) == 6 for row in rows)
        assert [row[-1] for row in rows[1:]] == ["是", "已忽略", "否"]
        assert rows[1][3] == "'=SUM(1,1)"
        confirmed = issues_csv(session, job.id, only_confirmed=True)
        filtered = list(csv.reader(io.StringIO(confirmed.decode("utf-8-sig"))))
        assert len(filtered) == 2

        storage.put("pages/001.png", b"original")
        storage.put("pages/annotated.png", b"annotated")
        session.add(
            Page(
                id="page-1",
                courseware_id=courseware.id,
                index=1,
                width=10,
                height=10,
                image_key="pages/001.png",
                annotated_image_key="pages/annotated.png",
                thumb_key="pages/001.jpg",
                status="done",
            )
        )
        session.commit()
        zip_path = build_images_zip(session, job.id, storage, tmp_path)
        with zipfile.ZipFile(zip_path) as archive:
            assert archive.namelist() == [
                "课件.pptx/原图/001.png",
                "课件.pptx/标注图/001.png",
            ]
            assert archive.read("课件.pptx/原图/001.png") == b"original"
        assert b"".join(file_chunks(zip_path))
        assert not zip_path.exists()
    engine.dispose()
