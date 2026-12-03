#!/usr/bin/env python3
"""Test cache retention setup without sudo or changes to host services."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
DROP_IN = "[Service]\nExecStart=\nExecStart=/usr/bin/paccache -r -k 2\n"


class PaccacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.bins = self.directory / "bin"
        self.bins.mkdir()
        for name in ("dirname", "install", "tee"):
            (self.bins / name).symlink_to(shutil.which(name))
        self.log = self.directory / "systemctl.log"
        self.log.touch()
        self.runtime = self.directory / "run/systemd/system"
        self.runtime.mkdir(parents=True)
        self.units = self.directory / "usr/lib/systemd/system"
        self.units.mkdir(parents=True)
        (self.units / "paccache.timer").touch()
        self.config = self.directory / "etc/systemd/system"
        script = (ROOT / "scripts/enable-paccache.sh").read_text()
        for path in ("/run/systemd/system", "/usr/lib/systemd/system", "/etc/systemd/system"):
            script = script.replace(path, str(self.directory / path.lstrip("/")))
        self.script = self.directory / "enable-paccache.sh"
        self.script.write_text(script)
        shutil.copy(ROOT / "scripts/logging.sh", self.directory / "logging.sh")
        sudo = self.bins / "sudo"
        sudo.write_text(f'#!{BASH}\nexec "$@"\n')
        sudo.chmod(0o755)
        systemctl = self.bins / "systemctl"
        systemctl.write_text(
            f'#!{BASH}\n'
            'printf "%s\\n" "$*" >> "$TEST_SYSTEMCTL_LOG"\n'
            'case "$1" in\n'
            '  is-enabled) printf "%s\\n" "${TEST_ENABLED:-disabled}";;\n'
            '  is-active) printf "%s\\n" "${TEST_ACTIVE:-inactive}";;\n'
            '  daemon-reload) exit "${TEST_RELOAD_STATUS:-0}";;\n'
            'esac\n'
        )
        systemctl.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bins), TEST_SYSTEMCTL_LOG=str(self.log))

    def run_script(self, **overrides):
        self.log.write_text("")
        return subprocess.run(
            [BASH, str(self.script)],
            env=dict(self.env, **overrides),
            capture_output=True,
            text=True,
            timeout=5,
        )

    def test_configures_timer_and_cleans_immediately(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.config / "paccache.service.d/retention.conf").read_text(), DROP_IN)
        self.assertEqual(
            self.log.read_text().splitlines(),
            [
                "daemon-reload",
                "is-enabled paccache.timer",
                "is-active paccache.timer",
                "enable --now paccache.timer",
                "start paccache.service",
            ],
        )

    def test_already_enabled_timer_still_updates_retention_and_cleans(self):
        for _ in range(2):
            result = self.run_script(TEST_ENABLED="enabled", TEST_ACTIVE="active")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((self.config / "paccache.service.d/retention.conf").read_text(), DROP_IN)
            commands = self.log.read_text().splitlines()
            self.assertEqual(commands[0], "daemon-reload")
            self.assertEqual(commands[-1], "start paccache.service")
            self.assertNotIn("enable --now paccache.timer", commands)

    def test_enabled_inactive_timer_is_started(self):
        result = self.run_script(TEST_ENABLED="enabled", TEST_ACTIVE="inactive")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("enable --now paccache.timer", self.log.read_text().splitlines())

    def test_missing_systemctl_skips(self):
        (self.bins / "systemctl").unlink()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("systemctl not available", result.stdout)
        self.assertFalse(self.config.exists())

    def test_without_running_systemd_skips(self):
        self.runtime.rmdir()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("systemd is not PID 1", result.stdout)
        self.assertFalse(self.config.exists())

    def test_missing_timer_skips(self):
        (self.units / "paccache.timer").unlink()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("unit not found", result.stdout)
        self.assertFalse(self.config.exists())

    def test_reload_failure_stops_before_cleanup(self):
        result = self.run_script(TEST_RELOAD_STATUS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_text().splitlines(), ["daemon-reload"])


if __name__ == "__main__":
    unittest.main()
