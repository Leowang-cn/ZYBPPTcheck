"""DOM-only courseware renderer. Cookies live solely in an ephemeral context."""

from __future__ import annotations

import io
import re
import time
from typing import Any
from PIL import Image
from playwright.async_api import (
    async_playwright,
    Page,
    Locator,
    TimeoutError as PlaywrightTimeoutError,
    Error as PlaywrightError,
)
from .config import Settings, courseware_selectors as selectors
from .browser_common import stable_screenshot, extract_dom
from .models import rendered_page
from .errors import RenderError


async def largest_canvas(page: Page) -> Locator:
    canvases = page.locator(selectors.canvas_page)
    best: tuple[float, int] = (0, -1)
    for i in range(await canvases.count()):
        canvas = canvases.nth(i)
        if not await canvas.is_visible():
            continue
        box = await canvas.bounding_box()
        if box and box["width"] > best[0]:
            best = (box["width"], i)
    if best[1] < 0:
        raise RenderError(422, "courseware_canvas_missing")
    return canvases.nth(best[1])


async def render_courseware(
    url: str, cookie: str, settings: Settings | None = None
) -> dict[str, Any]:
    from .security import BrowserNetworkPolicy, parse_cookies

    settings = settings or Settings()
    policy = BrowserNetworkPolicy(settings)
    host = await policy.validate_courseware_url(url)
    cookies = parse_cookies(cookie, host)
    cookie = ""  # never retain credentials in result metadata or diagnostics
    started = time.monotonic()
    async with policy, async_playwright() as pw:
        browser = await pw.chromium.launch(**policy.launch_options)
        try:
            context = await browser.new_context(
                viewport={"width": 1920, "height": 1400},
                device_scale_factor=1.5,
                service_workers="block",
                accept_downloads=False,
            )
            await policy.install(context)
            await context.add_cookies(cookies)
            cookies.clear()
            page = await context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                await page.locator(selectors.thumbnail).first.wait_for(timeout=30_000)
            except PlaywrightError:
                raise RenderError(401, "cookie_invalid") from None
            from urllib.parse import urlsplit

            if urlsplit(page.url).hostname != host or re.search(
                r"/(login|signin)(?:[/?#]|$)", urlsplit(page.url).path, re.I
            ):
                raise RenderError(401, "cookie_invalid")
            thumbnails = page.locator(selectors.thumbnail)
            count = await thumbnails.count()
            if count > settings.max_pages:
                raise RenderError(413, "max_pages_exceeded")
            status = await page.locator(selectors.status).inner_text()
            total = re.search(r"共\s*(\d+)\s*张", status)
            total_warning = (
                []
                if total and int(total[1]) == count
                else ["缩略图数量与状态栏总页数不一致或状态栏不可读"]
            )
            pages = []
            for i in range(count):
                thumb = thumbnails.nth(i)
                interactive = selectors.interactive_marker in await thumb.inner_text()
                await thumb.click()
                try:
                    await page.wait_for_function(
                        r"""([selector,n])=>{
                        const text=(document.querySelector(selector)?.innerText||'').replace(/\s/g,'');
                        return text.includes('第'+n+'张');
                    }""",
                        arg=[selectors.status, i + 1],
                        timeout=10_000,
                    )
                except PlaywrightTimeoutError:
                    raise RenderError(422, "courseware_page_status_timeout") from None
                canvas = await largest_canvas(page)
                # Neutralize layout transforms only on the canvas and its wrapper
                # ancestors. At device scale 1.5, 1280 CSS pixels emit 1920 PNG pixels.
                await canvas.evaluate(
                    """el=>{let n=el;while(n&&n!==document.body){n.style.transform='none';n.style.zoom='1';n.style.overflow='visible';n=n.parentElement}el.style.width='1280px';el.style.flexShrink='0';}"""
                )
                box = await canvas.bounding_box()
                if box:
                    await page.set_viewport_size(
                        {
                            "width": max(1920, int(box["x"] + 1280 + 40)),
                            "height": max(1400, int(box["y"] + box["height"] + 40)),
                        }
                    )
                warnings = list(total_warning)
                try:
                    await canvas.evaluate(
                        "el=>Promise.all([...el.querySelectorAll('img')].map(i=>i.decode().catch(()=>{})))"
                    )
                    await page.wait_for_function(
                        "selector=>!document.querySelector(selector)",
                        arg=selectors.math_processing,
                        timeout=10_000,
                    )
                except PlaywrightTimeoutError:
                    warnings.append("图片或 MathJax 等待超时")
                png, notes = await stable_screenshot(
                    page, canvas, settings.stable_timeout_ms
                )
                warnings.extend(notes)
                if interactive:
                    warnings.append("互动页：仅审核当前静态画面")
                with Image.open(io.BytesIO(png)) as im:
                    width, height = im.size
                if width != 1920:
                    warnings.append("主画布输出宽度与预期1920px不符，请检查缩放选择器")
                source = await extract_dom(page, width, height, canvas)
                pages.append(rendered_page(i + 1, png, width, height, source, warnings))
            return {
                "pages": pages,
                "meta": {
                    "renderer": "chromium",
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "display_name": await page.title(),
                    "hidden_slides_skipped": [],
                },
            }
        finally:
            await browser.close()
