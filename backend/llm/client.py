"""OpenAI-compatible vision and text model client."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import random
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from ..config import Settings

logger = logging.getLogger("backend.llm")
T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class _ChatResponse:
    text: str
    status_code: int
    retry_count: int


class LLMError(RuntimeError):
    """A sanitized model error safe to persist or return to callers."""

    def __init__(
        self, code: str, message: str, status_code: int | None = None
    ):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.message = message


class OCRBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    bbox: list[float] | None = None
    type: str = "text"

    @field_validator("bbox")
    @classmethod
    def valid_bbox(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        if len(value) != 4 or any(not math.isfinite(item) for item in value):
            raise ValueError("bbox must contain four finite numbers")
        return value


class OCRResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    blocks: list[OCRBlock] = Field(default_factory=list)


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: str = "其他"
    severity: str = "low"
    original_text: str = ""
    problem: str = ""
    reason: str = ""
    suggestion: str = ""
    block_ids: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    evidence: str | None = None

    @field_validator("block_ids", mode="before")
    @classmethod
    def normalize_block_ids(cls, value: Any) -> list[str]:
        """Accept numeric block references without rejecting other findings."""
        if not isinstance(value, list):
            value = [] if value is None else [value]
        identifiers = []
        for item in value:
            identifier = str(item).strip()
            if identifier.isdecimal():
                identifier = "b" + identifier
            if identifier:
                identifiers.append(identifier)
        return identifiers

    @field_validator("confidence", mode="before")
    @classmethod
    def normalize_confidence(cls, value: Any) -> float:
        """Bad or missing self-assessments never invalidate an issue."""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.5
        return max(0.0, min(1.0, number)) if math.isfinite(number) else 0.5


class ReviewResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    issues: list[ReviewIssue] = Field(default_factory=list)


def extract_first_json_object(text: str) -> dict[str, Any]:
    """Decode the first complete JSON object, including fenced model output."""
    decoder = json.JSONDecoder()
    for start, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("No JSON object found")


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") in {"text", None}
        )
    return ""


def _platform_code(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("code", ""))
    return str(payload.get("code", ""))


def _response_format_unsupported(response: httpx.Response) -> bool:
    if response.status_code not in {400, 404, 422}:
        return False
    # Inspect transiently for compatibility; never log or expose the body.
    body = response.text.lower()
    return "response_format" in body or "json_object" in body


class OpenAICompatibleClient:
    """Chat client with bounded concurrency and sanitized retries."""

    def __init__(self, settings: Settings) -> None:
        self.base_url = settings.llm_base_url.rstrip("/")
        self.api_key = settings.llm_api_key
        self.timeout_s = settings.llm_timeout_s
        self.aggressive_retry = settings.llm_aggressive_retry
        self.semaphore = asyncio.Semaphore(max(1, settings.llm_concurrency))
        self.models = {
            str(item.get("name", "")): item for item in settings.llm_models
        }
        self._without_response_format: set[str] = set()

    def model(self, name: str) -> dict[str, Any]:
        return dict(self.models.get(name, {}))

    async def ocr(
        self, model: str, image_bytes: bytes, prompt: str, bbox_format: str
    ) -> dict[str, Any]:
        encoded = base64.b64encode(image_bytes).decode("ascii")
        content = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{encoded}"},
            },
        ]
        result = await self._validated_json(
            model,
            [{"role": "user", "content": content}],
            OCRResponse,
        )
        blocks: list[dict[str, Any]] = []
        for index, item in enumerate(result.blocks, 1):
            block: dict[str, Any] = {
                "id": f"b{index}",
                "text": item.text,
                "type": item.type,
            }
            if bbox_format != "none" and item.bbox is not None:
                block["bbox"] = item.bbox
            blocks.append(block)
        return {"blocks": blocks}

    async def review(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        image_bytes: bytes | None,
    ) -> dict[str, Any]:
        if image_bytes is None:
            content: Any = user_prompt
        else:
            encoded = base64.b64encode(image_bytes).decode("ascii")
            content = [
                {"type": "text", "text": user_prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                },
            ]
        result = await self._validated_json(
            model,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            ReviewResponse,
        )
        return {"issues": [item.model_dump() for item in result.issues]}

    async def _validated_json(
        self,
        model: str,
        messages: list[dict[str, Any]],
        response_type: type[T],
    ) -> T:
        failure_message = "模型返回内容不是有效 JSON"
        for validation_attempt in range(2):
            current_messages = messages
            if validation_attempt:
                current_messages = [
                    *messages,
                    {
                        "role": "user",
                        "content": (
                            "上一次输出不符合要求。请修正格式和字段类型，"
                            "只输出一个符合指定结构的 JSON 对象。"
                        ),
                    },
                ]
            chat_response = await self._chat(model, current_messages)
            try:
                value = extract_first_json_object(chat_response.text)
                return response_type.model_validate(value)
            except ValidationError:
                failure_message = "模型返回 JSON 结构无效"
                logger.warning(
                    "LLM JSON validation failed model=%s status=%d "
                    "empty_content=false retries=%d",
                    model,
                    chat_response.status_code,
                    chat_response.retry_count + validation_attempt,
                )
                if validation_attempt:
                    break
                await self._backoff(validation_attempt)
            except ValueError:
                failure_message = "模型返回内容不是有效 JSON"
                logger.warning(
                    "LLM JSON validation failed model=%s status=%d "
                    "empty_content=false retries=%d",
                    model,
                    chat_response.status_code,
                    chat_response.retry_count + validation_attempt,
                )
                if validation_attempt:
                    break
                await self._backoff(validation_attempt)
        raise LLMError("invalid_model_json", failure_message)

    async def _chat(
        self, model: str, messages: list[dict[str, Any]]
    ) -> _ChatResponse:
        if not self.base_url or not self.api_key:
            raise LLMError("llm_not_configured", "模型服务未配置")
        endpoint = f"{self.base_url}/chat/completions"
        config = self.models.get(model, {})
        extra_body = config.get("extra_body", {})
        if not isinstance(extra_body, dict):
            extra_body = {}
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }
        for key, value in extra_body.items():
            if key not in {"model", "messages", "response_format"}:
                payload[key] = value

        retry_count = 0
        saw_empty_content = False
        for attempt in range(3):
            request_payload = dict(payload)
            if model in self._without_response_format:
                request_payload.pop("response_format", None)
            try:
                response = await self._post(endpoint, request_payload)
                if (
                    "response_format" in request_payload
                    and _response_format_unsupported(response)
                ):
                    self._without_response_format.add(model)
                    request_payload.pop("response_format", None)
                    response = await self._post(endpoint, request_payload)
            except httpx.TimeoutException:
                if attempt == 2:
                    self._log_diagnostic(
                        model, None, saw_empty_content, retry_count
                    )
                    raise LLMError("llm_timeout", "模型请求超时") from None
                retry_count += 1
                await self._backoff(attempt)
                continue
            except httpx.HTTPError:
                if attempt == 2:
                    self._log_diagnostic(
                        model, None, saw_empty_content, retry_count
                    )
                    raise LLMError(
                        "llm_unavailable", "模型服务暂不可用"
                    ) from None
                retry_count += 1
                await self._backoff(attempt)
                continue

            platform_code = _platform_code(response)
            platform_55x = platform_code.startswith("55")
            retryable = (
                response.status_code == 429
                or 500 <= response.status_code < 600
                or 550 <= response.status_code <= 559
                or platform_55x
            )
            if response.is_success:
                try:
                    payload_out = response.json()
                    content = payload_out["choices"][0]["message"]["content"]
                    text = _content_text(content)
                except (KeyError, IndexError, TypeError, ValueError):
                    self._log_diagnostic(
                        model,
                        response.status_code,
                        saw_empty_content,
                        retry_count,
                    )
                    raise LLMError(
                        "invalid_model_response", "模型返回格式无效"
                    ) from None
                if not text.strip():
                    saw_empty_content = True
                    if attempt < 2:
                        logger.warning(
                            "LLM empty response retry model=%s "
                            "status=%d attempt=%d",
                            model,
                            response.status_code,
                            attempt + 1,
                        )
                        retry_count += 1
                        await self._backoff(attempt)
                        continue
                    self._log_diagnostic(
                        model,
                        response.status_code,
                        saw_empty_content,
                        retry_count,
                    )
                    raise LLMError(
                        "empty_model_response",
                        "模型返回空内容",
                        response.status_code,
                    )
                self._log_diagnostic(
                    model, response.status_code, saw_empty_content, retry_count
                )
                return _ChatResponse(text, response.status_code, retry_count)

            if retryable and attempt < 2:
                logger.warning(
                    "LLM request retry model=%s status=%d attempt=%d",
                    model,
                    response.status_code,
                    attempt + 1,
                )
                retry_count += 1
                await self._backoff(attempt)
                continue
            self._log_diagnostic(
                model, response.status_code, saw_empty_content, retry_count
            )
            code, message = self._map_error(response.status_code, platform_55x)
            raise LLMError(code, message, response.status_code)
        raise LLMError("llm_unavailable", "模型服务暂不可用")

    @staticmethod
    def _log_diagnostic(
        model: str,
        status_code: int | None,
        empty_content: bool,
        retry_count: int,
    ) -> None:
        logger.info(
            "LLM response model=%s status=%s empty_content=%s retries=%d",
            model,
            status_code,
            str(empty_content).lower(),
            retry_count,
        )

    async def _post(
        self, endpoint: str, payload: dict[str, Any]
    ) -> httpx.Response:
        async with (
            self.semaphore,
            httpx.AsyncClient(timeout=self.timeout_s) as client,
        ):
            headers = {"Authorization": f"Bearer {self.api_key}"}
            if self.aggressive_retry:
                headers["x-aggressive-retry"] = "true"
            return await client.post(
                endpoint,
                headers=headers,
                json=payload,
            )

    @staticmethod
    async def _backoff(attempt: int) -> None:
        delay = min(0.5 * (2**attempt) + random.random() * 0.15, 4.0)
        await asyncio.sleep(delay)

    @staticmethod
    def _map_error(status_code: int, platform_55x: bool) -> tuple[str, str]:
        if platform_55x or 500 <= status_code < 600:
            return "llm_platform_unavailable", "模型平台暂不可用"
        if status_code == 429:
            return "llm_rate_limited", "模型请求频率受限，请稍后重试"
        if status_code in {401, 403}:
            return "llm_auth_failed", "模型平台认证失败"
        if status_code == 404:
            return "llm_model_unavailable", "模型不存在或无权限"
        if status_code == 413:
            return "llm_payload_too_large", "模型请求图片过大"
        if status_code == 400:
            return "llm_bad_request", "模型请求参数无效"
        return "llm_request_failed", "模型请求失败"
