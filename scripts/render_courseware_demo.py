#!/usr/bin/env python3
"""Manual URL acceptance. Credentials are read from env/getpass, never from disk."""
from __future__ import annotations
import base64
import getpass
import os
from pathlib import Path
import sys
import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/render_courseware_demo.py <url>")
        return 2
    token = os.environ.get("RENDER_TOKEN") or getpass.getpass("RENDER_TOKEN: ")
    cookie = os.environ.pop("COURSEWARE_COOKIE", "") or getpass.getpass(
        "完整 Cookie 请求头: "
    )
    service = os.environ.get("RENDER_SERVICE_URL", "http://127.0.0.1:8080").rstrip("/")
    try:
        with httpx.Client(timeout=7200, trust_env=False) as client:
            response = client.post(
                service + "/render/courseware",
                json={"url": sys.argv[1], "cookie": cookie},
                headers={"Authorization": f"Bearer {token}"},
            )
        if response.status_code != 200:
            # Do not print request/response bodies, URLs or exception reprs.
            print(f"Render failed: HTTP {response.status_code}")
            return 1
        result = response.json()
        output = Path("test-output/courseware")
        output.mkdir(parents=True, exist_ok=True)
        for page in result["pages"]:
            (output / f"page-{page['index']:03d}.png").write_bytes(
                base64.b64decode(page["png_base64"])
            )
        print(f"Rendered {len(result['pages'])} pages into {output}")
        return 0
    except (httpx.HTTPError, ValueError, KeyError):
        print("Render request failed; check service connectivity and configuration.")
        return 1
    finally:
        cookie = ""
        token = ""


if __name__ == "__main__":
    raise SystemExit(main())
