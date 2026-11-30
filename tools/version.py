"""Prepare current version identities; leave release notes and historical prose to humans."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

from release import VERSION_RE

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = [
    "README.md",
    "README.en.md",
    "docs/GUIDE.md",
    "docs/GUIDE.en.md",
    "docs/CONFIGURATION.md",
    "docs/CONFIGURATION.en.md",
]


def replace(text, pattern, value, count=1):
    result, matches = re.subn(pattern, lambda match: value(match), text, flags=re.M)
    if matches != count:
        raise ValueError("Expected current-version field: " + pattern)
    return result


def file_state(path):
    if path.is_symlink():
        raise ValueError("Version input or target is a symlink: " + str(path))
    if not path.exists():
        return None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Version input or target is not a regular file: " + str(path))
    return (path.read_bytes(), info.st_mode, info.st_mtime_ns, info.st_ino)


def input_snapshot(root, ignored=()):
    names = {
        Path(name)
        for name in [
            "package.json",
            "package-lock.json",
            "wp-xp-core.php",
            "tools/languages.py",
            *DOCUMENTS,
        ]
    }
    names.update(path.relative_to(root) for path in (root / "languages").iterdir())
    for path in (root / "languages").glob("*.po"):
        names.update(path.with_suffix(suffix).relative_to(root) for suffix in [".mo", ".json"])
    names.difference_update(path.relative_to(root) for path in ignored)
    return {name: file_state(root / name) for name in names}


def commit_changes(root, changes, snapshot):
    if input_snapshot(root) != snapshot:
        raise ValueError("Version inputs changed during preparation; retry with the current source")
    pending = {
        name: content
        for name, content in changes.items()
        if snapshot[name] is None or snapshot[name][0] != content
    }
    for name in pending:
        target = root / name
        previous = snapshot[name]
        if previous is not None and (not previous[1] & 0o222 or not os.access(target, os.W_OK)):
            raise PermissionError("Version target is read-only: " + str(target))
        if not os.access(target.parent, os.W_OK):
            raise PermissionError("Version target directory is read-only: " + str(target.parent))
    staged, backups, written = {}, {}, {}

    def stage(name, content, mode, mtime=None):
        with tempfile.NamedTemporaryFile(
            prefix=".version-", dir=(root / name).parent, delete=False
        ) as output:
            path = Path(output.name)
            # Register immediately so failures during write/chmod are cleaned up too.
            temporary.append(path)
            output.write(content)
        path.chmod(stat.S_IMODE(mode))
        if mtime is not None:
            os.utime(path, ns=(mtime, mtime))
        return path

    temporary, retained = [], set()
    try:
        for name, content in pending.items():
            previous = snapshot[name]
            staged[name] = stage(name, content, previous[1] if previous else 0o100644)
            if previous is not None:
                backups[name] = stage(name, previous[0], previous[1], previous[2])
        expected = dict(snapshot)
        for name, path in staged.items():
            if input_snapshot(root, temporary) != expected:
                raise ValueError(
                    "Version inputs changed before replacement; retry with current source"
                )
            state = file_state(path)
            os.replace(path, root / name)
            written[name] = expected[name] = state
        if input_snapshot(root, temporary) != expected:
            raise ValueError("Version inputs changed during commit; retry with current source")
    except BaseException:
        # Restore only our own writes. A concurrent editor's replacement is never
        # overwritten by recovery; remaining conflicts must be reconciled by hand.
        conflicts = []
        for name, state in reversed(list(written.items())):
            try:
                if file_state(root / name) != state:
                    if name in backups:
                        retained.add(backups[name])
                    conflicts.append(str(name))
                    continue
                if name in backups:
                    os.replace(backups[name], root / name)
                else:
                    (root / name).unlink()
            except (OSError, ValueError):
                if name in backups:
                    retained.add(backups[name])
                conflicts.append(str(name))
        if conflicts:
            recovery = ", ".join(str(path) for path in retained)
            raise RuntimeError(
                "Version recovery needs reconciliation; edits preserved: "
                + ", ".join(conflicts)
                + ("; original backups: " + recovery if recovery else "")
            )
        raise
    finally:
        for path in temporary:
            if path not in retained:
                path.unlink(missing_ok=True)


def prepare(version, root=ROOT):
    if not re.fullmatch(VERSION_RE, version):
        raise ValueError("Invalid version: " + version)
    snapshot = input_snapshot(root)
    changes = {}
    for name in ["package.json", "package-lock.json"]:
        package = json.loads((root / name).read_text())
        if package["name"] != "wp-xp-core":
            raise ValueError("Package name mismatch")
        package["version"] = version
        if name == "package-lock.json":
            if package["packages"][""]["name"] != "wp-xp-core":
                raise ValueError("Lock package name mismatch")
            package["packages"][""]["version"] = version
        changes[name] = json.dumps(package, ensure_ascii=False, indent=2) + "\n"
    header = (root / "wp-xp-core.php").read_text()
    header = replace(header, r"^( \* Version: )\S+$", lambda m: m[1] + version)
    changes["wp-xp-core.php"] = replace(
        header, r"^(    const VERSION = ')[^']+(';)$", lambda m: m[1] + version + m[2]
    )
    prerelease = "-" in version
    for name in DOCUMENTS:
        text = (root / name).read_text()
        text = replace(
            text,
            r"^<!-- wp-xp-core-version: \S+ -->$",
            lambda m: f"<!-- wp-xp-core-version: {version} -->",
        )
        if name == "README.md":
            status = "预发行版" if prerelease else "正式版"
            text = replace(
                text,
                r"^本文档对应 \*\*[^*]+\*\*[^。]+。",
                lambda m: f"本文档对应 **{version}** {status}。",
            )
            text = replace(text, r"^(本文档适用于 )\S+(。)", lambda m: m[1] + version + m[2])
        elif name == "README.en.md":
            status = "prerelease" if prerelease else "stable"
            text = replace(
                text,
                r"^This documentation covers [^\n*]+\*\*[^*]+\*\*\.",
                lambda m: f"This documentation covers {status} **{version}**.",
            )
            text = replace(
                text,
                r"^(This documentation covers )\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?(\.)",
                lambda m: m[1] + version + m[2],
            )
        else:
            # Only the introductory current-version line, never examples or history.
            text = replace(
                text,
                r"^((?:本指南面向站点管理员，描述 |本页面向集成开发者，描述 |This administrator guide describes |This document describes )\*\*)[^*]+(\*\*)",
                lambda m: m[1] + version + m[2],
            )
        changes[name] = text
    for path in sorted((root / "languages").glob("*.po")) + sorted(
        (root / "languages").glob("*.pot")
    ):
        changes[path.relative_to(root)] = replace(
            path.read_text(),
            r"(Project-Id-Version: WP XP Core )[^\\]+(\\n)",
            lambda m: m[1] + version + m[2],
        )
    # The native compiler can reject missing translations after producing files.
    # Keep all its outputs disposable until compilation and validation both pass.
    changes = {Path(name): text.encode() for name, text in changes.items()}
    with tempfile.TemporaryDirectory(prefix="wp-xp-core-version-") as temporary:
        staging = Path(temporary)
        shutil.copytree(root / "languages", staging / "languages")
        (staging / "tools").mkdir()
        shutil.copyfile(root / "tools/languages.py", staging / "tools/languages.py")
        for name, content in changes.items():
            if name.parts[0] == "languages":
                (staging / name).write_bytes(content)
        subprocess.run([sys.executable, "tools/languages.py"], cwd=staging, check=True)
        subprocess.run([sys.executable, "tools/languages.py", "--check"], cwd=staging, check=True)
        for catalog in (staging / "languages").glob("*.po"):
            for suffix in [".mo", ".json"]:
                path = catalog.with_suffix(suffix)
                changes[path.relative_to(staging)] = path.read_bytes()
    commit_changes(root, changes, snapshot)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "version", help="Exact version without v; changelog remains manually edited"
    )
    args = parser.parse_args()
    prepare(args.version)
