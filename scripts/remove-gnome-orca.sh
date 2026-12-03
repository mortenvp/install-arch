#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

if [[ "${SKIP_GNOME_ORCA_REMOVAL:-}" == "1" ]]; then
  log_step "Skipping GNOME screen reader removal (SKIP_GNOME_ORCA_REMOVAL=1)"
  exit 0
fi

if ! pacman -Q orca >/dev/null 2>&1; then
  log_step "GNOME screen reader (orca) not installed; skipping removal"
  exit 0
fi

# Remove only the screen reader, not its dependencies or the stably-orca-bin IDE.
log_step "Removing GNOME screen reader (orca)"
sudo pacman -R --noconfirm orca
