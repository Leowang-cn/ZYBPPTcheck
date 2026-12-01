"""Environment configuration and centralized courseware DOM selectors."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def env_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise ValueError(name + " must be positive")
    return value


def hosts(name: str) -> tuple[str, ...]:
    return tuple(
        h.strip().lower().rstrip(".")
        for h in os.getenv(name, "").split(",")
        if h.strip()
    )


@dataclass(frozen=True, slots=True)
class Settings:
    render_token: str = field(
        default_factory=lambda: os.getenv("RENDER_TOKEN", ""), repr=False
    )
    allowed_hosts: tuple[str, ...] = field(
        default_factory=lambda: hosts("COURSEWARE_ALLOWED_HOSTS")
    )
    resource_hosts: tuple[str, ...] = field(
        default_factory=lambda: hosts("RESOURCE_ALLOWED_HOSTS")
    )
    max_upload_mb: int = field(default_factory=lambda: env_int("MAX_UPLOAD_MB", 200))
    max_pages: int = field(default_factory=lambda: env_int("MAX_PAGES", 200))
    max_steps: int = field(default_factory=lambda: env_int("MAX_STEPS", 300))
    max_unpacked_bytes: int = 1024 * 1024 * 1024
    max_zip_files: int = 2000
    soffice_bin: str = field(
        default_factory=lambda: os.getenv("SOFFICE_BIN", "soffice")
    )
    pptx_concurrency: int = field(
        default_factory=lambda: env_int("PPTX_CONCURRENCY", 2)
    )
    render_concurrency: int = field(
        default_factory=lambda: env_int("RENDER_CONCURRENCY", 2)
    )
    phash_threshold: int = field(default_factory=lambda: env_int("PHASH_THRESHOLD", 12))
    local_change_threshold: float = field(
        default_factory=lambda: float(os.getenv("LOCAL_CHANGE_THRESHOLD", ".35"))
    )
    stable_timeout_ms: int = 10_000


@dataclass(frozen=True, slots=True)
class CoursewareSelectors:
    thumbnail: str = ".oc-list-page-item"
    thumbnail_id: str = "data-page-id"
    canvas_wrapper: str = ".preview-content-wrapper"
    canvas_page: str = ".preview-content-wrapper .page"
    status: str = "body"
    text_widget: str = ".widget-text-preview"
    math: str = "span.ql-mathjax[latex]"
    note_prefix: str = "备注："
    interactive_marker: str = "互"
    math_processing: str = ".MathJax_Processing"


courseware_selectors = CoursewareSelectors()
