#!/usr/bin/env python3
"""Exercise Archify installation offline in disposable homes; never run an agent."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
SPEC = importlib.util.spec_from_file_location("archify_skills", ROOT / "scripts/archify-skills.py")
INSTALLER = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "dont_write_bytecode", True):
    SPEC.loader.exec_module(INSTALLER)


@unittest.skipIf(os.geteuid() == 0, "Installation must run as a normal user")
class ArchifyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.home = self.directory / "home with spaces"
        self.bins = self.directory / "bin"
        self.fixtures = self.directory / "fixtures"
        self.tmp = self.directory / "temporary downloads"
        for path in (self.home, self.bins, self.fixtures, self.tmp):
            path.mkdir()
        self.log = self.directory / "commands.jsonl"
        self.log.touch()
        for name in ("bash", "dirname", "python3"):
            (self.bins / name).symlink_to(shutil.which(name))
        for name in ("install-archify.sh", "archify-skills.py", "install-upstream-tools.sh", "logging.sh"):
            path = self.directory / name
            shutil.copyfile(ROOT / "scripts" / name, path)
            path.chmod(0o755)
        self.hashes = {}
        self.archive("archify", {
            "SKILL.md": b"---\nname: archify\ndescription: Test skill\n---\n",
            "bin/archify.mjs": b"// doctor is mocked, not executed\n",
            "LICENSE": b"fixture license\n",
        })
        for relative in INSTALLER.COMPANION_FILES:
            path = self.fixtures / "archify-pr" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"---\nname: archify-pr\n---\n" if relative == "SKILL.md"
                             else b"// fixture; doctor is mocked, not executed\n")
        self.refresh_pins()
        self.env = dict(os.environ, PATH=str(self.bins), HOME=str(self.home), TMPDIR=str(self.tmp),
                        TEST_LOG=str(self.log), TEST_FIXTURES=str(self.fixtures))
        for key in ("SKIP_ARCHIFY", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "CODEX_HOME",
                    "PI_CODING_AGENT_DIR", "ARCHIFY_BIN", "TEST_CURL_FAILURE",
                    "TEST_DOCTOR_FAILURE", "TEST_NODE_VERSION", "TEST_SUDO_FAILURE"):
            self.env.pop(key, None)
        self.mock("curl", """
args = sys.argv[1:]
assert args[:4] == ['--fail', '--silent', '--show-error', '--location']
assert args[args.index('--proto') + 1] == '=https'
assert args[args.index('--proto-redir') + 1] == '=https'
url = args[-1]
prefix = 'https://raw.githubusercontent.com/tt-a1i/archify/a6bc02e150bc12c9394433d16fb063d03a046769/'
assert url.startswith(prefix)
relative = url.removeprefix(prefix)
source = Path(os.environ['TEST_FIXTURES']) / relative
output = Path(args[args.index('--output') + 1])
output.write_bytes(source.read_bytes())
if os.environ.get('TEST_CURL_FAILURE') == relative:
    output.write_bytes(b'partial content must not be executed')
    sys.exit(22)
""")
        self.mock("node", """
args = sys.argv[1:]
if args == ['--version']:
    print(os.environ.get('TEST_NODE_VERSION', 'v22.1.0'))
else:
    assert len(args) == 2 and args[1] == 'doctor'
    cli = Path(args[0])
    assert cli.is_file()
    root = cli.parents[2]
    assert os.environ['ARCHIFY_BIN'] == str(root / 'archify/bin/archify.mjs')
    if os.environ.get('TEST_DOCTOR_FAILURE') == cli.name:
        sys.exit(41)
