"""Request-boundary tests run without renderer executables."""

import asyncio
from dataclasses import replace
import io
import secrets
import socket
import zipfile
import pytest
from fastapi.testclient import TestClient
from render_service.app import app


def test_auth_upload_limits_and_secret_redaction(monkeypatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setitem(
        app.state._state,
        "settings",
        replace(app.state._state["settings"], render_token=token, max_upload_mb=1),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.post("/render/html").status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        assert (
            client.post(
                "/render/html", headers=headers, content=b"x" * (1024 * 1024 + 1)
            ).status_code
            == 413
        )
        marker = secrets.token_urlsafe(24)
        response = client.post(
            "/render/courseware",
            headers=headers,
            json={"url": "bad", "cookie": marker, "extra": marker},
        )
        assert response.status_code == 422
        assert marker not in response.text
        response = client.post(
            "/render/courseware",
            headers=headers,
            json={"url": "file:///bad", "cookie": marker},
        )
        assert response.status_code == 403
        assert marker not in response.text
        assert (
            client.post(
                "/render/html", headers=headers, files={"file": ("bad.exe", b"bad")}
            ).status_code
            == 415
        )


def test_zip_payload_no_escape(tmp_path, monkeypatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setitem(
        app.state._state,
        "settings",
        replace(app.state._state["settings"], render_token=token),
    )
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("../outside.html", "bad")
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/render/html",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("bad.zip", payload.getvalue())},
        )
    assert response.status_code == 422


@pytest.mark.parametrize("address", ["8.8.8.8", "10.32.140.51"])
@pytest.mark.parametrize("host_setting", ["allowed_hosts", "resource_hosts"])
@pytest.mark.parametrize("method", ["CONNECT", "GET"])
def test_proxy_dials_validated_ip(monkeypatch, address, host_setting, method):
    from render_service.security import BrowserNetworkPolicy
    from render_service.config import Settings

    async def exercise():
        connections = []
        queries = []
        real_open = asyncio.open_connection

        async def resolver(host, port, **kwargs):
            queries.append((host, port))
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        async def connect(host, port):
            if host == "127.0.0.1":
                return await real_open(host, port)
            connections.append((host, port))
            raise OSError("deliberately stop before external network")

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
        monkeypatch.setattr(asyncio, "open_connection", connect)
        async with BrowserNetworkPolicy(
            replace(
                Settings(allowed_hosts=(), resource_hosts=()),
                **{host_setting: ("course.example",)},
            )
        ) as policy:
            port = policy.server.sockets[0].getsockname()[1]
            for _ in range(2):
                reader, writer = await real_open("127.0.0.1", port)
                target = (
                    "course.example:443"
                    if method == "CONNECT"
                    else "http://course.example/"
                )
                writer.write(
                    f"{method} {target} HTTP/1.1\r\nHost: course.example\r\n\r\n".encode()
                )
                await writer.drain()
                assert b"403" in await reader.read(1000)
                writer.close()
                await writer.wait_closed()
        expected_port = 443 if method == "CONNECT" else 80
        assert queries == [("course.example", expected_port)] * 2
        assert connections == [(address, expected_port)] * 2

    asyncio.run(exercise())


def test_chunked_upload_body_limit(monkeypatch):
    from render_service.app import RequestGuard

    token = secrets.token_urlsafe(32)
    settings = replace(
        app.state._state.get("settings"), render_token=token, max_upload_mb=1
    )
    guard = RequestGuard(None)
    app.state._state["settings"] = settings
    messages = iter(
        [
            {"type": "http.request", "body": b"x" * 600000, "more_body": True},
            {"type": "http.request", "body": b"x" * 600000, "more_body": False},
        ]
    )
    sent = []

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        while True:
            message = await receive()
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    guard.app = inner
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/render/html",
        "headers": [(b"authorization", (f"Bearer {token}").encode())],
    }
    asyncio.run(guard(scope, receive, send))
    assert sent[0]["status"] == 413
