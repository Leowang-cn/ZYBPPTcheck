"""Acceptance fixtures: run only on Windows dev host or inside the image."""

from __future__ import annotations
import asyncio
import base64
import os
from pathlib import Path
import pytest
from render_service.config import Settings

EXAMPLES = Path(os.environ.get("EXAMPLE_DIR", "/nonexistent"))
OUTPUT = Path(os.environ.get("TEST_OUTPUT_DIR", "test-output"))


def fixture(name: str) -> Path:
    path = EXAMPLES / name
    if not path.is_file():
        pytest.skip("Set EXAMPLE_DIR to the private sample directory")
    return path


def save(result: dict, prefix: str, indices: list[int]):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for index in indices:
        (OUTPUT / f"{prefix}-{index:02d}.png").write_bytes(
            base64.b64decode(result["pages"][index - 1]["png_base64"])
        )


def test_pptx_example():
    from render_service.pptx_render import render_pptx

    result = asyncio.run(
        render_pptx(
            fixture("【新版模板-重制审核版】不等式的性质（沪教）v4（定稿）.pptx"),
            Settings(),
        )
    )
    assert len(result["pages"]) == 17
    assert result["meta"]["hidden_slides_skipped"] == []
    # The converter checks the actual PDF text trace, not merely source XML.
    checks = result["meta"]["font_checks"]
    assert checks["page_4_cjk"] > 0
    assert checks["page_4_notdef"] == 0
    save(result, "pptx", [4, 8])
    print("PPTX: 17 pages; page 4 CJK > 0; no .notdef glyphs")


def test_player_example():
    from render_service.html_render import render_html

    result = asyncio.run(render_html(fixture("player.html"), Settings()))
    assert len(result["pages"]) == 1
    assert tuple(result["meta"]["final_counter"]) == (19, 19)
    assert any(
        "19 / 19" in b["text"] for b in result["pages"][0]["source_text"]["blocks"]
    )
    save(result, "player", [1])
    print("PLAYER: 1 page; final counter 19 / 19")


def test_guadou_example():
    from render_service.html_render import render_html

    result = asyncio.run(
        render_html(fixture("瓜豆原理双页演示-动态背景风格.html"), Settings())
    )
    assert len(result["pages"]) == 2
    save(result, "guadou", [1, 2])
    print("GUADOU: 2 pages")
