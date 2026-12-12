#!/usr/bin/env python3
"""Test Wi-Fi country setup using isolated files and mocked sudo/iw commands."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
PACKAGE_STEPS = (
    "cleanup-npm-global-conflicts",
    "install-packages",
    "remove-gnome-orca",
    "install-steam",
    "install-warp-terminal",
    "install-aur-packages",
    "install-shatter-shell",
    "install-github-tray",
    "install-upstream-tools",
)


class WirelessRegdomTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.bins = self.directory / "bin"
        self.bins.mkdir()
        # No host sudo, iw, systemctl or package manager is reachable.
        for name in ("bash", "dirname", "install", "tee"):
            (self.bins / name).symlink_to(shutil.which(name))
        self.log = self.directory / "commands.log"
        self.log.touch()
        self.config = self.directory / "etc/conf.d/wireless-regdom"
        self.database = self.directory / "usr/lib/firmware/regulatory.db"
        self.database.parent.mkdir(parents=True)
        self.database.touch()
        self.scripts = self.directory / "scripts"
        self.scripts.mkdir()
        script = (ROOT / "scripts/configure-wireless-regdom.sh").read_text()
        script = script.replace("/etc/conf.d", str(self.config.parent))
        script = script.replace("/usr/lib/firmware/regulatory.db", str(self.database))
        self.script = self.scripts / "configure-wireless-regdom.sh"
        self.script.write_text(script)
        self.script.chmod(0o755)
        shutil.copy(ROOT / "scripts/logging.sh", self.scripts / "logging.sh")
        self.mock(
            "sudo",
            'printf "sudo %s\\n" "$*" >> "$TEST_COMMAND_LOG"\n'
            'case "$1" in install|tee|iw) ;; *) exit 99;; esac\n'
            'if [[ "$1" == tee && "${TEST_TEE_FAILURE:-0}" == 1 ]]; then exit 1; fi\n'
            'exec "$@"\n',
        )
        self.mock(
            "iw",
            'printf "iw %s\\n" "$*" >> "$TEST_COMMAND_LOG"\n'
            '[[ "$*" == "reg set "* ]] || exit 99\n'
            'exit "${TEST_IW_STATUS:-0}"\n',
        )
        self.env = dict(os.environ, PATH=str(self.bins), TEST_COMMAND_LOG=str(self.log))
        self.env.pop("WIRELESS_REGDOM", None)

    def mock(self, name, content):
        path = self.bins / name
        path.write_text(f"#!{BASH}\nset -euo pipefail\n" + content)
        path.chmod(0o755)

    def run_script(self, **overrides):
        self.log.write_text("")
        return subprocess.run(
            [BASH, str(self.script)],
            env=dict(self.env, **overrides),
            input="",
            capture_output=True,
            text=True,
            timeout=5,
        )

    def commands(self):
        return self.log.read_text().splitlines()

    def test_defaults_to_denmark_and_is_repeatable(self):
        expected = (
            "# Wi-Fi country for wireless-regdb's set-wireless-regdom helper.\n"
            "# Use the country where the computer is physically located.\n"
            'WIRELESS_REGDOM="DK"\n'
        )
        for _ in range(2):
            result = self.run_script()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.config.read_text(), expected)
            self.assertEqual(
                self.commands(),
                [
                    f"sudo install -d -m 755 {self.config.parent}",
                    f"sudo tee {self.config}",
                    "sudo iw reg set DK",
                    "iw reg set DK",
                ],
            )

    def test_override_replaces_previous_country(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text('WIRELESS_REGDOM="DK"\n')
        result = self.run_script(WIRELESS_REGDOM="DE")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('WIRELESS_REGDOM="DE"\n', self.config.read_text())
        self.assertNotIn('WIRELESS_REGDOM="DK"', self.config.read_text())
        self.assertEqual(self.commands()[-1], "iw reg set DE")

    def test_invalid_country_fails_before_changes(self):
        for value in ("", "dk", "00", "DNK", "DK; echo invalid", "DK\nDE"):
            with self.subTest(value=value):
                result = self.run_script(WIRELESS_REGDOM=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("two-letter uppercase country code", result.stderr)
                self.assertFalse(self.config.exists())
                self.assertEqual(self.commands(), [])

    def test_missing_iw_fails_before_changes(self):
        (self.bins / "iw").unlink()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("iw not found", result.stderr)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.commands(), [])

    def test_missing_database_fails_with_package_instruction(self):
        self.database.unlink()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sudo pacman -S --needed wireless-regdb", result.stderr)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.commands(), [])

    def test_write_failure_does_not_change_runtime_country(self):
        result = self.run_script(TEST_TEE_FAILURE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.config.exists())
        self.assertFalse(any("reg set" in command for command in self.commands()))

    def test_iw_failure_is_propagated(self):
        result = self.run_script(TEST_IW_STATUS="7")
        self.assertEqual(result.returncode, 7)
        self.assertIn('WIRELESS_REGDOM="DK"', self.config.read_text())
        self.assertNotIn("Country saved;", result.stdout)

    def run_installer(self, skip, **overrides):
        installer = (ROOT / "install.sh").read_text()
        path = self.directory / "install.sh"
        path.write_text(installer)
        package_installer = ROOT / "scripts/install-all.sh"
        shutil.copy(package_installer, self.scripts / "install-all.sh")
        for name in (*PACKAGE_STEPS, "apply-config"):
            step = self.scripts / f"{name}.sh"
            content = f'#!{BASH}\nprintf "{name}\\n" >> "$TEST_COMMAND_LOG"\n'
            status = {
                "install-packages": "TEST_BASE_STATUS",
                "install-upstream-tools": "TEST_UPSTREAM_STATUS",
            }.get(name)
            if status:
                content += 'exit "${' + status + ':-0}"\n'
            step.write_text(content)
            step.chmod(0o755)
        skips = {
            name: "1"
            for name in re.findall(
                r"\$\{(SKIP_[A-Z_]+):-\}", installer + package_installer.read_text()
            )
        }
        skips["SKIP_WIRELESS_REGDOM"] = skip
        environment = dict(self.env, **skips)
        environment.update(overrides)
        self.log.write_text("")
        return subprocess.run(
            [BASH, str(path)],
            env=environment,
            input="",
            capture_output=True,
            text=True,
            timeout=5,
        )

    @unittest.skipIf(os.geteuid() == 0, "The full installer intentionally refuses root")
    def test_installer_configures_after_package_installation(self):
        result = self.run_installer(skip="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertEqual(commands[:2], list(PACKAGE_STEPS[:2]))
        self.assertEqual(commands[-1], "apply-config")
        self.assertLess(commands.index("install-packages"), commands.index("iw reg set DK"))
        self.assertLess(commands.index("iw reg set DK"), commands.index("remove-gnome-orca"))
        packages = (ROOT / "packages/base.packages").read_text().splitlines()
        self.assertIn("wireless-regdb", packages)

    @unittest.skipIf(os.geteuid() == 0, "The full installer intentionally refuses root")
    def test_installer_skip_preserves_existing_country(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text('WIRELESS_REGDOM="DE"\n')
        result = self.run_installer(skip="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Skipping Wi-Fi regulatory domain setup", result.stdout)
        self.assertEqual(self.commands(), [*PACKAGE_STEPS, "apply-config"])
        self.assertEqual(self.config.read_text(), 'WIRELESS_REGDOM="DE"\n')

    @unittest.skipIf(os.geteuid() == 0, "The full installer intentionally refuses root")
    def test_upstream_failure_does_not_block_country_configuration(self):
        result = self.run_installer(skip="0", TEST_UPSTREAM_STATUS="9")
        self.assertEqual(result.returncode, 9)
        self.assertIn('WIRELESS_REGDOM="DK"', self.config.read_text())
        commands = self.commands()
        self.assertLess(commands.index("iw reg set DK"), commands.index("install-upstream-tools"))
        self.assertEqual(commands[-1], "install-upstream-tools")
        self.assertNotIn("apply-config", commands)

    @unittest.skipIf(os.geteuid() == 0, "The full installer intentionally refuses root")
    def test_base_package_failure_stops_before_country_configuration(self):
        result = self.run_installer(skip="0", TEST_BASE_STATUS="8")
        self.assertEqual(result.returncode, 8)
        self.assertEqual(self.commands(), list(PACKAGE_STEPS[:2]))
        self.assertFalse(self.config.exists())


if __name__ == "__main__":
    unittest.main()
