"""Editorial issue APIs and a complete FakeLLM review/export workflow."""

import base64
import csv
import time
import zipfile
from dataclasses import replace
from io import BytesIO, StringIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.config import Settings
from backend.export import CSV_HEADERS
from backend.main import create_app
from backend.models import Courseware, Issue, Page, ReviewJob


def _settings(tmp_path):
    return Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "DATABASE_URL": f"sqlite:///{tmp_path / 'data' / 'app.sqlite'}",
            "STORAGE_PROVIDER": "local",
            "DEFAULT_OCR_MODEL": "fake-ocr",
            "DEFAULT_REVIEW_MODEL": "fake-review",
        },
        tmp_path / "missing.env",
    )


@pytest.fixture
def issue_client(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        with app.state.sessions() as session:
            session.add(
                ReviewJob(id="job", title="Editorial review", status="done")
            )
            session.flush()
            session.add(
                Courseware(
                    id="courseware",
                    job_id="job",
                    source_type="pptx",
                    display_name="lesson.pptx",
                    page_count=1,
                    status="done",
                )
            )
            session.flush()
            session.add(
                Page(
                    id="page",
                    courseware_id="courseware",
                    index=1,
                    width=320,
                    height=180,
                    image_key="page.png",
                    thumb_key="thumb.jpg",
                    status="done",
                )
            )
            session.flush()
            session.add(
                Issue(
                    id="issue",
                    page_id="page",
                    courseware_id="courseware",
                    job_id="job",
                    seq=1,
                    category="其他",
                    severity="low",
                    original_text="原文",
                    problem="原始问题",
                    reason="原始原因",
                    suggestion="原始建议",
                    confirm_state="pending",
                )
            )
            session.commit()
        yield client


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"category": "未知类型"},
        {"severity": "critical"},
        {"confirm_state": "yes"},
        {"source": "manual"},
        {"edited_by_user": True},
        {"bbox": [[1, 2, 3, 4]]},
        {"category": None},
        {"severity": []},
        {"original_text": None},
        {"problem": 123},
        {"reason": {}},
        {"suggestion": False},
        {"reviewer_note": []},
        {"confirm_state": {"state": "confirmed"}},
        {"suggestion": "不得部分保存", "category": "未知类型"},
    ],
)
def test_patch_rejects_invalid_fields_without_changing_issue(
    issue_client, payload
):
    before = issue_client.get("/api/pages/page").json()["issues"][0]
    response = issue_client.patch("/api/issues/issue", json=payload)
    assert response.status_code == 400
    after = issue_client.get("/api/pages/page").json()["issues"][0]
    assert after == before


@pytest.mark.parametrize(
    "field",
    [
        "category",
        "severity",
        "original_text",
        "problem",
        "reason",
        "suggestion",
        "confirm_state",
        "reviewer_note",
    ],
)
def test_patch_and_manual_issue_reject_fields_over_2000(issue_client, field):
    value = "字" * 2001
    assert (
        issue_client.patch(
            "/api/issues/issue", json={field: value}
        ).status_code
        == 400
    )
    assert (
        issue_client.post(
            "/api/pages/page/issues",
            json={"problem": "手工问题", field: value},
        ).status_code
        == 400
    )
    assert len(issue_client.get("/api/pages/page").json()["issues"]) == 1


def test_patch_accepts_text_limit_and_distinguishes_content_edits(
    issue_client,
):
    assert (
        issue_client.get("/api/pages/page").json()["issues"][0][
            "edited_by_user"
        ]
        is False
    )
    for state in ("confirmed", "ignored", "pending"):
        response = issue_client.patch(
            "/api/issues/issue",
            json={
                "confirm_state": state,
                "reviewer_note": "复核备注",
            },
        )
        assert response.status_code == 200
        assert response.json()["confirm_state"] == state
        assert response.json()["edited_by_user"] is False
    unchanged = issue_client.patch(
        "/api/issues/issue",
        json={"problem": "原始问题", "reviewer_note": None},
    ).json()
    assert unchanged["reviewer_note"] is None
    assert unchanged["edited_by_user"] is False
    text = "字" * 2000
    updated = issue_client.patch(
        "/api/issues/issue",
        json={
            "original_text": text,
            "problem": text,
            "reason": text,
            "suggestion": text,
            "reviewer_note": text,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["edited_by_user"] is True
    for field in (
        "original_text",
        "problem",
        "reason",
        "suggestion",
        "reviewer_note",
    ):
        assert updated.json()[field] == text
    assert updated.json()["source"] == "model"


@pytest.mark.parametrize(
    "category",
    [
        "错别字",
        "标点与格式",
        "知识性错误",
        "题答一致性",
        "其他",
    ],
)
def test_patch_accepts_known_categories(issue_client, category):
    response = issue_client.patch(
        "/api/issues/issue", json={"category": category}
    )
    assert response.status_code == 200
    assert response.json()["category"] == category


@pytest.mark.parametrize("severity", ["high", "medium", "low"])
def test_patch_accepts_severity_levels(issue_client, severity):
    response = issue_client.patch(
        "/api/issues/issue", json={"severity": severity}
    )
    assert response.status_code == 200
    assert response.json()["severity"] == severity


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"problem": ""},
        {"problem": "  "},
        {"problem": None},
        {"problem": "问题", "category": "未知类型"},
        {"problem": "问题", "severity": "critical"},
        {"problem": "问题", "original_text": None},
        {"problem": "问题", "source": "model"},
    ],
)
def test_manual_issue_rejects_invalid_body(issue_client, payload):
    assert (
        issue_client.post("/api/pages/page/issues", json=payload).status_code
        == 400
    )
    assert len(issue_client.get("/api/pages/page").json()["issues"]) == 1


