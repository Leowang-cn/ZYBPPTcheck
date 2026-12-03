from pathlib import Path

import pytest

from backend.config import ConfigurationError, Settings


def test_dotenv_values_are_overridden_by_environment(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_ENV=development\nPORT=8100\nSTORAGE_PROVIDER=local\n",
        encoding="utf-8",
    )
    settings = Settings.from_env(
        {"PORT": "8200", "DATA_DIR": str(tmp_path / "data")}, env_file
    )
    assert settings.port == 8200
    assert settings.storage_provider == "local"
    assert settings.data_dir == tmp_path / "data"
    assert settings.second_review_enabled is True
    assert settings.second_review_model == "qwen3.7-max"
    assert settings.source_text_match_threshold == 0.9


def test_source_text_match_threshold_is_configurable(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {"SOURCE_TEXT_MATCH_THRESHOLD": "0.95"}, tmp_path / "missing.env"
    )
    assert settings.source_text_match_threshold == 0.95


@pytest.mark.parametrize("threshold", ["0", "1.1", "invalid"])
def test_invalid_source_text_match_threshold_is_rejected(
    tmp_path: Path, threshold: str
) -> None:
    with pytest.raises(ConfigurationError, match="SOURCE_TEXT_MATCH_THRESHOLD"):
        Settings.from_env(
            {"SOURCE_TEXT_MATCH_THRESHOLD": threshold},
            tmp_path / "missing.env",
        )


def test_production_reports_all_missing_required_values(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError) as error:
        Settings.from_env(
            {"APP_ENV": "production"},
            tmp_path / "missing.env",
        )
    message = str(error.value)
    for key in (
        "COS_REGION",
        "COS_BUCKET",
        "COS_SECRET_ID",
        "COS_SECRET_KEY",
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "RENDER_SERVICE_URL",
        "RENDER_TOKEN",
    ):
        assert key in message


def test_production_defaults_to_cos_and_rejects_local_storage(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="STORAGE_PROVIDER must be 'cos'"):
        Settings.from_env(
            {"APP_ENV": "production", "STORAGE_PROVIDER": "local"},
            tmp_path / "missing.env",
        )


def test_invalid_model_json_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="Invalid LLM_MODELS"):
        Settings.from_env(
            {"LLM_MODELS": "not-json"}, tmp_path / "missing.env"
        )


@pytest.mark.parametrize("prefix", ["../escape", "a/../b", "a\\b", "a//b"])
def test_invalid_cos_prefix_is_rejected(tmp_path: Path, prefix: str) -> None:
    with pytest.raises(ConfigurationError, match="COS_PREFIX"):
        Settings.from_env(
            {"COS_PREFIX": prefix}, tmp_path / "missing.env"
        )
