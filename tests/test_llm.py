import asyncio
import copy
import logging

import httpx
import pytest

from backend.config import Settings
from backend.llm.client import (
    LLMError,
    OpenAICompatibleClient,
    extract_first_json_object,
)

FAKE_KEY = "test-key-never-log-this"


def make_settings(tmp_path, **overrides):
    values = {
        "LLM_BASE_URL": "https://llm.example/v1",
        "LLM_API_KEY": FAKE_KEY,
        "LLM_CONCURRENCY": "2",
        "LLM_MODELS": (
            '[{"name":"vision-test","role":"ocr","vision":true,'
            '"bbox_format":"norm1000","extra_body":{"thinking":'
            '{"type":"disabled"}}}]'
        ),
    }
    values.update(overrides)
    return Settings.from_env(values, tmp_path / "missing.env")


def response(status_code, body):
    return httpx.Response(
        status_code,
        json=body,
        request=httpx.Request(
            "POST", "https://llm.example/v1/chat/completions"
        ),
    )


def install_client(monkeypatch, responses, captured):
    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers=None, json=None):
            captured.append((url, headers, copy.deepcopy(json)))
            return responses.pop(0)

    monkeypatch.setattr(
        "backend.llm.client.httpx.AsyncClient", FakeAsyncClient
    )


def success(content):
    return response(
        200,
        {"choices": [{"message": {"content": content}}]},
    )


def test_retry_429_and_apply_per_model_extra_body(
    monkeypatch, tmp_path
) -> None:
    captured = []
    install_client(
        monkeypatch,
        [
            response(429, {"error": {"message": "private response body"}}),
            success('{"blocks":[]}'),
        ],
        captured,
    )

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("backend.llm.client.asyncio.sleep", no_sleep)
    client = OpenAICompatibleClient(make_settings(tmp_path))
    result = asyncio.run(
        client.ocr("vision-test", b"png", "recognize", "norm1000")
    )

    assert result == {"blocks": []}
    assert len(captured) == 2
    assert captured[-1][2]["thinking"] == {"type": "disabled"}
    assert captured[-1][1]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert captured[0][1]["x-aggressive-retry"] == "true"
    assert captured[1][1]["x-aggressive-retry"] == "true"


def test_aggressive_retry_header_can_be_disabled(
    monkeypatch, tmp_path
) -> None:
    captured = []
    install_client(monkeypatch, [success('{"blocks":[]}')], captured)
    client = OpenAICompatibleClient(
        make_settings(tmp_path, LLM_AGGRESSIVE_RETRY="false")
    )

    result = asyncio.run(
        client.ocr("vision-test", b"png", "recognize", "norm1000")
    )

    assert result == {"blocks": []}
    assert "x-aggressive-retry" not in captured[0][1]


def test_empty_content_retries_then_returns_success(
    monkeypatch, tmp_path
) -> None:
    captured = []
    install_client(
        monkeypatch, [success("  \n"), success('{"blocks":[]}')], captured
    )

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("backend.llm.client.asyncio.sleep", no_sleep)
    client = OpenAICompatibleClient(make_settings(tmp_path))

    result = asyncio.run(
        client.ocr("vision-test", b"png", "recognize", "norm1000")
    )

    assert result == {"blocks": []}
    assert len(captured) == 2


def test_repeated_empty_content_has_explicit_error_and_diagnostics(
    monkeypatch, tmp_path, caplog
) -> None:
    captured = []
    install_client(monkeypatch, [success(" ")] * 3, captured)

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("backend.llm.client.asyncio.sleep", no_sleep)
    client = OpenAICompatibleClient(make_settings(tmp_path))
    with (
        caplog.at_level(logging.INFO, logger="backend.llm"),
        pytest.raises(LLMError) as error,
    ):
        asyncio.run(client.ocr("vision-test", b"png", "recognize", "norm1000"))

    assert error.value.code == "empty_model_response"
    assert str(error.value) == "模型返回空内容"
    assert error.value.status_code == 200
    assert len(captured) == 3
    assert (
        "model=vision-test status=200 empty_content=true retries=2"
        in caplog.text
    )
    assert "recognize" not in caplog.text
    assert FAKE_KEY not in caplog.text


