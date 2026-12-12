#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

log_step "Cleaning up legacy npm-global conflicts"
"$SCRIPT_DIR/cleanup-npm-global-conflicts.sh"

log_step "Installing base packages"
"$SCRIPT_DIR/install-packages.sh" "$SCRIPT_DIR/../packages/base.packages"

if [[ "${SKIP_WIRELESS_REGDOM:-}" == "1" ]]; then
  log_step "Skipping Wi-Fi regulatory domain setup (SKIP_WIRELESS_REGDOM=1)"
else
  log_step "Configuring Wi-Fi regulatory domain"
  "$SCRIPT_DIR/configure-wireless-regdom.sh"
fi

log_step "Removing GNOME screen reader if present"
"$SCRIPT_DIR/remove-gnome-orca.sh"

log_step "Optional Steam setup"
"$SCRIPT_DIR/install-steam.sh"

log_step "Installing Warp terminal"
"$SCRIPT_DIR/install-warp-terminal.sh"

log_step "Installing AUR packages"
"$SCRIPT_DIR/install-aur-packages.sh" "$SCRIPT_DIR/../packages/aur.packages"

log_step "Installing Shatter Shell from Git"
"$SCRIPT_DIR/install-shatter-shell.sh"

log_step "Installing GitHub Tray GNOME extension"
"$SCRIPT_DIR/install-github-tray.sh"

log_step "Installing upstream tools"
"$SCRIPT_DIR/install-upstream-tools.sh"
