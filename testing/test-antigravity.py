#!/usr/bin/env python3
"""Test Antigravity CLI installation with isolated homes and mocked downloads."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
INSTALLER_URL = "https://antigravity.google/cli/install.sh"


@unittest.skipIf(os.geteuid() == 0, "Installation must run as a normal user")
class AntigravityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.bins = self.directory / "bin"
        self.bins.mkdir()
        for name in ("bash", "dirname", "mktemp", "rm", "cp", "mkdir", "chmod"):
            executable = shutil.which(name)
            self.assertIsNotNone(executable, f"Test dependency missing: {name}")
            (self.bins / name).symlink_to(executable)
        for name in (
            "install-antigravity.sh", "install-upstream-tools.sh", "install-all.sh",
            "logging.sh",
        ):
            path = self.directory / name
            shutil.copyfile(ROOT / "scripts" / name, path)
            path.chmod(0o755)
        self.home = self.directory / "home with spaces"
        self.home.mkdir()
        self.tmp = self.directory / "temporary downloads"
        self.tmp.mkdir()
        self.log = self.directory / "commands.log"
        self.log.touch()
        self.fixture = self.directory / "official-installer.sh"
        self.fixture.write_text(
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            'printf "run installer\\n" >> "$TEST_LOG"\n'
            '[[ "$#" == 2 && "$1" == --dir && "$2" == "$HOME/.local/bin" ]] || exit 97\n'
            '[[ "${TEST_INSTALL_FAILURE:-}" != 1 ]] || exit 42\n'
            '[[ "${TEST_NOOP_INSTALLER:-}" != 1 ]] || exit 0\n'
            'mkdir -p "$2"\n'
            # Catch any attempt to launch the agent or authenticate during setup.
            'printf \'#!/bin/sh\\necho "AGENT EXECUTED" >> "$TEST_LOG"\\nexit 99\\n\' > "$2/agy"\n'
            '[[ "${TEST_NONEXECUTABLE:-}" == 1 ]] || chmod 755 "$2/agy"\n'
        )
        self.env = dict(
            os.environ,
            PATH=str(self.bins),
            HOME=str(self.home),
            TMPDIR=str(self.tmp),
            TEST_LOG=str(self.log),
            TEST_INSTALLER=str(self.fixture),
        )
        for key in (
            "SKIP_ANTIGRAVITY", "SKIP_CLAUDE_CODE", "TEST_MISSING_PACKAGES",
            "TEST_PACKAGE_FAILURE", "TEST_CURL_FAILURE", "TEST_INSTALL_FAILURE",
            "TEST_NOOP_INSTALLER", "TEST_NONEXECUTABLE",
        ):
            self.env.pop(key, None)
        self.mock(
            "pacman",
            """
[[ "$1" == -Q ]] || exit 99
case " ${TEST_MISSING_PACKAGES:-} " in
  *" $2 "*) exit 1 ;;
  *) exit 0 ;;
esac
""",
        )
        self.mock(
            "sudo",
            '[[ "$*" == "pacman -S --noconfirm --needed "* ]] || exit 98\n'
            'exit "${TEST_PACKAGE_FAILURE:-0}"\n',
        )
        self.mock(
            "curl",
            f"""
