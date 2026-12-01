"""Wire-format helpers; coordinates always refer to the emitted PNG."""

from __future__ import annotations

import base64
from typing import Any


def rendered_page(
    index: int,
    png: bytes,
    width: int,
    height: int,
    source_text: dict[str, Any],
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "index": index,
        "width": width,
        "height": height,
        "png_base64": base64.b64encode(png).decode("ascii"),
        "source_text": source_text,
        "warnings": warnings or [],
    }
