#!/bin/sh
# Install without overwriting an unrelated pre-commit hook.
set -eu
ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"
HOOKS=$(git rev-parse --git-path hooks)
mkdir -p "$HOOKS"
HOOK="$HOOKS/pre-commit"
if [ -f "$HOOK" ] && ! grep -q 'ZYBPPTcheck secret check' "$HOOK"; then
  echo 'Existing pre-commit hook found. Add scripts/check_secrets.sh to it manually.' >&2
  exit 1
fi
cat > "$HOOK" <<'HOOK'
#!/bin/sh
# ZYBPPTcheck secret check
ROOT=$(git rev-parse --show-toplevel)
exec "$ROOT/scripts/check_secrets.sh"
HOOK
chmod +x "$HOOK" "$ROOT/scripts/check_secrets.sh"
echo 'Installed pre-commit secret check.'
