#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

if [[ "${SKIP_ANTIGRAVITY:-}" == "1" ]]; then
  log_step "Skipping Antigravity CLI (SKIP_ANTIGRAVITY=1)"
  exit 0
fi

if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
  echo "Please run this script as your regular user (not root/sudo)." >&2
  exit 1
fi

is_installed() {
  command -v agy >/dev/null 2>&1 || [[ -x "$HOME/.local/bin/agy" ]]
}

if is_installed; then
  log_step "Antigravity CLI already installed; skipping official installer"
  exit 0
fi

missing_packages=()
for package in curl tar; do
  if ! pacman -Q "$package" >/dev/null 2>&1; then
    missing_packages+=("$package")
  fi
done
if (( ${#missing_packages[@]} > 0 )); then
  log_step "Installing Antigravity CLI dependencies"
  sudo pacman -S --noconfirm --needed "${missing_packages[@]}"
fi

TEMP_DIR=$(mktemp -d)
trap 'rm -rf "$TEMP_DIR"' EXIT

log_step "Installing Antigravity CLI via the official installer"
# Download completely before executing; upstream verifies the release checksum.
curl -fsSL https://antigravity.google/cli/install.sh -o "$TEMP_DIR/install.sh"
bash "$TEMP_DIR/install.sh" --dir "$HOME/.local/bin"

if ! is_installed; then
  echo "The Antigravity CLI installer did not install agy." >&2
  exit 1
fi

log_step "Antigravity CLI is ready. Run agy to sign in."
