"""Run the Stage 2 main-service integration against the Windows renderer."""

from __future__ import annotations

import csv
import io
import os
import secrets
import subprocess
import sys
import time
import uuid
import zipfile
from io import BytesIO
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
WIN_RUN = ROOT / "scripts" / "win_run.sh"
RENDER_HOST = os.environ.get("STAGE2_RENDER_HOST", "100.74.62.127")
RENDER_PORT = 8080
EXAMPLE_DIR = Path(os.environ.get("EXAMPLE_DIR", ROOT / "example"))
PPTX_NAME = (
    "【新版模板-重制审核版】不等式的性质（沪教）"
    "v4（定稿）.pptx"
)
PLAYER_NAME = "player.html"


def win_exec(command: str, allow_failure: bool = False) -> str:
    result = subprocess.run(
        [str(WIN_RUN), "exec", command],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode and not allow_failure:
        raise RuntimeError(
            "scripts/win_run.sh exec failed; remote output was suppressed"
        )
    return result.stdout.strip()


def wait_for_renderer(
    remote_session: subprocess.Popen, timeout_s: float = 20.0
) -> bool:
    deadline = time.monotonic() + timeout_s
    url = f"http://{RENDER_HOST}:{RENDER_PORT}/health"
    while time.monotonic() < deadline:
        if remote_session.poll() is not None:
            return False
        try:
            response = httpx.get(url, timeout=2, trust_env=False)
            if response.is_success:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def check_port_free() -> None:
    command = (
        "$listener = Get-NetTCPConnection -LocalPort 8080 -State Listen "
        "-ErrorAction SilentlyContinue; if ($listener) { 'busy' } else { 'free' }"
    )
    if win_exec(command).splitlines()[-1:] != ["free"]:
        raise RuntimeError(
            "Windows port 8080 is already in use; refusing to stop an existing process"
        )


def verify_examples() -> tuple[Path, Path]:
    pptx = EXAMPLE_DIR / PPTX_NAME
    player = EXAMPLE_DIR / PLAYER_NAME
    missing = [str(path) for path in (pptx, player) if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "Required stage 2 examples are missing: " + ", ".join(missing)
        )
    return pptx, player


def run_integration() -> None:
    pptx_path, player_path = verify_examples()
    token = secrets.token_urlsafe(36)
    run_id = uuid.uuid4().hex[:12]
    pid_path = f"D:\\kj-render\\app\\stage2-{run_id}.pid"
    stdout_path = f"D:\\kj-render\\app\\stage2-{run_id}.out.log"
    stderr_path = f"D:\\kj-render\\app\\stage2-{run_id}.err.log"
    stop_path = f"D:\\kj-render\\app\\stage2-{run_id}.stop"
    rule_name = f"ZYBPPTcheck Stage2 temporary {run_id}"
    started = False
    firewall_added = False
    integration_passed = False
    remote_session = None

    check_port_free()
    try:
        start_command = (
            f"$env:RENDER_TOKEN='{token}'; "
            "$process = Start-Process "
            "-FilePath 'D:\\kj-render\\venv\\Scripts\\python.exe' "
            "-ArgumentList @('-m','uvicorn','render_service.app:app',"
            "'--host','0.0.0.0','--port','8080','--workers','1') "
            "-WorkingDirectory 'D:\\kj-render\\app' -PassThru -WindowStyle Hidden "
            f"-RedirectStandardOutput '{stdout_path}' "
            f"-RedirectStandardError '{stderr_path}'; "
            f"Set-Content -Path '{pid_path}' -Value $process.Id; 'started'; "
            f"while (-not (Test-Path '{stop_path}')) {{ Start-Sleep -Seconds 1 }}"
        )
        remote_session = subprocess.Popen(
            [str(WIN_RUN), "exec", start_command],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        started = True

        if not wait_for_renderer(remote_session, timeout_s=25):
            firewall_command = (
                f"New-NetFirewallRule -DisplayName '{rule_name}' -Direction Inbound "
                "-Action Allow -Protocol TCP -LocalPort 8080 "
                "-RemoteAddress 100.64.0.0/10 -Profile Any | Out-Null; "
                f"if (Get-NetFirewallRule -DisplayName '{rule_name}' "
                "-ErrorAction SilentlyContinue) { 'firewall-added' } "
                "else { throw 'Unable to add the temporary Tailscale firewall rule' }"
            )
            win_exec(firewall_command)
            firewall_added = True
            if not wait_for_renderer(remote_session, timeout_s=25):
                raise RuntimeError(
                    "Renderer health check failed from the local machine"
                )

        from backend.config import Settings
        from backend.main import create_app

        data_dir = ROOT / "test-output" / f"stage2-{run_id}"
        settings = Settings.from_env(
            {
                "APP_ENV": "development",
                "DATABASE_URL": f"sqlite:///{data_dir / 'app.sqlite'}",
                "DATA_DIR": str(data_dir),
                "STORAGE_PROVIDER": "local",
                "RENDER_SERVICE_URL": f"http://{RENDER_HOST}:{RENDER_PORT}",
                "RENDER_TOKEN": token,
                "REDIS_URL": "redis://127.0.0.1:6380/0",
                "MAX_UPLOAD_MB": "200",
                "DEFAULT_OCR_MODEL": "fake-ocr",
                "DEFAULT_REVIEW_MODEL": "fake-review",
            },
            data_dir / "missing.env",
        )
        app = create_app(settings)
        with TestClient(app) as client:
            with (
                pptx_path.open("rb") as pptx_file,
                player_path.open("rb") as player_file,
            ):
                response = client.post(
                    "/api/jobs",
                    data={
                        "title": "阶段 2 集成验收",
                        "urls": "[]",
                        "prompt_text": "FakeLLM integration verification",
                    },
                    files=[
                        (
                            "files",
                            (
                                PPTX_NAME,
                                pptx_file,
                                "application/vnd.openxmlformats-"
                                "officedocument.presentationml.presentation",
                            ),
                        ),
                        ("files", (PLAYER_NAME, player_file, "text/html")),
                    ],
                )
            response.raise_for_status()
            job_id = response.json()["job_id"]
            deadline = time.monotonic() + 900
            while time.monotonic() < deadline:
                job = client.get(f"/api/jobs/{job_id}").json()
                if job["status"] in {"done", "failed", "partial"}:
                    break
                time.sleep(1)
            else:
                raise TimeoutError("Stage 2 job did not finish within 15 minutes")
            if job["status"] != "done":
                states = [
                    (cw["display_name"], cw["status"], cw["error"])
                    for cw in job["coursewares"]
                ]
                raise AssertionError(f"Integration job failed: {states!r}")

            counts = {
                cw["display_name"]: cw["page_count"]
                for cw in job["coursewares"]
            }
            if counts.get(PPTX_NAME) != 17 or counts.get(PLAYER_NAME) != 1:
                raise AssertionError(f"Unexpected rendered page counts: {counts!r}")
            for courseware in job["coursewares"]:
                pages = client.get(
                    f"/api/coursewares/{courseware['id']}/pages"
                ).json()["items"]
                if len(pages) != counts[courseware["display_name"]]:
                    raise AssertionError(
                        "Persisted page count does not match renderer output"
                    )

            csv_response = client.get(f"/api/jobs/{job_id}/export/issues.csv")
            csv_response.raise_for_status()
            csv_rows = list(
                csv.reader(io.StringIO(csv_response.content.decode("utf-8-sig")))
            )
            expected_header = [
                "文件名",
                "页码",
                "问题类型",
                "问题",
                "建议修正",
                "是否人工确认",
            ]
            if csv_rows[0] != expected_header or any(len(row) != 6 for row in csv_rows):
                raise AssertionError("CSV header or column count is incorrect")
            if len(csv_rows) != 19:
                    raise AssertionError(
                        f"Expected 18 FakeLLM issues, got {len(csv_rows) - 1}"
                    )

            zip_response = client.get(f"/api/jobs/{job_id}/export/images.zip")
            zip_response.raise_for_status()
            with zipfile.ZipFile(BytesIO(zip_response.content)) as archive:
                names = archive.namelist()
                originals = [name for name in names if "/原图/" in name]
                annotated = [name for name in names if "/标注图/" in name]
                if len(originals) != 18 or len(annotated) != 18:
                    raise AssertionError(
                        "ZIP should have 18 original and annotated images; "
                        f"got {len(originals)}, {len(annotated)}"
                    )
                if not all(
                    archive.read(name).startswith(b"\x89PNG\r\n\x1a\n")
                    for name in originals
                ):
                    raise AssertionError(
                        "ZIP original image contents are not PNG files"
                    )
            print(
                "Stage 2 integration passed: PPTX=17 pages, player.html=1 page, "
                "CSV=18 issues, ZIP=36 PNGs"
            )
            print(f"Local integration artifacts: {data_dir}")
            integration_passed = True
    finally:
        cleanup_parts = []
        if started:
            if not integration_passed:
                diagnostic = (
                    f"if (Test-Path '{pid_path}') {{ "
                    f"$rendererId = [int](Get-Content '{pid_path}'); "
                    f"Get-Process -Id $rendererId -ErrorAction SilentlyContinue "
                    "| Select-Object Id,ProcessName,HasExited; "
                    "Get-NetTCPConnection -LocalPort 8080 -State Listen "
                    "-ErrorAction SilentlyContinue | Select-Object "
                    "LocalAddress,LocalPort,OwningProcess; "
                    "} else { 'renderer-pid-missing' }; "
                    f"'--- renderer stderr ---'; if (Test-Path '{stderr_path}') "
                    f"{{ Get-Content '{stderr_path}' -Tail 40 }}; "
                    f"'--- renderer stdout ---'; if (Test-Path '{stdout_path}') "
                    f"{{ Get-Content '{stdout_path}' -Tail 40 }}; "
                    "'--- local renderer health ---'; "
                    "try { (Invoke-WebRequest -UseBasicParsing "
                    "http://127.0.0.1:8080/health -TimeoutSec 2).StatusCode } "
                    "catch { $_.Exception.GetType().Name }"
                )
                print(win_exec(diagnostic, allow_failure=True), file=sys.stderr)
            cleanup_parts.append(
                f"if (Test-Path '{pid_path}') {{ "
                f"$rendererId = [int](Get-Content '{pid_path}'); "
                "taskkill /T /F /PID $rendererId | Out-Null; "
                f"Remove-Item '{pid_path}' -Force -ErrorAction SilentlyContinue }}; "
                f"Set-Content -Path '{stop_path}' -Value 'stop'; "
                "Start-Sleep -Seconds 1; "
                f"Remove-Item '{stop_path}','{stdout_path}','{stderr_path}' "
                "-Force -ErrorAction SilentlyContinue"
            )
        if firewall_added:
            cleanup_parts.append(
                f"Get-NetFirewallRule -DisplayName '{rule_name}' "
                "-ErrorAction SilentlyContinue "
                "| Remove-NetFirewallRule -ErrorAction SilentlyContinue"
            )
        if cleanup_parts:
            win_exec("; ".join(cleanup_parts), allow_failure=True)
        if remote_session is not None:
            try:
                remote_session.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                remote_session.terminate()
                remote_session.communicate(timeout=5)
        if started:
            remaining = win_exec(
                "$listener = Get-NetTCPConnection -LocalPort 8080 "
                "-State Listen -ErrorAction SilentlyContinue; "
                "if ($listener) { 'listening' } else { 'stopped' }",
                allow_failure=True,
            )
            if remaining.splitlines()[-1:] == ["listening"]:
                raise RuntimeError("Windows renderer still has a listener on port 8080")


if __name__ == "__main__":
    try:
        run_integration()
    except Exception as exc:
        print(f"Stage 2 integration failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
