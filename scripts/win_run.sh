#!/bin/sh
# 在 Windows 开发机（zybnr，Tailscale 100.74.62.127，SSH 别名 luigi-dev）上运行渲染服务的命令。
# 用法：
#   scripts/win_run.sh sync                         # 把 render_service/ 同步到 D:\kj-render\app\render_service
#   scripts/win_run.sh test [pytest 参数...]        # 同步后在 Windows 上运行 render_service 的 pytest
#   scripts/win_run.sh exec <PowerShell 命令>       # 在 Windows 上 D:\kj-render\app 目录执行任意命令
#   scripts/win_run.sh fetch <远程相对路径> <本地目录>  # 从 D:\kj-render\app 拉取文件（例如 test-output）
#
# Windows 环境（已装好）：Python 3.12 venv D:\kj-render\venv（含 playwright 1.65.2、pymupdf、python-pptx、fastapi、uvicorn、pytest、httpx），
# Chromium 在 D:\kj-render\ms-playwright，LibreOffice 在 C:\Program Files\LibreOffice\program\soffice.com，
# 思源黑体 CN 已安装到系统字体，示例课件在 D:\kj-render\examples。
# 新增 Python 依赖：scripts/win_run.sh exec "D:\kj-render\venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple <包>"
set -eu
HOST="${WIN_HOST:-luigi-dev}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REMOTE='D:/kj-render/app'
ENVSET='$env:PLAYWRIGHT_BROWSERS_PATH="D:\kj-render\ms-playwright"; $env:EXAMPLE_DIR="D:\kj-render\examples"; $env:SOFFICE_BIN="C:\Program Files\LibreOffice\program\soffice.com"; $env:PYTHONIOENCODING="utf-8"; [Console]::OutputEncoding=[Text.Encoding]::UTF8; Set-Location D:\kj-render\app;'
SSH="ssh -o BatchMode=yes -o LogLevel=ERROR"

run_ps() {
  # 以 EncodedCommand 方式执行，避免引号和编码问题
  enc=$(printf '%s' "\$ProgressPreference='SilentlyContinue'; $ENVSET $1" | iconv -f UTF-8 -t UTF-16LE | base64)
  $SSH "$HOST" "powershell -NoProfile -NonInteractive -EncodedCommand $enc" 2>&1 | grep -v -E '^#< CLIXML|^<Objs|^luigi-dev -> '
}

sync() {
  tmp=$(mktemp -t render_service).tgz
  (cd "$ROOT" && COPYFILE_DISABLE=1 tar -czf "$tmp" --exclude '.venv' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.local' render_service)
  $SSH "$HOST" "powershell -NoProfile -Command \"New-Item -ItemType Directory -Force D:\kj-render\app | Out-Null; if (Test-Path D:\kj-render\app\render_service) { Remove-Item -Recurse -Force D:\kj-render\app\render_service }\"" >/dev/null 2>&1
  scp -q -o BatchMode=yes -o LogLevel=ERROR "$tmp" "$HOST:$REMOTE/render_service.tgz"
  run_ps "tar -xzf render_service.tgz; Remove-Item render_service.tgz; 'synced'"
  rm -f "$tmp"
}

cmd="${1:-}"; [ $# -gt 0 ] && shift
case "$cmd" in
  sync) sync ;;
  test) sync; run_ps "D:\kj-render\venv\Scripts\python.exe -m pytest render_service $* ; 'EXIT=' + \$LASTEXITCODE" ;;
  exec) run_ps "$*" ;;
  fetch) mkdir -p "$2"; scp -q -r -o BatchMode=yes -o LogLevel=ERROR "$HOST:$REMOTE/$1" "$2/" ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
