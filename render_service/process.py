"""Bounded subprocess execution with cross-platform descendant cleanup."""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path
from .errors import RenderError


async def run_process(
    command: list[str], timeout: float, cwd: Path | None = None
) -> bytes:
    kwargs = {"start_new_session": True} if os.name != "nt" else {}
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **kwargs,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await process.communicate()
        raise RenderError(504, "subprocess_timeout") from None
    if process.returncode:
        raise RenderError(422, "conversion_failed")
    return stdout
