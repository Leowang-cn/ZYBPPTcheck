"""Regression: pages that never settle must still yield an image."""

from __future__ import annotations

import asyncio
import pytest

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from render_service import browser_common
from render_service.errors import RenderError


class FakePage:
    def __init__(self, failures: int, result: bytes = b"png") -> None:
        self.failures = failures
        self.result = result
        self.calls = 0

    async def screenshot(self, **kwargs: object) -> bytes:
        self.calls += 1
        if self.calls <= self.failures:
            raise PlaywrightTimeoutError("Page.screenshot: Timeout 15000ms exceeded")
        return self.result


async def _no_sleep(_delay: float) -> None:
    return None


def test_final_screenshot_succeeds_after_one_retry(monkeypatch) -> None:
    monkeypatch.setattr(browser_common.asyncio, "sleep", _no_sleep)
    page = FakePage(failures=1, result=b"frame")
    assert asyncio.run(browser_common._final_screenshot(page, None)) == b"frame"
    assert page.calls == 2


def test_final_screenshot_raises_clear_error_after_retries(monkeypatch) -> None:
    monkeypatch.setattr(browser_common.asyncio, "sleep", _no_sleep)
    page = FakePage(failures=5)
    with pytest.raises(RenderError) as error:
        asyncio.run(browser_common._final_screenshot(page, None))
    assert error.value.error == "screenshot_timeout"
    assert error.value.status_code == 422
    assert page.calls == 2
