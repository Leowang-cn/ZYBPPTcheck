import asyncio

import httpx
import pytest

from backend.config import Settings
from backend.render_client import CookieInvalidError, RenderClient, RenderServiceError


def make_settings(tmp_path):
    return Settings.from_env(
        {
            "DATA_DIR": str(tmp_path),
            "RENDER_SERVICE_URL": "http://renderer.test",
            "RENDER_TOKEN": "temporary-test-token",
        },
        tmp_path / "missing.env",
    )


def test_401_cookie_invalid_maps_to_explicit_task_error(monkeypatch, tmp_path) -> None:
    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            return httpx.Response(
                401,
                json={"error": "cookie_invalid"},
                request=httpx.Request(method, url),
            )

    monkeypatch.setattr("backend.render_client.httpx.AsyncClient", FakeAsyncClient)
    client = RenderClient(make_settings(tmp_path))
    with pytest.raises(CookieInvalidError, match="Cookie 已失效"):
        asyncio.run(client.render_url("https://kejian.yukework.com/course", "secret"))


def test_other_renderer_errors_map_without_echoing_body(monkeypatch, tmp_path) -> None:
    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            return httpx.Response(
                413,
                json={"error": "upload_too_large"},
                request=httpx.Request(method, url),
            )

    monkeypatch.setattr("backend.render_client.httpx.AsyncClient", FakeAsyncClient)
    client = RenderClient(make_settings(tmp_path))
    with pytest.raises(RenderServiceError) as error:
        asyncio.run(client.render_file("large.pptx", b"bytes"))
    assert error.value.status_code == 413
    assert str(error.value) == "文件超过渲染服务大小限制"
