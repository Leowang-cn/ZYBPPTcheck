"""Stateless rendering API. Run from repository root with render_service.app:app."""

from __future__ import annotations

import asyncio
import hmac
import importlib.metadata
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, SecretStr
from starlette.datastructures import UploadFile

from .config import Settings
from .errors import RenderError


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not app.state.settings.render_token:
        raise RuntimeError("RENDER_TOKEN must be set")
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.state.settings = Settings()
app.state.render_slots = asyncio.Semaphore(app.state.settings.render_concurrency)


class CoursewareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    cookie: SecretStr


class RequestGuard:
    """Authenticate before reading bodies; cap chunked and multipart uploads too."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        response_started = False

        async def safe_send(message: dict[str, Any]) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        if scope["type"] != "http":
            await self.app(scope, receive, safe_send)
            return
        config = app.state.settings
        headers = dict(scope.get("headers", []))
        if scope["path"] != "/health":
            actual = headers.get(b"authorization", b"")
            expected = f"Bearer {config.render_token}".encode()
            if not config.render_token or not hmac.compare_digest(actual, expected):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(
                    scope, receive, safe_send
                )
                return
        limit = config.max_upload_mb * 1024 * 1024
        try:
            size = int(headers.get(b"content-length", b"0"))
        except ValueError:
            await JSONResponse({"error": "invalid_content_length"}, status_code=400)(
                scope, receive, safe_send
            )
            return
        if size > limit:
            await JSONResponse({"error": "upload_too_large"}, status_code=413)(
                scope, receive, safe_send
            )
            return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise RenderError(413, "upload_too_large")
            return message

        # Errors are converted by route handling, before a response begins.
        try:
            await self.app(scope, limited_receive, safe_send)
        except RenderError as exc:
            await JSONResponse({"error": exc.error}, status_code=exc.status_code)(
                scope, receive, safe_send
            )
        except Exception:
            # Never forward a traceback that may include remote URLs or request data.
            if not response_started:
                await JSONResponse({"error": "render_failed"}, status_code=500)(
                    scope, receive, safe_send
                )


app.add_middleware(RequestGuard)


@app.exception_handler(RenderError)
async def render_error(request: Request, exc: RenderError) -> JSONResponse:
    return JSONResponse({"error": exc.error}, status_code=exc.status_code)


# Never echo Pydantic validation input (it could contain Cookie credentials).


@app.exception_handler(RequestValidationError)
async def validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse({"error": "invalid_request"}, status_code=422)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"error": "render_failed"}, status_code=500)


@app.get("/health")
async def health() -> dict[str, Any]:
    versions = {}
    for package in ("fastapi", "playwright", "PyMuPDF", "python-pptx"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = "missing"
    fonts = []
    from .process import run_process

    try:
        output = await run_process(["fc-list", ":", "family"], timeout=10)
        fonts = sorted(set(output.decode(errors="replace").splitlines()))
    except Exception:
        fonts = ["fontconfig unavailable; inspect installed system fonts"]
    try:
        output = await run_process(
            [app.state.settings.soffice_bin, "--version"], timeout=10
        )
        versions["libreoffice"] = output.decode(errors="replace").strip()
    except Exception:
        versions["libreoffice"] = "unavailable"
    return {"ok": True, "versions": versions, "fonts": fonts}


async def upload(
    request: Request, suffixes: set[str], directory: Path
) -> tuple[Path, str | None]:
    async with request.form(
        max_files=1,
        max_fields=1,
        max_part_size=app.state.settings.max_upload_mb * 1024 * 1024,
    ) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise RenderError(422, "file_required")
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in suffixes:
            raise RenderError(415, "unsupported_file_type")
        target = directory / ("upload" + suffix)
        size = 0
        with target.open("wb") as stream:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > app.state.settings.max_upload_mb * 1024 * 1024:
                    raise RenderError(413, "upload_too_large")
                stream.write(chunk)
        entry = form.get("entry")
        return target, str(entry) if isinstance(entry, str) else None


@app.post("/render/pptx")
async def pptx(request: Request) -> dict[str, Any]:
    from .pptx_render import render_pptx

    async with app.state.render_slots:
        with tempfile.TemporaryDirectory(prefix="render-") as tmp:
            path, _ = await upload(request, {".pptx"}, Path(tmp))
            return await render_pptx(path, app.state.settings)


@app.post("/render/html")
async def html(request: Request) -> dict[str, Any]:
    from .html_render import render_html
    from .security import safe_extract_zip, choose_html_entry, readonly_tree

    async with app.state.render_slots:
        with tempfile.TemporaryDirectory(prefix="render-") as tmp:
            directory = Path(tmp)
            path, entry = await upload(request, {".html", ".htm", ".zip"}, directory)
            if path.suffix == ".zip":
                content = directory / "content"
                await asyncio.to_thread(
                    safe_extract_zip, path, content, app.state.settings
                )
                path = choose_html_entry(content, entry)
            with readonly_tree(path.parent):
                return await render_html(path, app.state.settings)


@app.post("/render/courseware")
async def courseware(body: CoursewareRequest) -> dict[str, Any]:
    from .courseware_render import render_courseware

    async with app.state.render_slots:
        try:
            async with asyncio.timeout(7200):
                return await render_courseware(
                    body.url, body.cookie.get_secret_value(), app.state.settings
                )
        finally:
            body.cookie = SecretStr("")
