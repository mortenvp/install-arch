#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=scripts/logging.sh
source "$SCRIPT_DIR/logging.sh"

if [[ ${EUID:-$(id -u)} -eq 0 ]]; then
  echo "Please run this script as your regular user (not root/sudo)." >&2
  exit 1
fi

# Playwright's install-deps uses apt, not pacman. Install Chromium's native
# libraries explicitly; WebKit's Ubuntu fallback requires incompatible old ABIs.
runtime_packages=(
  alsa-lib at-spi2-core cairo dbus expat glib2 libcups libdrm
  libx11 libxcb libxcomposite libxdamage libxext libxfixes libxkbcommon
  libxrandr mesa nspr nss pango ttf-liberation
)
missing_packages=()
for package in "${runtime_packages[@]}"; do
  if ! pacman -Q "$package" >/dev/null 2>&1; then
    missing_packages+=("$package")
  fi
done
if (( ${#missing_packages[@]} > 0 )); then
  log_step "Installing Playwright Chromium runtime dependencies via pacman"
  sudo pacman -S --noconfirm --needed "${missing_packages[@]}"
fi

"$SCRIPT_DIR/ensure-user-npm-global.sh"

USER_NPM_PREFIX="${USER_NPM_PREFIX:-$HOME/.local}"
export NPM_CONFIG_PREFIX="$USER_NPM_PREFIX"
export PATH="$USER_NPM_PREFIX/bin:$PATH"

if npm list -g --depth=0 playwright >/dev/null 2>&1; then
  log_step "playwright already installed globally; skipping npm install"
else
  log_step "Installing playwright globally via npm (user-local)"
  npm install -g playwright
fi

# Use the global executable we just checked, never npx's project-local or
# on-demand package resolution. Keep host validation enabled.
log_step "Installing Playwright Chromium (Firefox/WebKit are not installed)"
"$USER_NPM_PREFIX/bin/playwright" install chromium

# Playwright can report missing libraries as a warning with exit status zero.
# A real launch makes a broken browser fail this step instead of looking ready.
log_step "Verifying Playwright Chromium can launch headlessly"
node - "$USER_NPM_PREFIX/lib/node_modules/playwright" <<'NODE'
const { chromium } = require(process.argv[2]);
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent('<title>Playwright check</title>');
    if (await page.title() !== 'Playwright check') throw new Error('Page check failed');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error('Playwright Chromium verification failed:', error);
  process.exitCode = 1;
});
NODE