def test_response_format_fallback_extracts_first_object(
    monkeypatch, tmp_path
) -> None:
    captured = []
    install_client(
        monkeypatch,
        [
            response(
                400,
                {
                    "error": {
                        "message": "response_format json_object unsupported"
                    }
                },
            ),
            success('prefix ```json\n{"blocks":[]}\n``` trailing text'),
        ],
        captured,
    )
    client = OpenAICompatibleClient(make_settings(tmp_path))
    result = asyncio.run(
        client.ocr("vision-test", b"png", "recognize", "norm1000")
    )

    assert result == {"blocks": []}
    assert "response_format" in captured[0][2]
    assert "response_format" not in captured[1][2]
    assert extract_first_json_object('x {"a": {"b": 2}} y') == {"a": {"b": 2}}


def test_validation_failure_retries_once(monkeypatch, tmp_path) -> None:
    captured = []
    install_client(
        monkeypatch,
        [
            success('{"blocks":[{"text":"bad","bbox":[0,0,2]}]}'),
            success('{"blocks":[{"text":"good","bbox":[0,0,100,100]}]}'),
        ],
        captured,
    )
    client = OpenAICompatibleClient(make_settings(tmp_path))
    result = asyncio.run(
        client.ocr("vision-test", b"png", "recognize", "norm1000")
    )
    assert len(captured) == 2
    assert result["blocks"][0]["text"] == "good"


def test_invalid_json_uses_repair_retry_and_reports_clear_error(
    monkeypatch, tmp_path
) -> None:
    captured = []
    delays = []
    install_client(
        monkeypatch, [success("not JSON"), success("still not JSON")], captured
    )

    async def record_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr("backend.llm.client.asyncio.sleep", record_sleep)
    client = OpenAICompatibleClient(make_settings(tmp_path))
    with pytest.raises(LLMError) as error:
        asyncio.run(client.ocr("vision-test", b"png", "recognize", "norm1000"))

    assert error.value.code == "invalid_model_json"
    assert str(error.value) == "模型返回内容不是有效 JSON"
    assert len(captured) == 2
    assert len(delays) == 1
    assert delays[0] >= 0.5
    assert captured[1][2]["messages"][-1]["role"] == "user"


def test_invalid_json_structure_reports_clear_error(
    monkeypatch, tmp_path
) -> None:
    captured = []
    install_client(
        monkeypatch,
        [
            success('{"blocks":[{"text":"bad","bbox":[0,0,2]}]}'),
            success('{"blocks":[{"text":"still bad","bbox":[0,0,2]}]}'),
        ],
        captured,
    )

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("backend.llm.client.asyncio.sleep", no_sleep)
    client = OpenAICompatibleClient(make_settings(tmp_path))
    with pytest.raises(LLMError) as error:
        asyncio.run(client.ocr("vision-test", b"png", "recognize", "norm1000"))

    assert error.value.code == "invalid_model_json"
    assert str(error.value) == "模型返回 JSON 结构无效"
    assert len(captured) == 2


def test_platform_error_mapping_and_credentials_are_sanitized(
    monkeypatch, tmp_path, caplog
) -> None:
    captured = []
    secret = FAKE_KEY
    install_client(
        monkeypatch,
        [response(401, {"error": {"message": f"bad auth {secret}"}})],
        captured,
    )
    client = OpenAICompatibleClient(make_settings(tmp_path))
    with caplog.at_level(logging.WARNING), pytest.raises(LLMError) as error:
        asyncio.run(client.ocr("vision-test", b"png", "recognize", "norm1000"))
    assert error.value.code == "llm_auth_failed"
    assert secret not in str(error.value)
    assert secret not in caplog.text


def test_platform_55x_code_retries_then_maps(monkeypatch, tmp_path) -> None:
    captured = []
    install_client(
        monkeypatch,
        [response(400, {"error": {"code": "55001"}})] * 3,
        captured,
    )

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("backend.llm.client.asyncio.sleep", no_sleep)
    client = OpenAICompatibleClient(make_settings(tmp_path))
    with pytest.raises(LLMError) as error:
        asyncio.run(client.ocr("vision-test", b"png", "recognize", "norm1000"))
    assert len(captured) == 3
    assert error.value.code == "llm_platform_unavailable"


def test_numeric_references_and_long_findings_do_not_reject_review():
    from backend.llm.client import ReviewResponse

    response = ReviewResponse.model_validate(
        {
            "issues": [
                {
                    "original_text": "不等试",
                    "problem": "问题说明" * 200,
                    "block_ids": [1, "2", "b3"],
                    "confidence": None,
                },
                {"original_text": "数轴", "problem": "待核对"},
            ]
        }
    )
    assert len(response.issues) == 2
    assert response.issues[0].block_ids == ["b1", "b2", "b3"]
    assert len(response.issues[0].problem) == 800
    assert response.issues[0].confidence == 0.5
