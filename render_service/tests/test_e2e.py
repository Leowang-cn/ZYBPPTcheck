"""Real uvicorn + httpx acceptance, run on the Windows host or in Docker."""

from __future__ import annotations
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import httpx
import pytest


def test_live_service():
    examples = Path(os.environ.get("EXAMPLE_DIR", "/nonexistent"))
    pptx = next(examples.glob("*.pptx"), None)
    html = examples / "瓜豆原理双页演示-动态背景风格.html"
    if pptx is None or not html.exists():
        pytest.skip("Set EXAMPLE_DIR to run live service acceptance")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    environment = {**os.environ, "RENDER_TOKEN": token}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "render_service.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-access-log",
        ],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    logs = b""
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=600, trust_env=False
        ) as client:
            for _ in range(200):
                try:
                    if client.get("/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if process.poll() is not None:
                    pytest.fail("uvicorn exited before readiness")
                time.sleep(0.1)
            else:
                pytest.fail("uvicorn readiness timeout")
            for endpoint in ("/render/pptx", "/render/html", "/render/courseware"):
                assert client.post(endpoint).status_code == 401
                assert (
                    client.post(
                        endpoint,
                        headers={
                            "Authorization": f"Bearer {secrets.token_urlsafe(8)}"
                        },
                    ).status_code
                    == 401
                )
            headers = {"Authorization": f"Bearer {token}"}
            with pptx.open("rb") as stream:
                response = client.post(
                    "/render/pptx", files={"file": (pptx.name, stream)}, headers=headers
                )
            assert response.status_code == 200, response.text[:200]
            assert len(response.json()["pages"]) == 17
            with html.open("rb") as stream:
                response = client.post(
                    "/render/html", files={"file": (html.name, stream)}, headers=headers
                )
            assert response.status_code == 200, response.text[:200]
            assert len(response.json()["pages"]) == 2
            marker = secrets.token_urlsafe(24)
            invalid = client.post(
                "/render/courseware",
                json={"url": "file:///bad", "cookie": marker},
                headers=headers,
            )
            assert invalid.status_code == 403
            assert marker not in invalid.text
            print(
                "LIVE: uvicorn /health=200; missing/wrong token=401; /render/pptx=200 (17 pages); /render/html=200 (2 pages)"
            )
    finally:
        process.terminate()
        try:
            logs = process.communicate(timeout=15)[0]
        except subprocess.TimeoutExpired:
            process.kill()
            logs = process.communicate()[0]
        assert token.encode() not in logs
        if "marker" in locals():
            assert marker.encode() not in logs
