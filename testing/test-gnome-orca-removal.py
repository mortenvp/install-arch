#!/usr/bin/env python3
"""Test GNOME Orca removal with isolated, mocked pacman and sudo commands."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")


class OrcaRemovalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.bins = self.directory / "bin"
        self.bins.mkdir()
        (self.bins / "dirname").symlink_to(shutil.which("dirname"))
        self.log = self.directory / "commands.log"
        self.log.touch()
        self.removed = self.directory / "removed"
        mocks = {
            "pacman": '''printf 'pacman %s\\n' "$*" >> "$TEST_COMMAND_LOG"
case "$*" in
  '-Q orca')
    [[ "$TEST_ORCA_INSTALLED" == "1" && ! -e "$TEST_REMOVED" ]]
    ;;
  '-R --noconfirm orca')
    if [[ "$TEST_REMOVE_STATUS" != "0" ]]; then
      exit "$TEST_REMOVE_STATUS"
    fi
    : > "$TEST_REMOVED"
    ;;
  *) exit 99 ;;
esac
''',
            "sudo": '''printf 'sudo %s\\n' "$*" >> "$TEST_COMMAND_LOG"
exec "$@"
''',
        }
        for name, contents in mocks.items():
            command = self.bins / name
            command.write_text(f"#!{BASH}\nset -euo pipefail\n{contents}")
            command.chmod(0o755)
        self.env = dict(
            os.environ,
            PATH=str(self.bins),
            TEST_COMMAND_LOG=str(self.log),
            TEST_REMOVED=str(self.removed),
            TEST_ORCA_INSTALLED="1",
            TEST_REMOVE_STATUS="0",
        )
        self.env.pop("SKIP_GNOME_ORCA_REMOVAL", None)

    def run_script(self, **overrides):
        return subprocess.run(
            [BASH, str(ROOT / "scripts/remove-gnome-orca.sh")],
            env=dict(self.env, **overrides),
            input="",
            capture_output=True,
            text=True,
            timeout=5,
        )

    def test_removes_only_screen_reader_and_is_idempotent(self):
        for _ in range(2):
            result = self.run_script()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [
            "pacman -Q orca",
            "sudo pacman -R --noconfirm orca",
            "pacman -R --noconfirm orca",
            "pacman -Q orca",
        ])
        self.assertTrue(self.removed.exists())

    def test_absent_package_does_not_use_sudo(self):
        result = self.run_script(TEST_ORCA_INSTALLED="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["pacman -Q orca"])
        self.assertFalse(self.removed.exists())

    def test_skip_does_not_query_or_remove_packages(self):
        result = self.run_script(SKIP_GNOME_ORCA_REMOVAL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text(), "")
        self.assertFalse(self.removed.exists())

    def test_removal_failure_propagates(self):
        result = self.run_script(TEST_REMOVE_STATUS="7")
        self.assertEqual(result.returncode, 7)
        self.assertFalse(self.removed.exists())


if __name__ == "__main__":
    unittest.main()