[[ "$#" == 4 && "$1" == -fsSL && "$2" == {INSTALLER_URL} && "$3" == -o ]] || exit 98
cp "$TEST_INSTALLER" "$4"
# Leave executable partial content to ensure failed downloads are never run.
[[ "${{TEST_CURL_FAILURE:-}}" != 1 ]] || exit 22
""",
        )

    @property
    def binary(self):
        return self.home / ".local/bin/agy"

    def mock(self, name, body):
        path = self.bins / name
        path.write_text(
            f"#!{BASH}\nset -euo pipefail\n"
            f'printf \'%s\\n\' "{name} $*" >> "$TEST_LOG"\n' + body
        )
        path.chmod(0o755)

    def run_script(self, name="install-antigravity.sh", *, success=True, **overrides):
        self.log.write_text("")
        result = subprocess.run(
            [BASH, str(self.directory / name)],
            env=dict(self.env, **overrides),
            input="",
            capture_output=True,
            text=True,
            start_new_session=True,
            timeout=10,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.tmp.iterdir()), [], "Temporary downloads not removed")
        self.assertNotIn("AGENT EXECUTED", self.commands())
        return result

    def commands(self):
        return self.log.read_text().splitlines()

    def existing_binary(self, *, on_path=False):
        path = self.bins / "agy" if on_path else self.binary
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n# existing user installation\nexit 0\n")
        path.chmod(0o755)
        return path

    def test_skip_does_not_query_packages_download_or_install(self):
        self.run_script(SKIP_ANTIGRAVITY="1")
        self.assertEqual(self.commands(), [])
        self.assertFalse((self.home / ".local").exists())

    def test_installs_official_cli_without_launching_it_and_rerun_is_a_noop(self):
        self.run_script()
        self.assertTrue(os.access(self.binary, os.X_OK))
        self.assertIn("run installer", self.commands())
        downloads = [line for line in self.commands() if line.startswith("curl ")]
        self.assertEqual(len(downloads), 1)
        self.assertIn(INSTALLER_URL, downloads[0])
        self.assertFalse(any(line.startswith("sudo ") for line in self.commands()))
        self.assertFalse((self.home / ".gemini").exists())
        self.run_script()
        self.assertEqual(self.commands(), [])

    def test_existing_binary_is_preserved_on_path_or_outside_path(self):
        for on_path in (False, True):
            with self.subTest(on_path=on_path):
                path = self.existing_binary(on_path=on_path)
                before = path.read_bytes()
                self.run_script(TEST_MISSING_PACKAGES="curl tar")
                self.assertEqual(self.commands(), [])
                self.assertEqual(path.read_bytes(), before)
                path.unlink()

    def test_skip_preserves_an_existing_installation(self):
        path = self.existing_binary()
        before = path.read_bytes()
        self.run_script(SKIP_ANTIGRAVITY="1")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.commands(), [])

    def test_installs_only_missing_arch_dependencies_noninteractively(self):
        self.run_script(TEST_MISSING_PACKAGES="tar")
        self.assertIn("sudo pacman -S --noconfirm --needed tar", self.commands())

    def test_missing_curl_and_tar_are_installed_together(self):
        self.run_script(TEST_MISSING_PACKAGES="curl tar")
        self.assertIn("sudo pacman -S --noconfirm --needed curl tar", self.commands())

    def test_failed_dependency_install_stops_before_downloading(self):
        result = self.run_script(
            success=False, TEST_MISSING_PACKAGES="curl", TEST_PACKAGE_FAILURE="43"
        )
        self.assertEqual(result.returncode, 43)
        self.assertFalse(any(line.startswith("curl ") for line in self.commands()))
        self.assertFalse(self.binary.exists())

    def test_failed_download_is_not_executed_and_can_be_retried(self):
        result = self.run_script(success=False, TEST_CURL_FAILURE="1")
        self.assertEqual(result.returncode, 22)
        self.assertNotIn("run installer", self.commands())
        self.assertFalse(self.binary.exists())
        self.run_script()
        self.assertTrue(os.access(self.binary, os.X_OK))

    def test_failed_installer_is_reported(self):
        result = self.run_script(success=False, TEST_INSTALL_FAILURE="1")
        self.assertEqual(result.returncode, 42)
        self.assertFalse(self.binary.exists())

    def test_success_without_an_installed_command_is_reported_as_failure(self):
        result = self.run_script(success=False, TEST_NOOP_INSTALLER="1")
        self.assertIn("did not install agy", result.stderr)

    def test_nonexecutable_binary_is_reported_as_failure(self):
        result = self.run_script(success=False, TEST_NONEXECUTABLE="1")
        self.assertIn("did not install agy", result.stderr)
        self.assertFalse(os.access(self.binary, os.X_OK))

    def test_existing_gemini_installation_and_settings_are_not_changed(self):
        gemini = self.bins / "gemini"
        gemini.write_text("#!/bin/sh\nexit 99\n")
        gemini.chmod(0o755)
        settings = self.home / ".gemini/settings.json"
        settings.parent.mkdir()
        settings.write_text('{"general": {"theme": "user-choice"}}\n')
        before = (gemini.read_bytes(), settings.read_bytes())
        self.run_script()
        self.assertEqual((gemini.read_bytes(), settings.read_bytes()), before)
        self.assertTrue(os.access(self.binary, os.X_OK))

    def test_full_package_pipeline_installs_antigravity_and_honors_skip(self):
        for name in (
            "cleanup-npm-global-conflicts", "install-packages", "configure-wireless-regdom",
            "remove-gnome-orca",
            "install-steam", "install-warp-terminal", "install-aur-packages",
            "install-shatter-shell", "install-github-tray", "install-devbox",
            "install-uv", "install-claude-code", "install-herdr", "install-blip-ai",
            "install-tailscale", "install-pi-dev", "install-pi-agent-stuff",
            "install-herdr-agent-resume", "install-herdr-worktrees", "install-playwright",
            "install-archify",
        ):
            child = self.directory / f"{name}.sh"
            child.write_text(f'#!{BASH}\nprintf "step {name}\\n" >> "$TEST_LOG"\n')
            child.chmod(0o755)
        self.run_script("install-all.sh", SKIP_ANTIGRAVITY="1")
        self.assertFalse(self.binary.exists())
        self.assertNotIn("run installer", self.commands())
        self.assertIn("step install-playwright", self.commands())
        self.run_script("install-all.sh")
        self.assertTrue(os.access(self.binary, os.X_OK))
        self.assertIn("run installer", self.commands())
        self.assertIn("step install-playwright", self.commands())

    def test_gemini_is_not_installed_as_a_base_package(self):
        packages = (ROOT / "packages/base.packages").read_text().splitlines()
        self.assertNotIn("gemini-cli", packages)


if __name__ == "__main__":
    unittest.main()
