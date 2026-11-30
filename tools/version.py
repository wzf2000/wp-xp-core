"""Prepare current version identities; leave release notes and historical prose to humans."""

import argparse
import json
from pathlib import Path
import re
import shutil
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


def prepare(version, root=ROOT):
    if not re.fullmatch(VERSION_RE, version):
        raise ValueError("Invalid version: " + version)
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
        for path in (staging / "languages").iterdir():
            if path.suffix in {".mo", ".json"}:
                changes[path.relative_to(staging)] = path.read_bytes()
    for name, content in changes.items():
        target = root / name
        if not target.exists() or target.read_bytes() != content:
            target.write_bytes(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "version", help="Exact version without v; changelog remains manually edited"
    )
    args = parser.parse_args()
    prepare(args.version)
