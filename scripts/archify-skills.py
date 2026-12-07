#!/usr/bin/env python3
"""Install checksum-pinned Archify skills without executing an npm installer."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import zipfile

# Archify 3.3.4, reviewed against tt-a1i/archify commit
# a6bc02e150bc12c9394433d16fb063d03a046769. Review before changing these pins.
SOURCE = "https://raw.githubusercontent.com/tt-a1i/archify/a6bc02e150bc12c9394433d16fb063d03a046769"
SKILLS = ("archify", "archify-pr")
CORE_ARCHIVE_SHA256 = "751075e8d1dcfcda74bb291916296ef3872428047774fa8ee80370abf194233c"
# The discovery site's content-addressed archives are not retained indefinitely.
# Fetch the companion's complete four-file tree from the same reviewed commit.
COMPANION_FILES = {
    "LICENSE": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "SKILL.md": "0b5dd9b781a27d8d2d342c6b4239104d75bfeb4f27fc8c3b677a264b0198ee97",
    "bin/archify-pr.mjs": "19f1a75cad4122b0c3d30d464006e13a00142de932b2fff8790c59bbd4230788",
    "references/pr-workflow.md": "dc671e0210f8bee9409c6453ab2b06ad80612753d1e4e4a0efe83fc85abcff5f",
}


def agent_paths():
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    shared = home / ".agents/skills"
    return {
        "codex": ("Codex", shared),
        "claude": ("Claude Code", Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "skills"),
        "opencode": ("OpenCode", config / "opencode/skills"),
        "pi": ("Pi", shared),
        "agy": ("Antigravity CLI", home / ".gemini/config/skills"),
    }


def check_directory(path):
    """Never traverse a symlink or replace a file where a directory belongs."""
    for component in reversed((path, *path.parents)):
        if component.is_symlink() or (component.exists() and not component.is_dir()):
            raise ValueError(f"Refusing symlink or non-directory skill path: {component}")


def download(url, output):
    subprocess.run([
        "curl", "--fail", "--silent", "--show-error", "--location",
        "--proto", "=https", "--proto-redir", "=https",
        "--connect-timeout", "15", "--max-time", "120",
        "--max-filesize", "33554432", "--output", str(output), url,
    ], check=True)


def verified_bytes(path, name, digest):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError(f"SHA-256 mismatch for {name}; refusing to install")
    return content


def validate_skill(files, name):
    skill = files.get(PurePosixPath("SKILL.md"), (b"", 0))[0].decode("utf-8")
    if not re.search(rf"^name: {re.escape(name)}$", skill, re.MULTILINE):
        raise ValueError(f"Missing or incorrect SKILL.md in {name}")
    return files


def read_archive(path, name, digest):
    verified_bytes(path, name, digest)
    files = {}
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > 2000 or sum(m.file_size for m in members) > 64 * 1024 * 1024:
            raise ValueError(f"Oversized skill archive: {name}")
        seen = set()
        for member in members:
            relative = PurePosixPath(member.filename)
            mode = member.external_attr >> 16
            if (not relative.parts or relative.is_absolute() or ".." in relative.parts
                    or "\\" in member.filename or relative.as_posix() != member.filename.rstrip("/")
                    or relative in seen or stat.S_ISLNK(mode)
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise ValueError(f"Unsafe archive member: {member.filename}")
            seen.add(relative)
            if relative.parts[0] != name or (len(relative.parts) == 1 and not member.is_dir()):
                raise ValueError(f"Unexpected archive root: {member.filename}")
            relative = relative.relative_to(name)
            if not member.is_dir():
                files[relative] = (archive.read(member), 0o755 if mode & 0o111 else 0o644)
    return validate_skill(files, name)


def download_skills(temporary):
    core_path = temporary / "archify.zip"
    download(f"{SOURCE}/archify.zip", core_path)
    skills = {"archify": read_archive(core_path, "archify", CORE_ARCHIVE_SHA256)}
    companion = {}
    for relative, digest in COMPANION_FILES.items():
        path = temporary / "archify-pr" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        download(f"{SOURCE}/archify-pr/{relative}", path)
        companion[PurePosixPath(relative)] = (
            verified_bytes(path, f"archify-pr/{relative}", digest),
            0o755 if relative == "bin/archify-pr.mjs" else 0o644,
        )
    skills["archify-pr"] = validate_skill(companion, "archify-pr")
    return skills


def inspect_destination(destination, files):
    """Only reuse byte-identical installs; never adopt or overwrite other files."""
    check_directory(destination)
    if not destination.exists():
        return
    expected_directories = {parent for relative in files for parent in relative.parents if parent.parts}
    actual_files = set()
    actual_directories = set()
    for path in destination.rglob("*"):
        relative = PurePosixPath(path.relative_to(destination).as_posix())
        if path.is_symlink():
            raise ValueError(f"Refusing symlink in existing skill: {path}")
        if path.is_dir():
            actual_directories.add(relative)
        elif path.is_file() and relative in files and path.read_bytes() == files[relative][0]:
            actual_files.add(relative)
        else:
            raise ValueError(f"Conflicting/unmanaged skill file; left untouched: {path}")
    if actual_files != set(files) or actual_directories != expected_directories:
        raise ValueError(f"Conflicting/incomplete skill; left untouched: {destination}")


def install_skill(destination, files):
    # Recheck after downloads and before each write, including later targets.
    inspect_destination(destination, files)
    if destination.exists():
        print(f"Unchanged: {destination}", flush=True)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".archify-install-", dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        staged.mkdir()
        for relative, (content, mode) in files.items():
            path = staged / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(mode)
        if os.path.lexists(destination):
            raise ValueError(f"Skill destination appeared during installation: {destination}")
        staged.rename(destination)
    print(f"Installed: {destination}", flush=True)


def main(commands):
    if os.geteuid() == 0:
        raise ValueError("Run Archify installation as your regular user, not root")
    paths = agent_paths()
    if not commands or any(command not in paths for command in commands):
        raise ValueError("Expected installed agent commands: codex, claude, opencode, pi, agy")
    selected = [paths[command] for command in dict.fromkeys(commands)]
    roots = list(dict.fromkeys(root for _, root in selected))
    # Native Codex/Pi copies can shadow the shared Agent Skills directory.
    home = Path.home()
    alternate_roots = []
    for command, variable, default in (
        ("codex", "CODEX_HOME", home / ".codex"),
        ("pi", "PI_CODING_AGENT_DIR", home / ".pi/agent"),
    ):
        if command in commands:
            alternate_roots.append(Path(os.environ.get(variable) or default) / "skills")
    for root in [*roots, *alternate_roots]:
        if not root.is_absolute():
            raise ValueError(f"Skill configuration directory must be absolute: {root}")
        for name in SKILLS:
            check_directory(root / name)
    version = subprocess.check_output(["node", "--version"], text=True).strip()
    match = re.fullmatch(r"v(\d+)\.\d+\.\d+", version)
    if not match or int(match[1]) < 18:
        raise ValueError(f"Archify requires Node.js >=18; found {version}")

    with tempfile.TemporaryDirectory(prefix="archify-download-") as temporary:
        archives = download_skills(Path(temporary))

        # All selected destinations and possible shadowing copies must pass before
        # creating any skill directories. Existing identical copies are not changed.
        for root in [*roots, *alternate_roots]:
            for name, files in archives.items():
                inspect_destination(root / name, files)
        for root in roots:
            for name, files in archives.items():
                install_skill(root / name, files)

    results = {}
    for root in roots:
        results[root] = True
        for name in SKILLS:
            cli = root / name / "bin" / ("archify.mjs" if name == "archify" else "archify-pr.mjs")
            # Pin the companion wrapper to this core, not a caller's ARCHIFY_BIN.
            env = dict(os.environ, ARCHIFY_BIN=str(root / "archify/bin/archify.mjs"))
            result = subprocess.run(["node", str(cli), "doctor"], env=env)
            results[root] = results[root] and result.returncode == 0
    for label, root in selected:
        print(f"{label}: {'ready' if results[root] else 'verification FAILED'} ({root})", flush=True)
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        print(f"Archify installation failed: {error}", file=sys.stderr)
        sys.exit(1)
