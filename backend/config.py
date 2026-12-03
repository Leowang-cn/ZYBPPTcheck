"""Environment and dotenv configuration for the main service."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .pipeline.rules import DEFAULT_RULE_THRESHOLDS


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
    return tuple(
        part.strip().lower() for part in value.split(",") if part.strip()
    )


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
    llm_aggressive_retry: bool
    llm_models: tuple[dict[str, object], ...]
    default_ocr_model: str
    default_review_model: str
    review_with_image: bool
    export_csv_verbose: bool
    second_review_model: str = "qwen3.7-max"
    second_review_enabled: bool = True
    review_enabled_rules: tuple[str, ...] = (
        "page_numbers",
        "numbering",
        "punctuation",
        "options",
        "placeholders",
        "spacing",
    )
    review_rule_thresholds: tuple[tuple[str, float], ...] = tuple(
        DEFAULT_RULE_THRESHOLDS.items()
    )

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        env_file: Path | str = ".env",
    ) -> Settings:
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
            raise ConfigurationError(
                "STORAGE_PROVIDER must be 'cos' or 'local'"
            )
        if app_env == "production" and provider != "cos":
            raise ConfigurationError(
                "STORAGE_PROVIDER must be 'cos' in production"
            )
        cos_prefix = get("COS_PREFIX", "kejian-review/")
        normalized_prefix = cos_prefix.strip("/")
        invalid_prefix_segment = normalized_prefix and any(
            part in {"", ".", ".."} for part in normalized_prefix.split("/")
        )
        if "\\" in cos_prefix or invalid_prefix_segment:
            raise ConfigurationError(
                "COS_PREFIX cannot contain empty, '.' or '..' segments "
                "or backslashes"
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
            missing.extend(
                name for name, value in required.items() if not value
            )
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
            thresholds_raw = json.loads(get("REVIEW_RULE_THRESHOLDS", "{}"))
        except json.JSONDecodeError as exc:
            raise ConfigurationError(
                f"Invalid REVIEW_RULE_THRESHOLDS: {exc}"
            ) from None
        if not isinstance(thresholds_raw, dict):
            raise ConfigurationError("REVIEW_RULE_THRESHOLDS must be an object")
        unknown_thresholds = set(thresholds_raw) - set(
            DEFAULT_RULE_THRESHOLDS
        )
        if unknown_thresholds:
            raise ConfigurationError(
                "Unknown review rule thresholds: "
                + ", ".join(sorted(unknown_thresholds))
            )
        thresholds = dict(DEFAULT_RULE_THRESHOLDS)
        for name, value in thresholds_raw.items():
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ConfigurationError(
                    f"Review rule threshold {name} must be numeric"
                )
            thresholds[name] = float(value)
        ratio_names = {
            "page_number_footer_ratio",
            "numbering_cluster_gap_ratio",
            "numbering_cluster_x_ratio",
            "numbering_adjacent_x_ratio",
            "recognition_match_ratio",
        }
        for name, value in thresholds.items():
            if name in ratio_names:
                if not 0 < value <= 1:
                    raise ConfigurationError(
                        f"Review rule threshold {name} must be between 0 and 1"
                    )
            elif value < 1 or not float(value).is_integer():
                raise ConfigurationError(
                    f"Review rule threshold {name} must be a positive integer"
                )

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
            allowed_hosts=_csv(
                get("COURSEWARE_ALLOWED_HOSTS", "kejian.yukework.com")
            ),
            cookie_ttl_s=int(get("COOKIE_TTL_S", "7200")),
            llm_base_url=get("LLM_BASE_URL").rstrip("/"),
            llm_api_key=get("LLM_API_KEY"),
            llm_concurrency=int(get("LLM_CONCURRENCY", "8")),
            llm_timeout_s=float(get("LLM_TIMEOUT_S", "180")),
            llm_aggressive_retry=_bool(get("LLM_AGGRESSIVE_RETRY", "true")),
            llm_models=tuple(models_raw),
            default_ocr_model=get("DEFAULT_OCR_MODEL", "fake-ocr"),
            default_review_model=get("DEFAULT_REVIEW_MODEL", "fake-review"),
            review_with_image=_bool(get("REVIEW_WITH_IMAGE", "true")),
            export_csv_verbose=_bool(get("EXPORT_CSV_VERBOSE", "false")),
            second_review_model=get("SECOND_REVIEW_MODEL", "qwen3.7-max"),
            second_review_enabled=_bool(get("SECOND_REVIEW_ENABLED", "true")),
            review_enabled_rules=_csv(
                get(
                    "REVIEW_ENABLED_RULES",
                    "page_numbers,numbering,punctuation,options,placeholders,spacing",
                )
            ),
            review_rule_thresholds=tuple(thresholds.items()),
        )
