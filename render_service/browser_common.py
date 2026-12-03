"""Shared screenshot stabilization and visible DOM extraction."""

from __future__ import annotations

import asyncio
import hashlib
import io
import math
import time
from typing import Any
from PIL import Image, ImageChops
from playwright.async_api import Page, Locator, TimeoutError as PlaywrightTimeoutError

from .errors import RenderError

DISABLE_MOTION = "*{animation-duration:0s!important;transition-duration:0s!important;animation-delay:0s!important}"

# Install before navigation: heavy decks often keep the main thread busy with
# requestAnimationFrame / setInterval loops, which starves screenshot capture.
# Allow the first frames (initial layout and entrance animations), then stop.
ANIMATION_GUARD = """
(() => {
  try {
    const raf = window.requestAnimationFrame.bind(window);
    let frames = 0;
    window.requestAnimationFrame = (cb) => {
      frames += 1;
      if (frames > 300) return 0;
      return raf(cb);
    };
    const si = window.setInterval.bind(window);
    let intervals = 0;
    window.setInterval = (fn, ms, ...args) => {
      intervals += 1;
      if (intervals > 80) return 0;
      return si(fn, ms, ...args);
    };
  } catch (e) {}
})();
"""

# Capture all visible text ranges, excluding formula descendants. Range rectangles
# preserve Quill inline text positions without duplicating whole widget text.
DOM_SCRIPT = r"""(root) => {
  const blocks=[]; const visible=e=>{const s=getComputedStyle(e);return s.visibility!=='hidden'&&s.display!=='none'&&Number(s.opacity)!==0};
  const add=(text,r,latex=null,role=null)=>{if(r.width>0&&r.height>0)blocks.push({text,bbox:[r.left,r.top,r.right,r.bottom],latex,...(role?{role}:{})})};
  for(const m of root.querySelectorAll('span.ql-mathjax[latex]')) if(visible(m))add('',m.getBoundingClientRect(),m.getAttribute('latex'));
  const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
  let n; while(n=walker.nextNode()) {
    const e=n.parentElement; if(!e||!n.textContent.trim()||e.closest('script,style,noscript,span.ql-mathjax'))continue;
    if(!visible(e)||!e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))continue;
    const range=document.createRange();range.selectNodeContents(n);const r=range.getBoundingClientRect();
    const note=e.closest('.widget-text-preview');
    add(n.textContent.trim(),r,null,(note?.innerText||e.innerText||'').trim().startsWith('备注：')?'note':null);
  }
  return blocks;
}"""


async def extract_dom(
    page: Page, width: int, height: int, canvas: Locator | None = None
) -> dict[str, Any]:
    if canvas is not None:
        box = await canvas.bounding_box()
        if box is None:
            return {"kind": "none", "blocks": [], "notes": ""}
        blocks = await canvas.evaluate(DOM_SCRIPT)
        origin_x, origin_y, css_width, css_height = (
            box["x"],
            box["y"],
            box["width"],
            box["height"],
        )
    else:
        blocks = []
        for frame in page.frames:
            try:
                offset_x = offset_y = 0.0
                if frame != page.main_frame:
                    element = await frame.frame_element()
                    box = await element.bounding_box()
                    if box is None or not await element.is_visible():
                        continue
                    offset_x, offset_y = box["x"], box["y"]
                for block in await frame.locator("body").evaluate(DOM_SCRIPT):
                    block["bbox"] = [
                        v + (offset_x if i % 2 == 0 else offset_y)
                        for i, v in enumerate(block["bbox"])
                    ]
                    blocks.append(block)
            except Exception:
                # A detached frame contributes no source text; browser exceptions
                # are deliberately never logged because they may contain URLs.
                continue
        origin_x = origin_y = 0.0
        size = page.viewport_size or {"width": width, "height": height}
        css_width, css_height = size["width"], size["height"]
    result = []
    for block in blocks:
        x0, y0, x1, y1 = block["bbox"]
        coords = [
            (x0 - origin_x) * width / css_width,
            (y0 - origin_y) * height / css_height,
            (x1 - origin_x) * width / css_width,
            (y1 - origin_y) * height / css_height,
        ]
        block["bbox"] = [
            round(max(0, min(v, width if i % 2 == 0 else height)), 2)
            for i, v in enumerate(coords)
        ]
        if block["bbox"][2] > block["bbox"][0] and block["bbox"][3] > block["bbox"][1]:
            result.append(block)
    return {"kind": "dom", "blocks": result, "notes": ""}


