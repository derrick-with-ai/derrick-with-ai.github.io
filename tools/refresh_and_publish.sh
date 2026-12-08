#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
cache="$HOME/.local/share/cb-site-usage"
mkdir -p "$cache/studio-claude"
exec >> "$cache/publish.log" 2>&1
printf '\nUsage refresh started %s\n' "$(date -u +%FT%TZ)"

if [ -f "$cache/config.env" ]; then
  # shellcheck disable=SC1090
  source "$cache/config.env"
fi

if ! git diff --cached --quiet; then
  printf 'Refusing to publish with pre-existing staged changes\n' >&2
  exit 1
fi

if [ -n "${STUDIO_CLAUDE_REMOTE:-}" ]; then
  rsync -a --include='*/' --include='*.jsonl' --exclude='*' "$STUDIO_CLAUDE_REMOTE" "$cache/studio-claude/" || true
fi

exclude_args=()
if [ "${#CLAUDE_EXCLUDE_PATHS[@]:-0}" -gt 0 ]; then
  exclude_args=(--exclude "${CLAUDE_EXCLUDE_PATHS[@]}")
fi

python3 tools/refresh_usage.py \
  --claude-dirs "$HOME/.claude/projects" "$cache/studio-claude" \
  --ledger "$cache/claude_ledger.json" \
  --antigravity-dirs "$HOME/.gemini/antigravity/brain" \
  --antigravity-ledger "$cache/antigravity_ledger.json" \
  --codex-dirs "$HOME/.codex" \
  --codex-ledger "$cache/codex_ledger.json" \
  --every-hours 0.25 \
  --out usage.json \
  --sync-html index.html harness.html \
  "${exclude_args[@]}"

git pull --rebase --autostash origin main || true
if ! git diff --quiet -- usage.json index.html harness.html; then
  git add -- usage.json index.html harness.html
  git commit -m "Usage snapshot $(date -u +%FT%H:%MZ)"
  git push origin main
else
  printf 'Usage snapshot unchanged\n'
fi