""")
        self.mock("sudo", "sys.exit(int(os.environ.get('TEST_SUDO_FAILURE', '99')))\n")
        for agent in ("codex", "claude", "opencode", "pi", "agy"):
            self.mock(agent, "raise AssertionError('Agents must not be launched')\n")

    def mock(self, name, body):
        path = self.bins / name
        path.write_text(
            f"#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\n"
            "with open(os.environ['TEST_LOG'], 'a') as log:\n"
            f"    log.write(json.dumps({{'command': {name!r}, 'args': sys.argv[1:]}}) + '\\n')\n"
            + body
        )
        path.chmod(0o755)
        return path

    def archive(self, name, files, extra=None):
        path = self.fixtures / f"{name}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for filename, content in files.items():
                archive.writestr(f"{name}/{filename}", content)
            if extra:
                archive.writestr(*extra)
        self.refresh_pins()

    def refresh_pins(self):
        self.hashes = {"archify.zip": INSTALLER.CORE_ARCHIVE_SHA256,
                       **{f"archify-pr/{p}": d for p, d in INSTALLER.COMPANION_FILES.items()}}
        helper = (ROOT / "scripts/archify-skills.py").read_text()
        for relative, digest in self.hashes.items():
            path = self.fixtures / relative
            if path.exists():
                helper = helper.replace(digest, hashlib.sha256(path.read_bytes()).hexdigest())
        (self.directory / "archify-skills.py").write_text(helper)

    def run_script(self, *args, script="install-archify.sh", success=True, **overrides):
        self.log.write_text("")
        result = subprocess.run(
            [BASH, str(self.directory / script), *args], env=dict(self.env, **overrides),
            capture_output=True, text=True, input="", timeout=20,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(self.tmp.iterdir()), [], "Temporary downloads leaked")
        self.assertFalse(any(c["command"] in ("codex", "claude", "opencode", "pi", "agy")
                             for c in self.commands()), "A coding agent was launched")
        return result

    def commands(self, command=None):
        commands = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [c for c in commands if command is None or c["command"] == command]

    def roots(self):
        return [self.home / path for path in (
            ".agents/skills", ".claude/skills", ".config/opencode/skills", ".gemini/config/skills",
        )]

    def only_agent(self, selected):
        for agent in ("codex", "claude", "opencode", "pi", "agy"):
            if agent != selected:
                (self.bins / agent).unlink()

    def assert_no_skills(self):
        for root in self.roots():
            self.assertFalse((root / "archify").exists())
            self.assertFalse((root / "archify-pr").exists())

    def test_skip_is_a_noop(self):
        self.run_script(SKIP_ARCHIFY="1")
        self.assertEqual(self.commands(), [])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_no_agents_skips_downloads_and_dependencies(self):
        self.only_agent(None)
        (self.bins / "curl").unlink()
        result = self.run_script()
        self.assertIn("No supported coding agents", result.stdout)
        self.assertEqual(self.commands(), [])

    def test_arguments_rejected_before_commands(self):
        self.run_script("--global", success=False)
        self.assertEqual(self.commands(), [])

    def test_installs_exactly_two_skills_for_all_five_agents(self):
        result = self.run_script(ARCHIFY_BIN="/do/not/run/this.mjs")
        for root in self.roots():
            self.assertEqual({p.name for p in root.iterdir()}, set(INSTALLER.SKILLS))
            for name in INSTALLER.SKILLS:
                self.assertIn(f"name: {name}", (root / name / "SKILL.md").read_text())
                self.assertFalse((root / name).is_symlink())
        for label in ("Codex", "Claude Code", "OpenCode", "Pi", "Antigravity CLI"):
            self.assertIn(f"{label}: ready", result.stdout)
        self.assertEqual(len(self.commands("curl")), 5)
        self.assertEqual(len(self.commands("node")), 9)  # version + two doctors per unique root
        self.assertEqual(self.commands("sudo"), [])
        self.assertEqual({c["args"][-1] for c in self.commands("curl")},
                         {f"{INSTALLER.SOURCE}/{relative}" for relative in self.hashes})
        for root in self.roots():
            companion = root / "archify-pr"
            self.assertEqual({p.relative_to(companion).as_posix() for p in companion.rglob("*")
                              if p.is_file()}, set(INSTALLER.COMPANION_FILES))
            self.assertEqual((companion / "bin/archify-pr.mjs").stat().st_mode & 0o777, 0o755)

    def test_only_installed_agents_are_selected(self):
        self.only_agent("claude")
        result = self.run_script()
        self.assertIn("Claude Code: ready", result.stdout)
        self.assertNotIn("Codex: ready", result.stdout)
        self.assertTrue((self.roots()[1] / "archify/SKILL.md").exists())
        for root in (self.roots()[0], *self.roots()[2:]):
            self.assertFalse(root.exists())

    def test_detects_user_local_agents_without_launching_them(self):
        self.only_agent("agy")
        local = self.home / ".local/bin"
        local.mkdir(parents=True)
        (self.bins / "agy").rename(local / "agy")
        result = self.run_script()
        self.assertIn("Antigravity CLI: ready", result.stdout)

    def test_custom_config_roots(self):
        claude = self.directory / "custom claude"
        config = self.directory / "custom config"
        self.run_script(CLAUDE_CONFIG_DIR=str(claude), XDG_CONFIG_HOME=str(config))
        self.assertTrue((claude / "skills/archify/SKILL.md").exists())
        self.assertTrue((config / "opencode/skills/archify-pr/SKILL.md").exists())
        self.assertFalse(self.roots()[1].exists())
        self.assertFalse(self.roots()[2].exists())

    def test_relative_config_roots_are_refused(self):
        self.run_script(CLAUDE_CONFIG_DIR="relative/path", success=False)
        self.assertEqual(self.commands(), [])
        self.assert_no_skills()

    def test_rerun_preserves_file_contents_and_timestamps(self):
        self.run_script()
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.home.rglob("*") if p.is_file()}
        result = self.run_script()
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                 for p in self.home.rglob("*") if p.is_file()})
        self.assertEqual(result.stdout.count("  Preserved:"), 8)
        self.assertEqual(result.stdout.count("not verified"), 5)
        self.assertEqual(self.commands(), [], "Existing copies need no downloads or doctor execution")
        self.assertEqual(list(self.home.rglob(".archify-install-*")), [])

    def test_downloads_do_not_depend_on_rotating_discovery_site(self):
        self.run_script()
        urls = [c["args"][-1] for c in self.commands("curl")]
        self.assertTrue(all(url.startswith(INSTALLER.SOURCE + "/") for url in urls))
        self.assertFalse(any("index.json" in url or "archify.si" in url for url in urls))

    def test_unexpected_core_archive_root_is_refused(self):
        self.archive("archify", {}, extra=("other/SKILL.md", b"name: archify\n"))
        result = self.run_script(success=False)
        self.assertIn("Unexpected archive root", result.stderr)
        self.assert_no_skills()

    def test_invalid_core_archive_is_an_error_even_with_matching_hash(self):
        (self.fixtures / "archify.zip").write_bytes(b"not a zip")
        self.refresh_pins()
        result = self.run_script(success=False)
        self.assertIn("Archify installation failed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assert_no_skills()

    def test_failed_downloads_never_install_partial_content(self):
        for relative in self.hashes:
            with self.subTest(relative=relative):
                self.run_script(TEST_CURL_FAILURE=relative, success=False)
                self.assert_no_skills()
                self.assertEqual(len(self.commands("node")), 1)

    def test_checksum_mismatch_stops_before_any_installation(self):
        for relative in self.hashes:
            with self.subTest(relative=relative):
                path = self.fixtures / relative
                original = path.read_bytes()
                path.write_bytes(original + b"tampering")
                result = self.run_script(success=False)
                self.assertIn("SHA-256 mismatch", result.stderr)
                self.assert_no_skills()
                path.write_bytes(original)

    def test_archive_path_traversal_is_refused_even_with_matching_hash(self):
        self.archive("archify", {"../outside": b"bad"})
        result = self.run_script(success=False)
        self.assertIn("Unsafe archive member", result.stderr)
        self.assertFalse((self.directory / "outside").exists())
        self.assert_no_skills()

    def test_archive_symlinks_are_refused(self):
        link = zipfile.ZipInfo("symlink")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.archive("archify", {}, extra=(link, "../../outside"))
        result = self.run_script(success=False)
        self.assertIn("Unsafe archive member", result.stderr)
        self.assert_no_skills()

    def test_missing_skill_frontmatter_is_refused(self):
        self.archive("archify", {"SKILL.md": b"name: wrong\n"})
        result = self.run_script(success=False)
        self.assertIn("incorrect SKILL.md", result.stderr)
        self.assert_no_skills()

    def test_companion_frontmatter_is_checked_even_with_matching_hash(self):
        (self.fixtures / "archify-pr/SKILL.md").write_bytes(b"name: wrong\n")
        self.refresh_pins()
        result = self.run_script(success=False)
        self.assertIn("incorrect SKILL.md", result.stderr)
        self.assert_no_skills()

    def test_custom_last_target_is_preserved_while_missing_agents_are_installed(self):
        conflict = self.roots()[-1] / "archify-pr/personal.txt"
        conflict.parent.mkdir(parents=True)
        conflict.write_text("keep this user file\n")
        before = conflict.stat().st_mtime_ns
        result = self.run_script()
        self.assertIn("Keeping existing Archify setup", result.stdout)
        self.assertIn("Antigravity CLI: existing/custom setup preserved; pinned install skipped, not verified", result.stdout)
        self.assertEqual(conflict.read_text(), "keep this user file\n")
        self.assertEqual(conflict.stat().st_mtime_ns, before)
        self.assertFalse((self.roots()[-1] / "archify").exists(), "Never mix in a stock companion")
        for root in self.roots()[:-1]:
            self.assertTrue((root / "archify/SKILL.md").is_file())
            self.assertTrue((root / "archify-pr/SKILL.md").is_file())
        self.assertEqual(len(self.commands("node")), 7)  # version + doctors for three fresh roots

    def test_modified_incomplete_extra_and_linked_custom_contents_are_preserved(self):
        self.run_script()
        root = self.roots()[0] / "archify"
        original = (root / "SKILL.md").read_bytes()
        for variant in ("edited", "extra", "missing", "empty-directory", "symlink"):
            with self.subTest(variant=variant):
                affected = root / "SKILL.md"
                if variant == "edited":
                    affected.write_bytes(original + b"user edit\n")
                elif variant == "extra":
                    affected = root / "personal.txt"
                    affected.write_text("user data")
                elif variant == "missing":
                    affected.unlink()
                elif variant == "empty-directory":
                    affected = root / "personal-directory"
                    affected.mkdir()
                else:
                    affected = root / "link"
                    affected.symlink_to(self.fixtures)
                self.run_script()
                self.assertEqual(self.commands(), [], "Never validate or execute existing skills")
                if variant == "edited":
                    self.assertTrue(affected.read_bytes().endswith(b"user edit\n"))
                elif variant == "extra":
                    self.assertEqual(affected.read_text(), "user data")
                elif variant == "missing":
                    self.assertFalse(affected.exists())
                elif variant == "symlink":
                    self.assertTrue(affected.is_symlink())
                if variant == "empty-directory":
                    affected.rmdir()
                elif variant in ("extra", "symlink"):
                    affected.unlink()
                (root / "SKILL.md").write_bytes(original)

    def test_symlinked_destination_and_ancestor_are_preserved_without_traversal(self):
        self.only_agent("pi")
        outside = self.directory / "outside"
        outside.mkdir()
        for path in (self.home / ".agents", self.roots()[0] / "archify"):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(outside, target_is_directory=True)
                result = self.run_script()
                self.assertIn("existing/custom setup preserved; pinned install skipped, not verified", result.stdout)
                self.assertEqual(self.commands(), [])
                self.assertTrue(path.is_symlink())
                self.assertEqual(list(outside.iterdir()), [])
                self.assertFalse((self.roots()[0] / "archify-pr").exists())
                path.unlink()

    def test_native_codex_and_pi_copies_preserve_the_whole_shared_pair(self):
        for variable in ("CODEX_HOME", "PI_CODING_AGENT_DIR"):
            with self.subTest(variable=variable):
                config = self.directory / variable
                skill = config / "skills/archify"
                skill.mkdir(parents=True)
                personal = skill / "SKILL.md"
                personal.write_text("unmanaged native skill")
                result = self.run_script(**{variable: str(config)})
                self.assertIn(str(skill), result.stdout)
                self.assertEqual(personal.read_text(), "unmanaged native skill")
                self.assertFalse((config / "skills/archify-pr").exists())
                self.assertFalse((self.roots()[0] / "archify").exists())
                self.assertFalse((self.roots()[0] / "archify-pr").exists())
                for root in self.roots()[1:]:
                    self.assertTrue((root / "archify/SKILL.md").is_file())

    def test_all_custom_setups_need_no_curl_node_or_download_verification(self):
        files = []
        for root in self.roots():
            path = root / "archify/SKILL.md"
            path.parent.mkdir(parents=True)
            path.write_text("my custom Archify instructions\n")
            files.append(path)
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}
        (self.bins / "curl").unlink()
        (self.bins / "node").unlink()
        (self.fixtures / "archify.zip").write_bytes(b"not needed when preserving existing skills")
        result = self.run_script()
        self.assertEqual(result.stdout.count("not verified"), 5)
        self.assertEqual(self.commands(), [])
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files})
        for root in self.roots():
            self.assertFalse((root / "archify-pr").exists(), "Never fill in half of a custom pair")

    def test_either_existing_skill_preserves_the_pair_without_creating_its_companion(self):
        self.only_agent("claude")
        root = self.roots()[1]
        for name in INSTALLER.SKILLS:
            with self.subTest(name=name):
                shutil.rmtree(root, ignore_errors=True)
                path = root / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text("custom skill\n")
                self.run_script()
                self.assertEqual(path.read_text(), "custom skill\n")
                self.assertEqual({path.name for path in root.iterdir()}, {name})
                self.assertEqual(self.commands(), [])

    def test_broken_skill_symlink_is_preserved_and_never_followed(self):
        self.only_agent("claude")
        root = self.roots()[1]
        root.mkdir(parents=True)
        outside = self.directory / "absent custom skill"
        path = root / "archify"
        path.symlink_to(outside, target_is_directory=True)
        self.run_script()
        self.assertTrue(path.is_symlink())
        self.assertEqual(path.readlink(), outside)
        self.assertFalse(outside.exists())
        self.assertFalse((root / "archify-pr").exists())
        self.assertEqual(self.commands(), [])

    def test_native_custom_companion_alone_also_blocks_shared_pair_installation(self):
        self.only_agent("pi")
        config = self.directory / "native pi"
        path = config / "skills/archify-pr/SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("custom native companion\n")
        self.run_script(PI_CODING_AGENT_DIR=str(config))
        self.assertEqual(path.read_text(), "custom native companion\n")
        self.assertFalse((config / "skills/archify").exists())
        self.assertFalse(self.roots()[0].exists())
        self.assertEqual(self.commands(), [])

    def test_custom_path_appearing_during_downloads_is_not_adopted_or_overwritten(self):
        custom = self.roots()[0] / "archify/SKILL.md"
        with (self.bins / "curl").open("a") as script:
            script.write(
                '\nif relative == "archify.zip":\n'
                f'    custom = Path({str(custom)!r})\n'
                '    custom.parent.mkdir(parents=True)\n'
                '    custom.write_text("new custom setup\\n")\n'
            )
        result = self.run_script(success=False)
        self.assertIn("appeared during installation", result.stderr)
        self.assertEqual(custom.read_text(), "new custom setup\n")
        self.assertFalse((self.roots()[0] / "archify-pr").exists())
        for root in self.roots()[1:]:
            self.assertFalse(root.exists())
        self.assertEqual(len(self.commands("node")), 1, "Never run a doctor from the new custom path")

    def test_non_directory_ancestor_still_fails_before_downloads(self):
        path = self.directory / "not a config directory"
        path.write_text("keep this file\n")
        result = self.run_script(CLAUDE_CONFIG_DIR=str(path), success=False)
        self.assertIn("Non-directory skill path", result.stderr)
        self.assertEqual(path.read_text(), "keep this file\n")
        self.assertEqual(self.commands(), [])
        self.assert_no_skills()

    def test_old_node_stops_before_downloads(self):
        result = self.run_script(TEST_NODE_VERSION="v16.20.2", success=False)
        self.assertIn("Node.js >=18", result.stderr)
        self.assertEqual(self.commands("curl"), [])
        self.assert_no_skills()

    def test_missing_dependencies_are_requested_noninteractively(self):
        (self.bins / "curl").unlink()
        (self.bins / "node").unlink()
        result = self.run_script(success=False, TEST_SUDO_FAILURE="43")
        self.assertEqual(result.returncode, 43)
        self.assertEqual(self.commands("sudo")[0]["args"], [
            "pacman", "-S", "--noconfirm", "--needed", "curl", "nodejs",
        ])
        self.assert_no_skills()

    def test_new_install_doctor_failure_is_reported_but_existing_setups_are_not_executed(self):
        for cli in ("archify.mjs", "archify-pr.mjs"):
            with self.subTest(cli=cli):
                for root in self.roots():
                    shutil.rmtree(root, ignore_errors=True)
                result = self.run_script(TEST_DOCTOR_FAILURE=cli, success=False)
                self.assertNotIn(": ready", result.stdout)
                self.assertEqual(result.stdout.count("verification FAILED"), 5)
                self.assertEqual(len(self.commands("node")), 9)
                rerun = self.run_script(TEST_DOCTOR_FAILURE=cli)
                self.assertEqual(rerun.stdout.count("not verified"), 5)
                self.assertNotIn(": ready", rerun.stdout)
                self.assertEqual(self.commands(), [])

    def test_unrelated_skills_and_agent_settings_are_preserved(self):
        files = [self.roots()[0] / "personal/SKILL.md", self.home / ".claude/settings.json"]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("unrelated user configuration")
        self.run_script()
        for path in files:
            self.assertEqual(path.read_text(), "unrelated user configuration")

    def test_pipeline_runs_after_agents_and_honors_skip(self):
        for name in (
            "install-devbox", "install-uv", "install-antigravity", "install-claude-code",
            "install-herdr", "install-blip-ai", "install-tailscale", "install-pi-dev",
            "install-pi-agent-stuff", "install-herdr-agent-resume", "install-herdr-worktrees",
            "install-playwright",
        ):
            child = self.directory / f"{name}.sh"
            child.write_text(f'#!{BASH}\nprintf \'{{"command":"{name}","args":[]}}\\n\' >> "$TEST_LOG"\n')
            child.chmod(0o755)
        self.run_script(script="install-upstream-tools.sh", SKIP_ARCHIFY="1")
        self.assertEqual(self.commands("curl"), [])
        self.assert_no_skills()
        self.run_script(script="install-upstream-tools.sh")
        commands = [c["command"] for c in self.commands()]
        self.assertLess(commands.index("install-pi-dev"), commands.index("curl"))
        self.assertLess(commands.index("install-antigravity"), commands.index("curl"))
        self.assertLess(commands.index("install-claude-code"), commands.index("curl"))
        self.assertIn("install-playwright", commands)


if __name__ == "__main__":
    unittest.main()
