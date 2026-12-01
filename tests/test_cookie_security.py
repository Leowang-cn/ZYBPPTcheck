import asyncio
import json
import secrets
import threading
import time

from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.render_client import CookieInvalidError


def test_submitted_cookie_never_reaches_sqlite_logs_or_storage(
    monkeypatch, tmp_path, caplog
) -> None:
    entered = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    captured: list[str] = []

    async def blocked_render(self, url: str, cookie: str):
        attempt = len(captured)
        captured.append(cookie)
        entered[attempt].set()
        await asyncio.to_thread(release[attempt].wait, 10)
        raise CookieInvalidError()

    monkeypatch.setattr(
        "backend.pipeline.worker.RenderClient.render_url", blocked_render
    )
    cookie_value = "session=" + secrets.token_urlsafe(32)
    settings = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "DATABASE_URL": f"sqlite:///{tmp_path / 'data' / 'app.sqlite'}",
            "STORAGE_PROVIDER": "local",
            "RENDER_SERVICE_URL": "http://renderer.test",
        },
        tmp_path / "missing.env",
    )
    app = create_app(settings)
    retry_cookie = "session=" + secrets.token_urlsafe(32)
    try:
        with TestClient(app) as client:
            blocked = client.post(
                "/api/jobs",
                data={
                    "urls": json.dumps(
                    [
                        {
                            "url": "https://not-allowed.example/course",
                            "cookie": cookie_value,
                        }
                    ]
                    ),
                },
            )
            assert blocked.status_code == 400
            response = client.post(
                "/api/jobs",
                data={
                    "title": "Cookie security",
                    "urls": json.dumps(
                        [
                            {
                                "url": "https://kejian.yukework.com/course",
                                "cookie": cookie_value,
                            }
                        ]
                    ),
                },
            )
            assert response.status_code == 200
            job_id = response.json()["job_id"]
            assert entered[0].wait(10)
            assert captured[0] == cookie_value

            for database_file in (tmp_path / "data").glob("app.sqlite*"):
                assert cookie_value.encode() not in database_file.read_bytes()
            stored = b"".join(
                path.read_bytes()
                for path in (tmp_path / "data" / "objects").rglob("*")
                if path.is_file()
            )
            assert cookie_value.encode() not in stored
            assert cookie_value not in caplog.text
            assert cookie_value not in response.text
            assert job_id
            release[0].set()
            for _ in range(100):
                job = client.get(f"/api/jobs/{job_id}").json()
                if job["status"] == "failed":
                    break
                time.sleep(0.02)
            assert job["status"] == "failed"
            assert job["error"].startswith("Cookie 已失效")
            assert not app.state.cookies._values

            missing_retry_cookie = client.post(f"/api/jobs/{job_id}/retry", json={})
            assert missing_retry_cookie.status_code == 400
            retry = client.post(
                f"/api/jobs/{job_id}/retry", json={"shared_cookie": retry_cookie}
            )
            assert retry.status_code == 200
            assert entered[1].wait(10)
            assert captured[1] == retry_cookie
            for database_file in (tmp_path / "data").glob("app.sqlite*"):
                contents = database_file.read_bytes()
                assert cookie_value.encode() not in contents
                assert retry_cookie.encode() not in contents
            assert cookie_value not in caplog.text
            assert retry_cookie not in caplog.text
            release[1].set()
            for _ in range(100):
                job = client.get(f"/api/jobs/{job_id}").json()
                if job["status"] == "failed":
                    break
                time.sleep(0.02)
            assert job["status"] == "failed"
            assert not app.state.cookies._values
    finally:
        release[0].set()
        release[1].set()
