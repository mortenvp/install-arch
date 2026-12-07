#!/usr/bin/env python3
"""Test Playwright setup offline with mocked packages, downloads, and Chromium."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
NODE = shutil.which("node")


@unittest.skipIf(os.geteuid() == 0 or NODE is None, "Requires a normal user and Node.js")
class PlaywrightTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.home = self.directory / "home with spaces"
        self.bins = self.directory / "bin"
        self.prefix = self.home / ".local"
        for path in (self.home, self.bins, self.prefix / "bin"):
            path.mkdir(parents=True, exist_ok=True)
        for name in ("install-playwright.sh", "ensure-user-npm-global.sh", "logging.sh"):
            shutil.copyfile(ROOT / "scripts" / name, self.directory / name)
            (self.directory / name).chmod(0o755)
        for name in ("bash", "dirname", "mkdir"):
            (self.bins / name).symlink_to(shutil.which(name))
        self.log = self.directory / "commands.jsonl"
        self.env = dict(os.environ, HOME=str(self.home), PATH=str(self.bins), TEST_LOG=str(self.log))
        for key in ("USER_NPM_PREFIX", "NPM_CONFIG_PREFIX", "TEST_MISSING_PACKAGES",
                    "TEST_NPM_MISSING", "TEST_INSTALL_FAILURE", "TEST_SUDO_FAILURE",
                    "TEST_LAUNCH_FAILURE", "TEST_PAGE_FAILURE"):
            self.env.pop(key, None)
        self.mock("pacman", """
assert sys.argv[1] == '-Q'
sys.exit(1 if sys.argv[2] in os.environ.get('TEST_MISSING_PACKAGES', '').split(':') else 0)
""")
        self.mock("sudo", """
assert sys.argv[1:5] == ['pacman', '-S', '--noconfirm', '--needed']
sys.exit(int(os.environ.get('TEST_SUDO_FAILURE', '0')))
""")
        self.mock("npm", """
args = sys.argv[1:]
assert args in (['--version'], ['list', '-g', '--depth=0', 'playwright'], ['install', '-g', 'playwright'])
if args == ['--version']:
    print('11.0.0')
if args[:1] == ['list']:
    sys.exit(1 if os.environ.get('TEST_NPM_MISSING') == '1' else 0)
""")
        self.mock("npx", "raise AssertionError('Do not resolve project-local or on-demand packages')\n")
        self.mock("node", f"os.execv({NODE!r}, [{NODE!r}, *sys.argv[1:]])\n")
        self.install_fixture(self.prefix)

    def mock(self, name, body, directory=None):
        path = (directory or self.bins) / name
        path.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "with open(os.environ['TEST_LOG'], 'a') as log:\n"
            f"    log.write(json.dumps({{'command': {name!r}, 'args': sys.argv[1:]}}) + '\\n')\n"
            + body
        )
        path.chmod(0o755)

    def install_fixture(self, prefix):
        (prefix / "bin").mkdir(parents=True, exist_ok=True)
        self.mock("playwright", """
assert sys.argv[1:] == ['install', 'chromium']
sys.exit(int(os.environ.get('TEST_INSTALL_FAILURE', '0')))
""", prefix / "bin")
        module = prefix / "lib/node_modules/playwright"
        module.mkdir(parents=True)
        (module / "index.js").write_text("""
const fs = require('node:fs');
function log(command, args = []) {
  fs.appendFileSync(process.env.TEST_LOG, JSON.stringify({command, args}) + '\\n');
}
exports.chromium = {
  async launch(options) {
    log('browser-launch', [options]);
    if (process.env.TEST_LAUNCH_FAILURE === '1') throw new Error('Missing native library');
    return {
      async newPage() {
        return {
          async setContent(html) { log('page-content', [html]); },
          async title() { return process.env.TEST_PAGE_FAILURE === '1' ? 'wrong' : 'Playwright check'; },
        };
      },
      async close() { log('browser-close'); },
    };
  },
};
""")

    def run_script(self, success=True, **overrides):
        self.log.write_text("")
        result = subprocess.run(
            [BASH, str(self.directory / "install-playwright.sh")],
            env=dict(self.env, **overrides), input="", capture_output=True, text=True, timeout=20,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.commands("npx"), [])
        return result

    def commands(self, command=None):
        commands = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [c for c in commands if command is None or c["command"] == command]

    def test_existing_npm_install_still_installs_chromium_and_verifies_launch(self):
        self.run_script()
        self.assertEqual(self.commands("sudo"), [])
        self.assertFalse(any(c["args"] == ['install', '-g', 'playwright'] for c in self.commands("npm")))
        self.assertEqual(self.commands("playwright")[0]["args"], ["install", "chromium"])
        self.assertEqual(self.commands("browser-launch")[0]["args"], [{"headless": True}])
        self.assertEqual(len(self.commands("browser-close")), 1)

    def test_missing_npm_package_is_installed(self):
        self.run_script(TEST_NPM_MISSING="1")
        self.assertIn(["install", "-g", "playwright"], [c["args"] for c in self.commands("npm")])

    def test_only_missing_arch_dependencies_are_installed_before_browser(self):
        self.run_script(TEST_MISSING_PACKAGES="nss:alsa-lib")
        self.assertEqual(self.commands("sudo")[0]["args"],
                         ["pacman", "-S", "--noconfirm", "--needed", "alsa-lib", "nss"])
        commands = [c["command"] for c in self.commands()]
        self.assertLess(commands.index("sudo"), commands.index("playwright"))

    def test_pacman_failure_stops_before_npm_and_browsers(self):
        result = self.run_script(success=False, TEST_MISSING_PACKAGES="nss", TEST_SUDO_FAILURE="43")
        self.assertEqual(result.returncode, 43)
        self.assertEqual(self.commands("npm"), [])
        self.assertEqual(self.commands("playwright"), [])

    def test_browser_download_failure_stops_before_launch(self):
        result = self.run_script(success=False, TEST_INSTALL_FAILURE="44")
        self.assertEqual(result.returncode, 44)
        self.assertEqual(self.commands("node"), [])

    def test_launch_failure_is_fatal_even_after_successful_install(self):
        result = self.run_script(success=False, TEST_LAUNCH_FAILURE="1")
        self.assertIn("Playwright Chromium verification failed", result.stderr)
        self.assertIn("Missing native library", result.stderr)

    def test_page_failure_closes_browser_and_is_fatal(self):
        result = self.run_script(success=False, TEST_PAGE_FAILURE="1")
        self.assertIn("Page check failed", result.stderr)
        self.assertEqual(len(self.commands("browser-close")), 1)

    def test_custom_prefix_is_used_instead_of_other_path_executables(self):
        custom = self.home / "custom npm prefix"
        self.install_fixture(custom)
        self.mock("playwright", "raise AssertionError('Wrong Playwright executable')\n")
        self.run_script(USER_NPM_PREFIX=str(custom))
        self.assertEqual(self.commands("node")[0]["args"],
                         ["-", str(custom / "lib/node_modules/playwright")])


if __name__ == "__main__":
    unittest.main()
