#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

REGDOM="${WIRELESS_REGDOM-DK}"
REGDOM_FILE="/etc/conf.d/wireless-regdom"

if [[ ! "$REGDOM" =~ ^[A-Z]{2}$ ]]; then
  echo "WIRELESS_REGDOM must be a two-letter uppercase country code (for example DK)." >&2
  exit 1
fi

if ! command -v iw >/dev/null 2>&1; then
  echo "iw not found; install iw and wireless-regdb before configuring Wi-Fi." >&2
  exit 1
fi

if [[ ! -r /usr/lib/firmware/regulatory.db ]]; then
  echo "Wi-Fi regulatory database missing; run: sudo pacman -S --needed wireless-regdb" >&2
  exit 1
fi

# wireless-regdb's udev rule reads this file when cfg80211 loads.
log_step "Saving Wi-Fi regulatory country ${REGDOM} in ${REGDOM_FILE}"
sudo install -d -m 755 /etc/conf.d
sudo tee "$REGDOM_FILE" >/dev/null <<EOF
# Wi-Fi country for wireless-regdb's set-wireless-regdom helper.
# Use the country where the computer is physically located.
WIRELESS_REGDOM="${REGDOM}"
EOF

log_step "Requesting Wi-Fi regulatory country ${REGDOM} without restarting NetworkManager"
sudo iw reg set "$REGDOM"
log_step "Country saved; check iw reg get and iw list. Reboot if the adapter still disables 5 GHz."
