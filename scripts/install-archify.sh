#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

if [[ "${SKIP_ARCHIFY:-}" == "1" ]]; then
  log_step "Skipping Archify skills (SKIP_ARCHIFY=1)"
  exit 0
fi

if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
  echo "Please run this script as your regular user (not root/sudo)." >&2
  exit 1
fi

if (( $# > 0 )); then
  echo "Usage: $0" >&2
  exit 1
fi

# Native Claude Code/Antigravity and user-local Pi may not be on PATH yet.
export PATH="$HOME/.local/bin:$PATH"
agents=()
for agent in codex claude opencode pi agy; do
  if command -v "$agent" >/dev/null 2>&1; then
    agents+=("$agent")
  else
    log_step "$agent not installed; skipping its Archify skills"
  fi
done
if (( ${#agents[@]} == 0 )); then
  log_step "No supported coding agents installed; skipping Archify"
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
  log_step "Installing Python for Archify setup"
  sudo pacman -S --noconfirm --needed python
fi

# Existing/custom pairs need no downloads, Node.js or doctor execution.
needs_install=$(python3 "$SCRIPT_DIR/archify-skills.py" --needs-install "${agents[@]}")
if [[ "$needs_install" == "1" ]]; then
  missing_packages=()
  for dependency in curl:curl node:nodejs; do
    if ! command -v "${dependency%%:*}" >/dev/null 2>&1; then
      missing_packages+=("${dependency#*:}")
    fi
  done
  if (( ${#missing_packages[@]} > 0 )); then
    log_step "Installing Archify dependencies"
    sudo pacman -S --noconfirm --needed "${missing_packages[@]}"
  fi
fi

log_step "Setting up Archify for: ${agents[*]} (existing copies are preserved)"
python3 "$SCRIPT_DIR/archify-skills.py" "${agents[@]}"
