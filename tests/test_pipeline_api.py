import base64
import time
from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from backend.config import Settings
from backend.main import create_app


def png_bytes() -> bytes:
    image = Image.new("RGB", (320, 180), "white")
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_fake_pipeline_and_page_rereview(monkeypatch, tmp_path) -> None:
    page_image = png_bytes()

    async def render_file(self, filename, content):
        return {
            "pages": [
                {
                    "index": 1,
                    "png_base64": base64.b64encode(page_image).decode("ascii"),
                    "source_text": {
                        "kind": "pptx",
                        "blocks": [
                            {"text": "演示 OCR 文本", "bbox": [40, 32, 198, 54]}
                        ],
                    },
                }
            ],
            "meta": {},
        }

    monkeypatch.setattr("backend.pipeline.worker.RenderClient.render_file", render_file)
    settings = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "DATABASE_URL": f"sqlite:///{tmp_path / 'data' / 'app.sqlite'}",
            "STORAGE_PROVIDER": "local",
            "DEFAULT_OCR_MODEL": "fake-ocr",
            "DEFAULT_REVIEW_MODEL": "fake-review",
        },
        tmp_path / "missing.env",
    )

    with TestClient(create_app(settings)) as client:
        submitted = client.post(
            "/api/jobs",
            files={"files": ("test.pptx", b"pptx", "application/octet-stream")},
            data={"urls": "[]"},
        )
        assert submitted.status_code == 200
        job_id = submitted.json()["job_id"]
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in {"done", "failed", "partial"}:
                break
            time.sleep(0.02)
        assert job["status"] == "done"
        page_id = client.get(
            f"/api/coursewares/{job['coursewares'][0]['id']}/pages"
        ).json()["items"][0]["id"]
        first = client.get(f"/api/pages/{page_id}").json()
        assert first["status"] == "done"
        assert first["issues"][0]["bbox_source"] == "ocr"

        rereview = client.post(
            f"/api/pages/{page_id}/rereview", json={"prompt_text": "复查错误"}
        )
        assert rereview.status_code == 200
        assert rereview.json()["status"] == "done"
        assert rereview.json()["issues"][0]["problem"] == "FakeLLM 固定审核问题"
