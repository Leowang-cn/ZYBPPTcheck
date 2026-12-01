"""LibreOffice PDF conversion, rasterization, and source text extraction."""

from __future__ import annotations

import asyncio
import io
import tempfile
import time
from pathlib import Path
from typing import Any
import pymupdf
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from .config import Settings
from .errors import RenderError
from .models import rendered_page
from .process import run_process
from .security import inspect_zip

_semaphores: dict[int, asyncio.Semaphore] = {}


def emu_bbox(
    left: float,
    top: float,
    width: float,
    height: float,
    slide_width: float,
    slide_height: float,
    image_width: int,
    image_height: int,
) -> list[float]:
    return [
        round(left / slide_width * image_width, 2),
        round(top / slide_height * image_height, 2),
        round((left + width) / slide_width * image_width, 2),
        round((top + height) / slide_height * image_height, 2),
    ]


def shape_blocks(
    shapes: Any,
    sw: int,
    sh: int,
    width: int,
    height: int,
    transform: tuple[float, float, float, float] = (0, 0, 1, 1),
) -> list[dict[str, Any]]:
    blocks = []
    ox, oy, sx, sy = transform
    for shape in shapes:
        x, y = ox + shape.left * sx, oy + shape.top * sy
        w, h = shape.width * sx, shape.height * sy
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            xfrm = shape._element.grpSpPr.xfrm
            if xfrm is not None and xfrm.chExt is not None:
                csx = w / max(xfrm.chExt.cx, 1)
                csy = h / max(xfrm.chExt.cy, 1)
                blocks.extend(
                    shape_blocks(
                        shape.shapes,
                        sw,
                        sh,
                        width,
                        height,
                        (x - xfrm.chOff.x * csx, y - xfrm.chOff.y * csy, csx, csy),
                    )
                )
            continue
        if shape.has_text_frame and shape.text.strip():
            blocks.append(
                {
                    "text": shape.text,
                    "bbox": emu_bbox(x, y, w, h, sw, sh, width, height),
                    "latex": None,
                }
            )
        if shape.has_table:
            cy = y
            for row in shape.table.rows:
                cx = x
                for col, cell in zip(shape.table.columns, row.cells):
                    if cell.text.strip() and not cell.is_spanned:
                        blocks.append(
                            {
                                "text": cell.text,
                                "bbox": emu_bbox(
                                    cx,
                                    cy,
                                    col.width * sx,
                                    row.height * sy,
                                    sw,
                                    sh,
                                    width,
                                    height,
                                ),
                                "latex": None,
                            }
                        )
                    cx += col.width * sx
                cy += row.height * sy
    return blocks


def source_slides(path: Path) -> tuple[Any, list[Any], list[int]]:
    presentation = Presentation(path)
    visible = []
    hidden = []
    for i, slide in enumerate(presentation.slides, 1):
        if slide._element.get("show") == "0":
            hidden.append(i)
        else:
            visible.append(slide)
    return presentation, visible, hidden


def font_check(page: Any) -> dict[str, int]:
    cjk = 0
    notdef = 0
    for span in page.get_texttrace():
        for char in span["chars"]:
            codepoint, glyph = char[:2]
            if 0x3400 <= codepoint <= 0x9FFF:
                cjk += 1
                if glyph == 0:
                    notdef += 1
            if codepoint == 0xFFFD:
                notdef += 1
    return {"cjk": cjk, "notdef": notdef}


async def render_pptx(path: Path, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or Settings()
    started = time.monotonic()
    await asyncio.to_thread(inspect_zip, path, settings)
    try:
        presentation, slides, hidden = await asyncio.to_thread(source_slides, path)
    except Exception:
        raise RenderError(422, "invalid_pptx") from None
    if len(slides) > settings.max_pages:
        raise RenderError(413, "max_pages_exceeded")
    # Separate converter profiles allow simultaneous jobs without profile locks.
    limit = max(1, settings.pptx_concurrency)
    semaphore = _semaphores.setdefault(limit, asyncio.Semaphore(limit))
    async with semaphore:
        with tempfile.TemporaryDirectory(prefix="pptx-render-") as tmp:
            work = Path(tmp)
            profile = work / "profile"
            profile.mkdir()
            await run_process(
                [
                    settings.soffice_bin,
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    "-env:UserInstallation=" + profile.resolve().as_uri(),
                    "--convert-to",
                    "pdf:impress_pdf_Export",
                    "--outdir",
                    str(work),
                    str(path.resolve()),
                ],
                timeout=180,
                cwd=work,
            )
            pdf = work / (path.stem + ".pdf")
            if not pdf.is_file():
                raise RenderError(422, "pdf_missing")
            return await asyncio.to_thread(
                _rasterize, pdf, presentation, slides, hidden, settings, started
            )


def _rasterize(
    pdf: Path,
    presentation: Any,
    slides: list[Any],
    hidden: list[int],
    settings: Settings,
    started: float,
) -> dict[str, Any]:
    pages = []
    checks = {}
    with pymupdf.open(pdf) as document:
        if len(document) > settings.max_pages:
            raise RenderError(413, "max_pages_exceeded")
        aligned = len(document) == len(slides)
        for i, pdf_page in enumerate(document):
            pix = pdf_page.get_pixmap(
                matrix=pymupdf.Matrix(
                    1920 / pdf_page.rect.width, 1920 / pdf_page.rect.width
                ),
                alpha=False,
            )
            warnings = []
            source = {"kind": "none", "blocks": [], "notes": ""}
            if not aligned:
                warnings.append(
                    f"PDF页数{len(document)}与非隐藏幻灯片数{len(slides)}不一致，按PDF页数输出；原文未附加以免页码错配"
                )
            else:
                slide = slides[i]
                source = {
                    "kind": "pptx",
                    "blocks": shape_blocks(
                        slide.shapes,
                        presentation.slide_width,
                        presentation.slide_height,
                        pix.width,
                        pix.height,
                    ),
                    "notes": "",
                }
                if slide.has_notes_slide:
                    source["notes"] = slide.notes_slide.notes_text_frame.text
                formulas = sum(
                    1
                    for e in slide._element.iter(qn("p:oleObj"))
                    if e.get("progId") == "Equation.DSMT4"
                )
                if formulas:
                    warnings.append(
                        f"含 {formulas} 个 MathType 公式，原文缺失，依赖 OCR"
                    )
            if i == 3:
                check = font_check(pdf_page)
                checks = {"page_4_cjk": check["cjk"], "page_4_notdef": check["notdef"]}
            pages.append(
                rendered_page(
                    i + 1, pix.tobytes("png"), pix.width, pix.height, source, warnings
                )
            )
    return {
        "pages": pages,
        "meta": {
            "renderer": "libreoffice",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "hidden_slides_skipped": hidden,
            "font_checks": checks,
        },
    }