def test_manual_issue_defaults_and_page_ownership(issue_client):
    for seq in (2, 3):
        response = issue_client.post(
            "/api/pages/page/issues", json={"problem": f"手工问题 {seq}"}
        )
        assert response.status_code == 201
        issue = response.json()
        assert issue["seq"] == seq
        assert issue["page_id"] == "page"
        assert issue["courseware_id"] == "courseware"
        assert issue["job_id"] == "job"
        assert issue["category"] == "其他"
        assert issue["severity"] == "medium"
        assert issue["source"] == "manual"
        assert issue["sources"] == ["manual"]
        assert issue["confidence"] == 0.5
        assert issue["evidence"] is None
        assert issue["edited_by_user"] is True
        assert issue["confirm_state"] == "pending"
        assert issue["bbox"] is None
        assert issue["bbox_source"] == "none"
    assert (
        issue_client.patch(
            "/api/issues/missing", json={"problem": "问题"}
        ).status_code
        == 404
    )
    assert (
        issue_client.post(
            "/api/pages/missing/issues", json={"problem": "问题"}
        ).status_code
        == 404
    )
    with issue_client.app.state.sessions() as session:
        session.get(Page, "page").status = "running"
        session.commit()
    assert (
        issue_client.post(
            "/api/pages/page/issues", json={"problem": "问题"}
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "warning, expected_warning",
    [
        ("MathType object may render differently", True),
        ("检测到公式重叠风险", True),
        ("formula_overlap_risk", True),
        ("ordinary rendering notice", False),
    ],
)
def test_page_exposes_render_warnings_without_hiding_issues(
    issue_client, warning, expected_warning
):
    with issue_client.app.state.sessions() as session:
        page = session.get(Page, "page")
        page.source_text = {"render_warnings": [warning]}
        page.review_raw = {
            "warnings": [warning],
            "review_models": {"primary": "actual-a", "secondary": "actual-b"},
        }
        issue = session.get(Issue, "issue")
        issue.sources = ["qwen3.6-plus", "qwen3.7-max"]
        issue.confidence = 0.1
        issue.evidence = "前后页的性质编号不一致"
        session.commit()
    page = issue_client.get("/api/pages/page").json()
    assert page["warnings"] == [warning]
    message = (
        "该页含公式对象，转换后可能有排版失真，请对照原课件核对"
        if expected_warning
        else ""
    )
    assert page["render_warning"] == message
    assert len(page["issues"]) == 1
    assert page["issues"][0]["sources"] == ["qwen3.6-plus", "qwen3.7-max"]
    assert page["issues"][0]["confidence"] == 0.1
    assert page["issues"][0]["evidence"] == "前后页的性质编号不一致"
    assert page["review_models"] == {
        "primary": "actual-a",
        "secondary": "actual-b",
    }
    listing = issue_client.get("/api/coursewares/courseware/pages").json()
    assert listing["items"][0]["render_warning"] == message
    assert listing["items"][0]["issue_count"] == 1


def _csv_rows(response):
    assert response.status_code == 200
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0] == CSV_HEADERS
    assert all(len(row) == 6 for row in rows)
    return rows


