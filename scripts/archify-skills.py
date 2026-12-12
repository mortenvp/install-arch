#!/usr/bin/env python3
"""Install pinned Archify skills only where no existing/custom pair is present."""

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


def existing_sources(root):
    """Find preservation markers without reading skills or traversing symlinks."""
    for component in reversed((root, *root.parents)):
        if component.is_symlink():
            return [component]
        if component.exists() and not component.is_dir():
            raise ValueError(f"Non-directory skill path: {component}")
    return [root / name for name in SKILLS if os.path.lexists(root / name)]


def install_skill(destination, files):
    # A path appearing after planning must not be adopted or overwritten.
    check_directory(destination.parent)
    if os.path.lexists(destination):
        raise ValueError(f"Skill destination appeared during installation: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".archify-install-", dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        staged.mkdir()
        for relative, (content, mode) in files.items():
            path = staged / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(mode)
        check_directory(destination.parent)
        if os.path.lexists(destination):
            raise ValueError(f"Skill destination appeared during installation: {destination}")
        staged.rename(destination)
    print(f"Installed: {destination}", flush=True)


def installation_plan(commands):
    paths = agent_paths()
    if not commands or any(command not in paths for command in commands):
        raise ValueError("Expected installed agent commands: codex, claude, opencode, pi, agy")
    selected = [paths[command] for command in dict.fromkeys(commands)]
    roots = list(dict.fromkeys(root for _, root in selected))
    sources = {root: [root] for root in roots}
    # A native custom core could otherwise pick up a pinned shared companion.
    # Codex/Pi share a destination, so preserve that whole shared pair too.
    home = Path.home()
    for command, variable, default in (
        ("codex", "CODEX_HOME", home / ".codex"),
        ("pi", "PI_CODING_AGENT_DIR", home / ".pi/agent"),
    ):
        if command in commands:
            sources[paths[command][1]].append(Path(os.environ.get(variable) or default) / "skills")
    preserved = {}
    for root, candidates in sources.items():
        found = []
        for candidate in candidates:
            if not candidate.is_absolute():
                raise ValueError(f"Skill configuration directory must be absolute: {candidate}")
            found.extend(existing_sources(candidate))
        if found:
            preserved[root] = list(dict.fromkeys(found))
    return selected, roots, preserved


def main(commands, needs_install=False):
    if os.geteuid() == 0:
        raise ValueError("Run Archify installation as your regular user, not root")
    selected, roots, preserved = installation_plan(commands)
    pending = [root for root in roots if root not in preserved]
    if needs_install:
        print(int(bool(pending)))
        return 0
    for root, existing in preserved.items():
        print(f"Keeping existing Archify setup; skipping pair at {root}", flush=True)
        for path in existing:
            print(f"  Preserved: {path}", flush=True)
    if not pending:
        for label, root in selected:
            print(f"{label}: existing/custom setup preserved; pinned install skipped, not verified ({root})", flush=True)
        return 0
    version = subprocess.check_output(["node", "--version"], text=True).strip()
    match = re.fullmatch(r"v(\d+)\.\d+\.\d+", version)
    if not match or int(match[1]) < 18:
        raise ValueError(f"Archify requires Node.js >=18; found {version}")

    with tempfile.TemporaryDirectory(prefix="archify-download-") as temporary:
        archives = download_skills(Path(temporary))

        # Recheck all fresh targets before writing; never fill a newly custom pair.
        _, _, current_preserved = installation_plan(commands)
        for root in pending:
            if root in current_preserved:
                raise ValueError(f"Existing skills appeared during installation; left untouched: {root}")
        for root in pending:
            for name, files in archives.items():
                install_skill(root / name, files)

    results = {}
    for root in pending:
        results[root] = True
        for name in SKILLS:
            cli = root / name / "bin" / ("archify.mjs" if name == "archify" else "archify-pr.mjs")
            # Pin the companion wrapper to this core, not a caller's ARCHIFY_BIN.
            env = dict(os.environ, ARCHIFY_BIN=str(root / "archify/bin/archify.mjs"))
            result = subprocess.run(["node", str(cli), "doctor"], env=env)
            results[root] = results[root] and result.returncode == 0
    for label, root in selected:
        if root in preserved:
            status = "existing/custom setup preserved; pinned install skipped, not verified"
        else:
            status = "ready" if results[root] else "verification FAILED"
        print(f"{label}: {status} ({root})", flush=True)
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        planning = args[:1] == ["--needs-install"]
        sys.exit(main(args[1:] if planning else args, needs_install=planning))
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        print(f"Archify installation failed: {error}", file=sys.stderr)
        sys.exit(1)
