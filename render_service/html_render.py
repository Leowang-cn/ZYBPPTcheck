"""Local HTML/ZIP renderer with step-aware automatic pagination."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any
from PIL import Image
from playwright.async_api import Page, async_playwright
from .browser_common import stable_screenshot, extract_dom, image_state
from .config import Settings
from .models import rendered_page
from .pagination import PageState, parse_counter, is_new_page

NEXT_SCRIPT = r"""() => {
 const visible=e=>e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0&&getComputedStyle(e).visibility!=='hidden';
 const els=[...document.querySelectorAll('button,a,[role=button],input[type=button]')];
 const attr=/下一(页|步|张)|next/i, text=/^(下一(页|步|张)|›|→|>|Next)/i;
 const e=els.find(e=>attr.test((e.getAttribute('aria-label')||'')+' '+(e.title||'')))||els.find(e=>text.test(e.innerText.trim()));
 if(!e)return null;
 e.setAttribute('data-render-next','yes');
 const label=(e.getAttribute('aria-label')||'')+' '+(e.title||'')+' '+e.innerText;
 return {disabled:e.disabled||e.getAttribute('aria-disabled')==='true'||!visible(e),kind:/下一步|next step/i.test(label)?'step':/下一页|下一张|next page|next slide/i.test(label)?'page':'unknown'};
}"""


async def state_for(
    page: Page, png: bytes, previous: bytes | None, kind: str
) -> PageState:
    info = await page.evaluate(
        r"""() => {
      const visible=e=>e.getBoundingClientRect().width>0&&getComputedStyle(e).visibility!=='hidden';
      const frames=[...document.querySelectorAll('iframe')].filter(visible).map(e=>e.getAttribute('srcdoc')||e.src);
      const slides=[...document.querySelectorAll('[data-slide-id],.slide,.slide-container,section[data-page]')].filter(visible).map(e=>e.dataset.slideId||e.id||e.innerText);
      const heading=[...document.querySelectorAll('h1,h2,[role=heading]')].find(visible)?.innerText||document.title;
      return {text:document.body.innerText,key:JSON.stringify([frames,slides]),title:heading};
    }"""
    )
    full, title_hash, changed = image_state(png, previous)
    return PageState(
        parse_counter(info["text"]),
        hashlib.sha256(info["key"].encode()).hexdigest(),
        info["title"],
        full,
        title_hash,
        changed,
        kind,
    )


async def render_html(path: Path, settings: Settings | None = None) -> dict[str, Any]:
    import time
    from .security import BrowserNetworkPolicy

    settings = settings or Settings()
    start = time.monotonic()
    pages: list[dict[str, Any]] = []
    states: list[dict[str, Any]] = []
    async with BrowserNetworkPolicy(
        settings, local_root=path.parent
    ) as policy, async_playwright() as pw:
        browser = await pw.chromium.launch(**policy.launch_options)
        try:
            context = await browser.new_context(
                viewport={"width": 1920, "height": 1080},
                device_scale_factor=1,
                service_workers="block",
                accept_downloads=False,
            )
            await policy.install(context)
            page = await context.new_page()
            await page.goto(
                path.resolve().as_uri(), wait_until="domcontentloaded", timeout=30_000
            )
            next_info = await page.evaluate(NEXT_SCRIPT)
            kind = next_info["kind"] if next_info else "unknown"
            png, warnings = await stable_screenshot(
                page, timeout_ms=settings.stable_timeout_ms
            )
            previous = await state_for(page, png, None, kind)

            async def capture(
                index: int, image: bytes, notes: list[str]
            ) -> dict[str, Any]:
                with Image.open(io.BytesIO(image)) as im:
                    width, height = im.size
                source = await extract_dom(page, width, height)
                if await page.locator("canvas").count() or any(
                    [await f.locator("canvas").count() for f in page.frames]
                ):
                    notes = notes + ["Canvas 内容无法提取原文，依赖 OCR"]
                return rendered_page(index, image, width, height, source, notes)

            pages.append(await capture(1, png, warnings))
            unchanged = 0
            keyboard_index = 0
            ended = False
            for _ in range(settings.max_steps):
                next_info = await page.evaluate(NEXT_SCRIPT)
                if next_info and next_info["disabled"]:
                    ended = True
                    break
                if next_info:
                    kind = next_info["kind"]
                    await page.locator('[data-render-next="yes"]').first.click()
                else:
                    kind = "unknown"
                    await page.keyboard.press(
                        ("ArrowRight", "PageDown", "Space")[keyboard_index % 3]
                    )
                    keyboard_index += 1
                image, notes = await stable_screenshot(
                    page, timeout_ms=settings.stable_timeout_ms
                )
                current = await state_for(page, image, png, kind)
                # Counter changes remain meaningful even when a timed animation
                # starts before its first visible frame.
                same = (
                    image == png
                    and current.counter == previous.counter
                    and current.page_key == previous.page_key
                )
                unchanged = unchanged + 1 if same else 0
                if unchanged >= (2 if next_info else 3):
                    ended = True
                    break
                if not same:
                    new = is_new_page(
                        previous,
                        current,
                        hash_threshold=getattr(settings, "phash_threshold", 12),
                        local_change_threshold=getattr(
                            settings, "local_change_threshold", 0.35
                        ),
                    )
                    if new:
                        if len(pages) >= settings.max_pages:
                            from .errors import RenderError

                            raise RenderError(413, "max_pages_exceeded")
                        pages.append(await capture(len(pages) + 1, image, notes))
                    else:
                        pages[-1] = await capture(len(pages), image, notes)
                    previous = current
                    png = image
                states.append({"counter": current.counter, "page": len(pages)})
            if not ended:
                pages[-1]["warnings"].append("达到 MAX_STEPS，可能未到课件末尾")
            return {
                "pages": pages,
                "meta": {
                    "renderer": "chromium",
                    "elapsed_ms": int((time.monotonic() - start) * 1000),
                    "final_counter": previous.counter,
                    "steps": len(states),
                    "hidden_slides_skipped": [],
                },
            }
        finally:
            await browser.close()