def test_submit_edit_add_confirm_and_export_workflow(monkeypatch, tmp_path):
    image = Image.new("RGB", (320, 180), "white")
    output = BytesIO()
    image.save(output, format="PNG")
    original_png = output.getvalue()

    async def render_file(self, filename, content):
        return {
            "pages": [
                {
                    "index": 1,
                    "png_base64": base64.b64encode(original_png).decode(
                        "ascii"
                    ),
                    "source_text": {"kind": "pptx", "blocks": []},
                }
            ],
            "meta": {},
        }

    monkeypatch.setattr(
        "backend.pipeline.worker.RenderClient.render_file", render_file
    )
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        submitted = client.post(
            "/api/jobs",
            files={
                "files": (
                    "lesson.pptx",
                    b"fake-pptx",
                    "application/octet-stream",
                )
            },
            data={"title": "人工复核验收", "urls": "[]"},
        )
        assert submitted.status_code == 200
        job_id = submitted.json()["job_id"]
        deadline = time.monotonic() + 5
        while True:
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in {"done", "partial", "failed"}:
                break
            assert time.monotonic() < deadline, job
            time.sleep(0.01)
        assert job["status"] == "done"
        courseware_id = job["coursewares"][0]["id"]
        pages_url = f"/api/coursewares/{courseware_id}/pages"
        page = client.get(pages_url).json()["items"][0]
        assert page["issue_count"] == 1
        assert page["confirmed_count"] == 0
        page_url = f"/api/pages/{page['id']}"
        issue = client.get(page_url).json()["issues"][0]
        assert issue["source"] == "model"
        assert issue["edited_by_user"] is False
        assert issue["bbox"]

        edited_fields = {
            "category": "知识性错误",
            "severity": "high",
            "original_text": "编辑后的原文",
            "problem": "编辑后的问题说明",
            "reason": "编辑后的原因",
            "suggestion": "编辑后的建议",
            "confirm_state": "pending",
            "reviewer_note": "教研员复核备注",
        }
        patched = client.patch(
            f"/api/issues/{issue['id']}", json=edited_fields
        )
        assert patched.status_code == 200
        for field, value in edited_fields.items():
            assert patched.json()[field] == value
        assert patched.json()["edited_by_user"] is True
        assert patched.json()["bbox"] == issue["bbox"]

        manual_fields = {
            "category": "标点与格式",
            "severity": "medium",
            "original_text": "手动原文",
            "problem": "手动新增的问题",
            "reason": "人工核对",
            "suggestion": "手动建议",
            "confirm_state": "pending",
            "reviewer_note": "整页版式",
        }
        created = client.post(f"{page_url}/issues", json=manual_fields)
        assert created.status_code == 201
        manual = created.json()
        assert manual["source"] == "manual"
        assert manual["bbox"] is None
        assert manual["seq"] == issue["seq"] + 1
        assert len(client.get(page_url).json()["issues"]) == 2

        confirmed = client.patch(
            f"/api/issues/{issue['id']}", json={"confirm_state": "confirmed"}
        )
        assert confirmed.json()["confirm_state"] == "confirmed"
        badges = client.get(pages_url).json()["items"][0]
        assert badges["issue_count"] == 2
        assert badges["confirmed_count"] == 1
        listing = client.get("/api/jobs").json()["items"][0]
        assert listing["courseware_count"] == 1
        assert listing["issue_count"] == 2
        assert listing["progress"] == {
            "status": "done",
            "completed": 1,
            "total": 1,
        }

        export_prefix = f"/api/jobs/{job_id}/export"
        rows = _csv_rows(client.get(f"{export_prefix}/issues.csv"))
        assert rows[1] == [
            "lesson.pptx",
            "1",
            "知识性错误",
            "编辑后的问题说明",
            "编辑后的建议",
            "是",
        ]
        assert rows[2] == [
            "lesson.pptx",
            "1",
            "标点与格式",
            "手动新增的问题",
            "手动建议",
            "否",
        ]
        assert (
            len(
                _csv_rows(
                    client.get(
                        f"{export_prefix}/issues.csv?only_confirmed=true"
                    )
                )
            )
            == 2
        )
        app.state.settings = replace(
            app.state.settings, export_csv_verbose=True
        )
        verbose = _csv_rows(client.get(f"{export_prefix}/issues.csv"))
        assert verbose[1][3] == (
            "原文：编辑后的原文；问题：编辑后的问题说明；原因：编辑后的原因"
        )

        archive_response = client.get(f"{export_prefix}/images.zip")
        assert archive_response.status_code == 200
        with zipfile.ZipFile(BytesIO(archive_response.content)) as archive:
            assert archive.namelist() == [
                "lesson.pptx/原图/001.png",
                "lesson.pptx/标注图/001.png",
            ]
            assert archive.read("lesson.pptx/原图/001.png") == original_png
            with Image.open(
                BytesIO(archive.read("lesson.pptx/标注图/001.png"))
            ) as marked:
                assert marked.size == (320, 180)
                assert marked.getpixel((100, 40)) != (255, 255, 255)
        assert not list(
            app.state.settings.data_dir.glob("review-images-*.zip")
        )


def test_existing_model_category_can_be_preserved_when_editing(issue_client):
    with issue_client.app.state.sessions() as session:
        issue = session.get(Issue, "issue")
        issue.category = "模型细分类别"
        session.commit()
    result = issue_client.patch(
        "/api/issues/issue",
        json={
            "category": "模型细分类别",
            "problem": "教研员修改后的问题",
        },
    )
    assert result.status_code == 200
    assert result.json()["category"] == "模型细分类别"
