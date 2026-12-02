"""Temporary Windows renderer session used by Stage 3 acceptance scripts."""

from __future__ import annotations

import os
import secrets
import subprocess
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
WIN_RUN = ROOT / "scripts" / "win_run.sh"


class WindowsRenderer:
    def __init__(self) -> None:
        self.host = os.environ.get("STAGE3_RENDER_HOST", "100.74.62.127")
        self.port = int(os.environ.get("STAGE3_RENDER_PORT", "8080"))
        self.base_url = f"http://{self.host}:{self.port}"
        self.token = secrets.token_urlsafe(36)
        self.run_id = uuid.uuid4().hex[:12]
        self.pid_path = f"D:\\kj-render\\app\\stage3-{self.run_id}.pid"
        self.stdout_path = f"D:\\kj-render\\app\\stage3-{self.run_id}.out.log"
        self.stderr_path = f"D:\\kj-render\\app\\stage3-{self.run_id}.err.log"
        self.stop_path = f"D:\\kj-render\\app\\stage3-{self.run_id}.stop"
        self.rule_name = f"ZYBPPTcheck Stage3 temporary {self.run_id}"
        self.remote_session: subprocess.Popen[str] | None = None
        self.started = False
        self.firewall_added = False

    def __enter__(self) -> "WindowsRenderer":
        self.start()
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        self.stop()

    def _exec(self, command: str, allow_failure: bool = False) -> str:
        result = subprocess.run(
            [str(WIN_RUN), "exec", command],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode and not allow_failure:
            raise RuntimeError(f"Windows renderer command failed ({result.returncode})")
        return result.stdout.strip()

    def _healthy(self) -> bool:
        try:
            response = httpx.get(f"{self.base_url}/health", timeout=2, trust_env=False)
            return response.is_success
        except httpx.HTTPError:
            return False

    def start(self) -> None:
        port_check = (
            f"$listener = Get-NetTCPConnection -LocalPort {self.port} -State Listen "
            "-ErrorAction SilentlyContinue; if ($listener) { 'busy' } else { 'free' }"
        )
        if self._exec(port_check).splitlines()[-1:] != ["free"]:
            raise RuntimeError("Windows renderer port is already in use")
        start_command = (
            f"$env:RENDER_TOKEN='{self.token}'; "
            "$process = Start-Process "
            "-FilePath 'D:\\kj-render\\venv\\Scripts\\python.exe' "
            "-ArgumentList @('-m','uvicorn','render_service.app:app',"
            f"'--host','0.0.0.0','--port','{self.port}','--workers','1') "
            "-WorkingDirectory 'D:\\kj-render\\app' -PassThru -WindowStyle Hidden "
            f"-RedirectStandardOutput '{self.stdout_path}' "
            f"-RedirectStandardError '{self.stderr_path}'; "
            f"Set-Content -Path '{self.pid_path}' -Value $process.Id; 'started'; "
            f"while (-not (Test-Path '{self.stop_path}')) {{ Start-Sleep -Seconds 1 }}"
        )
        self.remote_session = subprocess.Popen(
            [str(WIN_RUN), "exec", start_command],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.started = True
        if self._wait_healthy(25):
            return
        firewall_command = (
            f"New-NetFirewallRule -DisplayName '{self.rule_name}' -Direction Inbound "
            "-Action Allow -Protocol TCP "
            f"-LocalPort {self.port} -RemoteAddress 100.64.0.0/10 -Profile Any "
            "| Out-Null; if (Get-NetFirewallRule -DisplayName "
            f"'{self.rule_name}' -ErrorAction SilentlyContinue) "
            "{ 'firewall-added' } else { throw 'firewall setup failed' }"
        )
        self._exec(firewall_command)
        self.firewall_added = True
        if not self._wait_healthy(25):
            self.stop()
            raise RuntimeError("Windows renderer health check failed")

    def _wait_healthy(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.remote_session and self.remote_session.poll() is not None:
                return False
            if self._healthy():
                return True
            time.sleep(0.5)
        return False

    def stop(self) -> None:
        if self.started:
            stop_command = (
                f"New-Item -ItemType File -Force '{self.stop_path}' | Out-Null; "
                f"if (Test-Path '{self.pid_path}') {{ "
                f"$rendererId = [int](Get-Content '{self.pid_path}'); "
                "taskkill /T /F /PID $rendererId | Out-Null }; "
                f"Remove-Item -Force '{self.stop_path}','{self.pid_path}',"
                f"'{self.stdout_path}','{self.stderr_path}' -ErrorAction SilentlyContinue"
            )
            self._exec(stop_command, allow_failure=True)
            if self.remote_session:
                try:
                    self.remote_session.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    self.remote_session.terminate()
                    self.remote_session.wait(timeout=5)
            self.started = False
        if self.firewall_added:
            self._exec(
                f"Remove-NetFirewallRule -DisplayName '{self.rule_name}' "
                "-ErrorAction SilentlyContinue",
                allow_failure=True,
            )
            self.firewall_added = False
