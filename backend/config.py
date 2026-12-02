"""Environment and dotenv configuration for the main service."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


class ConfigurationError(RuntimeError):
    """Raised when required production configuration is missing or invalid."""


def _dotenv_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if value.startswith(("'", '"')) and value.endswith(value[0]):
            value = value[1:-1]
        values[key] = value
    return values


def _bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    app_env: str
    port: int
    database_url: str
    redis_url: str
    max_upload_mb: int
    data_dir: Path
    storage_provider: str
    cos_region: str
    cos_bucket: str
    cos_prefix: str
    cos_secret_id: str
    cos_secret_key: str
    render_service_url: str
    render_token: str
    render_timeout_s: float
    allowed_hosts: tuple[str, ...]
    cookie_ttl_s: int
    llm_base_url: str
    llm_api_key: str
    llm_concurrency: int
    llm_timeout_s: float
    llm_models: tuple[dict[str, object], ...]
    default_ocr_model: str
    default_review_model: str
    review_with_image: bool
    brand_mask_regions: tuple[tuple[float, float, float, float], ...]
    export_csv_verbose: bool

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        env_file: Path | str = ".env",
    ) -> "Settings":
        merged = _dotenv_values(Path(env_file))
        merged.update(dict(os.environ if environ is None else environ))

        def get(name: str, default: str = "") -> str:
            return merged.get(name, default).strip()

        app_env = get("APP_ENV", "development").lower()
        provider = get(
            "STORAGE_PROVIDER",
            "cos" if app_env == "production" else "local",
        ).lower()
        if provider not in {"local", "cos"}:
            raise ConfigurationError("STORAGE_PROVIDER must be 'cos' or 'local'")
        if app_env == "production" and provider != "cos":
            raise ConfigurationError("STORAGE_PROVIDER must be 'cos' in production")
        cos_prefix = get("COS_PREFIX", "kejian-review/")
        normalized_prefix = cos_prefix.strip("/")
        invalid_prefix_segment = normalized_prefix and any(
            part in {"", ".", ".."} for part in normalized_prefix.split("/")
        )
        if "\\" in cos_prefix or invalid_prefix_segment:
            raise ConfigurationError(
                "COS_PREFIX cannot contain empty, '.' or '..' segments or backslashes"
            )
        required = {
            "COS_REGION": get("COS_REGION"),
            "COS_BUCKET": get("COS_BUCKET"),
            "COS_SECRET_ID": get("COS_SECRET_ID"),
            "COS_SECRET_KEY": get("COS_SECRET_KEY"),
            "LLM_API_KEY": get("LLM_API_KEY"),
            "LLM_BASE_URL": get("LLM_BASE_URL"),
            "RENDER_SERVICE_URL": get("RENDER_SERVICE_URL"),
            "RENDER_TOKEN": get("RENDER_TOKEN"),
        }
        missing: list[str] = []
        if app_env == "production":
            missing.extend(name for name, value in required.items() if not value)
        elif provider == "cos":
            missing.extend(
                name
                for name in (
                    "COS_REGION",
                    "COS_BUCKET",
                    "COS_SECRET_ID",
                    "COS_SECRET_KEY",
                )
                if not required[name]
            )
        if missing:
            raise ConfigurationError(
                "Missing required configuration: " + ", ".join(missing)
            )

        try:
            models_raw = json.loads(get("LLM_MODELS", "[]"))
            if not isinstance(models_raw, list) or any(
                not isinstance(item, dict) for item in models_raw
            ):
                raise ValueError("LLM_MODELS must be a JSON array of objects")
        except (json.JSONDecodeError, ValueError) as exc:
            raise ConfigurationError(f"Invalid LLM_MODELS: {exc}") from None

        try:
            mask_raw = json.loads(get("BRAND_MASK_REGIONS", "[[0.80,0.0,1.0,0.10]]"))
            if not isinstance(mask_raw, list):
                raise ValueError("BRAND_MASK_REGIONS must be a JSON array")
            mask_regions: list[tuple[float, float, float, float]] = []
            for region in mask_raw:
                if (
                    not isinstance(region, list)
                    or len(region) != 4
                    or any(not isinstance(value, (int, float)) for value in region)
                ):
                    raise ValueError("mask region must contain four numbers")
                x0, y0, x1, y1 = (float(value) for value in region)
                if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                    raise ValueError("mask coordinates must be within 0..1")
                mask_regions.append((x0, y0, x1, y1))
        except (json.JSONDecodeError, ValueError) as exc:
            raise ConfigurationError(f"Invalid BRAND_MASK_REGIONS: {exc}") from None

        return cls(
            app_env=app_env,
            port=int(get("PORT", "8000")),
            database_url=get("DATABASE_URL", "sqlite:///./data/app.sqlite"),
            redis_url=get("REDIS_URL", "redis://127.0.0.1:6380/0"),
            max_upload_mb=int(get("MAX_UPLOAD_MB", "200")),
            data_dir=Path(get("DATA_DIR", "./data")),
            storage_provider=provider,
            cos_region=get("COS_REGION"),
            cos_bucket=get("COS_BUCKET"),
            cos_prefix=cos_prefix,
            cos_secret_id=get("COS_SECRET_ID"),
            cos_secret_key=get("COS_SECRET_KEY"),
            render_service_url=get("RENDER_SERVICE_URL").rstrip("/"),
            render_token=get("RENDER_TOKEN"),
            render_timeout_s=float(get("RENDER_TIMEOUT_S", "600")),
            allowed_hosts=_csv(get("COURSEWARE_ALLOWED_HOSTS", "kejian.yukework.com")),
            cookie_ttl_s=int(get("COOKIE_TTL_S", "7200")),
            llm_base_url=get("LLM_BASE_URL").rstrip("/"),
            llm_api_key=get("LLM_API_KEY"),
            llm_concurrency=int(get("LLM_CONCURRENCY", "8")),
            llm_timeout_s=float(get("LLM_TIMEOUT_S", "180")),
            llm_models=tuple(models_raw),
            default_ocr_model=get("DEFAULT_OCR_MODEL", "fake-ocr"),
            default_review_model=get("DEFAULT_REVIEW_MODEL", "fake-review"),
            review_with_image=_bool(get("REVIEW_WITH_IMAGE", "true")),
            brand_mask_regions=tuple(mask_regions),
            export_csv_verbose=_bool(get("EXPORT_CSV_VERBOSE", "false")),
        )
