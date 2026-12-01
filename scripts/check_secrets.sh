#!/bin/sh
# Scan staged blobs only and report locations without disclosing matched values.
set -eu
cd "$(git rev-parse --show-toplevel)"
python3 - <<'PY'
import re
import subprocess
import sys

files = subprocess.check_output(
    ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"]
).split(b"\0")
failed = False
rules = [
    ("API key", rb"sk-[A-Za-z0-9_-]{12,}"),
    (
        "cloud credential",
        rb"(?i)(?:SecretKey|COS_SECRET_KEY|COS_SECRET_ID|RENDER_TOKEN|LLM_API_KEY)"
        rb"\s*[:=]\s*[\x22\x27]?[A-Za-z0-9_+/=-]{16,}",
    ),
    (
        "authorization credential",
        rb"Bearer [A-Za-z0-9._~+/-]{20,}={0,2}(?![A-Za-z0-9._~+/=-])",
    ),
    ("private key", rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    (
        "long base64",
        rb"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{160,}={0,2}(?![A-Za-z0-9+/])",
    ),
    (
        "cookie header",
        rb"(?i)(?:Cookie:|[\x22\x27]cookie[\x22\x27]\s*:)"
        rb"\s*[\x22\x27]?[A-Za-z0-9_]+=.{16,}",
    ),
]

for raw in files:
    if not raw:
        continue
    name = raw.decode("utf8", "surrogateescape")
    data = subprocess.check_output(["git", "show", ":" + name])
    # grep screens candidates; Python supplies portable lookarounds and redaction.
    probe = subprocess.run(
        [
            "grep",
            "-aEq",
            "sk-|SecretKey|COS_SECRET|RENDER_TOKEN|LLM_API_KEY|Bearer "
            "|PRIVATE KEY|Cookie:|cookie|[A-Za-z0-9+/]{160}",
        ],
        input=data,
    )
    if probe.returncode not in (0, 1):
        raise SystemExit("grep failed")
    if probe.returncode == 1:
        continue
    for number, line in enumerate(data.splitlines(), 1):
        for label, pattern in rules:
            if re.search(pattern, line):
                print(
                    f"{name}:{number}: suspected {label} (value redacted)",
                    file=sys.stderr,
                )
                failed = True

if failed:
    print("Secret scan failed. Remove credentials from staged content.", file=sys.stderr)
    raise SystemExit(1)
print("Secret scan passed (staged files).")
PY
