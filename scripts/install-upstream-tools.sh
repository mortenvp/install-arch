#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

log_step "Installing upstream tools"

if ! command -v curl >/dev/null 2>&1; then
  log_step "curl not found; installing curl"
  sudo pacman -S --noconfirm --needed curl
fi

"$SCRIPT_DIR/install-devbox.sh"
"$SCRIPT_DIR/install-uv.sh"
"$SCRIPT_DIR/install-antigravity.sh"

if [[ "${SKIP_CLAUDE_CODE:-}" == "1" ]]; then
  log_step "Skipping Claude Code (SKIP_CLAUDE_CODE=1)"
else
  "$SCRIPT_DIR/install-claude-code.sh"
fi

"$SCRIPT_DIR/install-herdr.sh"
"$SCRIPT_DIR/install-blip-ai.sh"
"$SCRIPT_DIR/install-tailscale.sh"
"$SCRIPT_DIR/install-pi-dev.sh"
"$SCRIPT_DIR/install-pi-agent-stuff.sh"
"$SCRIPT_DIR/install-herdr-agent-resume.sh"
"$SCRIPT_DIR/install-herdr-worktrees.sh"
"$SCRIPT_DIR/install-playwright.sh"
"$SCRIPT_DIR/install-archify.sh"
