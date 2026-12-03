#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

if ! command -v systemctl >/dev/null 2>&1; then
  log_step "systemctl not available; skipping paccache timer enable"
  exit 0
fi

if [[ ! -d /run/systemd/system ]]; then
  log_step "systemd is not PID 1; skipping paccache timer enable"
  exit 0
fi

if [[ ! -e /usr/lib/systemd/system/paccache.timer && ! -e /etc/systemd/system/paccache.timer ]]; then
  log_step "paccache.timer unit not found; skipping"
  exit 0
fi

log_step "Configuring paccache to keep the latest two cached package versions"
sudo install -d -m 755 /etc/systemd/system/paccache.service.d
sudo tee /etc/systemd/system/paccache.service.d/retention.conf >/dev/null <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/bin/paccache -r -k 2
EOF
sudo systemctl daemon-reload

is_enabled="$(systemctl is-enabled paccache.timer 2>/dev/null || true)"
is_active="$(systemctl is-active paccache.timer 2>/dev/null || true)"
if [[ "$is_enabled" == "enabled" && "$is_active" == "active" ]]; then
  log_step "paccache.timer already enabled and active"
else
  log_step "Enabling paccache.timer"
  sudo systemctl enable --now paccache.timer
fi

log_step "Cleaning old cached packages now (keeping two versions)"
sudo systemctl start paccache.service
