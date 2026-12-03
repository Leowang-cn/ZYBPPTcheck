"""HTTP client for the separately deployed rendering service."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings


@dataclass
class RenderServiceError(RuntimeError):
    status_code: int
    error_code: str
    message: str

    def __str__(self) -> str:
        return self.message


class CookieInvalidError(RenderServiceError):
    def __init__(self) -> None:
        super().__init__(
            401, "cookie_invalid", "Cookie 已失效，请重新复制后重试"
        )


class RenderClient:
    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.render_service_url
        self.token = settings.render_token
        self.timeout_s = settings.render_timeout_s

    async def health(self) -> bool:
        if not self.base_url:
            return False
        try:
            async with httpx.AsyncClient(
                timeout=min(self.timeout_s, 3.0), trust_env=False
            ) as client:
                response = await client.get(f"{self.base_url}/health")
            return response.is_success
        except httpx.HTTPError:
            return False

    async def render_file(
        self, filename: str, content: bytes
    ) -> dict[str, Any]:
        suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        endpoint = "/render/pptx" if suffix == "pptx" else "/render/html"
        return await self._request(
            "POST",
            endpoint,
            files={"file": (filename, content, "application/octet-stream")},
        )

    async def render_url(self, url: str, cookie: str) -> dict[str, Any]:
        return await self._request(
            "POST", "/render/courseware", json={"url": url, "cookie": cookie}
        )

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_s, trust_env=False
            ) as client:
                response = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers={"Authorization": f"Bearer {self.token}"},
                    **kwargs,
                )
        except httpx.TimeoutException:
            raise RenderServiceError(
                504, "render_timeout", "渲染服务请求超时"
            ) from None
        except httpx.HTTPError:
            raise RenderServiceError(
                502, "render_unavailable", "渲染服务暂不可用"
            ) from None
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError):
            payload = {}
        if response.is_error:
            code = (
                payload.get("error", "render_failed")
                if isinstance(payload, dict)
                else "render_failed"
            )
            if response.status_code == 401 and code == "cookie_invalid":
                raise CookieInvalidError()
            messages = {
                "unauthorized": "渲染服务鉴权失败",
                "upload_too_large": "文件超过渲染服务大小限制",
                "unsupported_file_type": "不支持的课件类型",
                "screenshot_timeout": "页面持续动画导致截图超时，请尝试导出静态版本后重试",
            }
            raise RenderServiceError(
                response.status_code,
                str(code),
                messages.get(str(code), "渲染服务处理失败"),
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
            raise RenderServiceError(
                502, "invalid_render_response", "渲染服务返回格式无效"
            )
        return payload