async def pause_videos(page: Page) -> bool:
    found = False
    for frame in page.frames:
        try:
            found = (
                bool(
                    await frame.evaluate(
                        """() => {const vs=[...document.querySelectorAll('video')];vs.forEach(v=>{v.pause();try{v.currentTime=0}catch{}});return vs.length}"""
                    )
                )
                or found
            )
            await frame.add_style_tag(content=DISABLE_MOTION)
        except Exception:
            continue
    return found


async def stable_screenshot(
    page: Page, target: Locator | None = None, timeout_ms: int = 10_000
) -> tuple[bytes, list[str]]:
    deadline = time.monotonic() + timeout_ms / 1000
    warnings: list[str] = []
    if await pause_videos(page):
        warnings.append("含视频，未审核视频内容")
    try:
        await page.wait_for_load_state(
            "networkidle",
            timeout=max(1, min(2000, int((deadline - time.monotonic()) * 1000))),
        )
    except PlaywrightTimeoutError:
        pass
    try:
        async with asyncio.timeout(max(0.001, deadline - time.monotonic())):
            for frame in page.frames:
                await frame.evaluate("() => document.fonts.ready.then(()=>true)")
            # Decode image data too; networkidle alone does not await decoding.
            await page.evaluate(
                "() => Promise.all([...document.images].map(i=>i.decode().catch(()=>{})))"
            )
    except TimeoutError:
        warnings.append("字体或图片等待超时")
    previous = None
    equal_frames = 0
    png = b""
    while time.monotonic() < deadline:
        await page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>r(true)))")
        remaining = max(1, int((deadline - time.monotonic()) * 1000))
        try:
            # Freeze CSS animations so looping pages can still settle on a frame.
            png = await (
                target.screenshot(timeout=remaining, animations="disabled")
                if target is not None
                else page.screenshot(timeout=remaining, animations="disabled")
            )
        except PlaywrightTimeoutError:
            png = b""
            break
        digest = hashlib.sha256(png).digest()
        equal_frames = equal_frames + 1 if digest == previous else 0
        if equal_frames >= 2:
            return png, warnings
        previous = digest
        await asyncio.sleep(0.25)
    warnings.append("画面在 10 秒内未完全稳定，已截取当前状态")
    if not png:
        png = await _final_screenshot(page, target)
    return png, warnings


async def _final_screenshot(page: Page, target: Locator | None) -> bytes:
    """Capture a page that never settles.

    The deadline above is for stability detection only; the final capture needs
    its own budget, otherwise a busy page fails here and the whole render dies.
    """
    # Stop rAF/setInterval loops now: the page has already drawn its content,
    # and a busy main thread is what makes the capture itself time out.
    try:
        await page.evaluate(ANIMATION_GUARD)
        await asyncio.sleep(0.3)
    except Exception:
        pass
    last_error: Exception | None = None
    for _ in range(2):
        try:
            return await (
                target.screenshot(timeout=15_000, animations="disabled")
                if target is not None
                else page.screenshot(timeout=15_000, animations="disabled")
            )
        except PlaywrightTimeoutError as exc:
            last_error = exc
            await asyncio.sleep(0.5)
    raise RenderError(422, "screenshot_timeout") from last_error


def phash(image: Image.Image) -> int:
    """64-bit DCT perceptual hash; avoids a NumPy/SciPy dependency."""
    data = list(image.convert("L").resize((32, 32)).tobytes())
    coeff = []
    cos = [
        [math.cos((2 * x + 1) * u * math.pi / 64) for x in range(32)] for u in range(8)
    ]
    for v in range(8):
        for u in range(8):
            coeff.append(
                sum(
                    data[y * 32 + x] * cos[u][x] * cos[v][y]
                    for y in range(32)
                    for x in range(32)
                )
            )
    median = sorted(coeff[1:])[31]
    return sum((1 << i) for i, c in enumerate(coeff) if c > median)


def image_state(png: bytes, previous: bytes | None = None) -> tuple[int, int, float]:
    with Image.open(io.BytesIO(png)) as im:
        full = phash(im)
        title = phash(im.crop((0, 0, im.width, int(im.height * 0.2))))
        changed = 0.0
        if previous:
            with Image.open(io.BytesIO(previous)) as before:
                diff = ImageChops.difference(
                    im.convert("RGB").resize((160, 90)),
                    before.convert("RGB").resize((160, 90)),
                )
                raw = diff.tobytes()
                changed = sum(
                    max(raw[i : i + 3]) > 18 for i in range(0, len(raw), 3)
                ) / (160 * 90)
        return full, title, changed
