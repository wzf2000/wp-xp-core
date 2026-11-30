"""Version preparation changes only current identities, and uses native catalogs."""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
SPEC = importlib.util.spec_from_file_location("prepare_version", ROOT / "tools/version.py")
VERSION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERSION)


class VersionPreparation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in [
            "package.json",
            "package-lock.json",
            "wp-xp-core.php",
            "CHANGELOG.md",
            *VERSION.DOCUMENTS,
            "tools/languages.py",
        ]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copytree(ROOT / "languages", self.root / "languages")

    def snapshot(self):
        return {
            p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()
        }

    def test_repeatable_candidate_and_stable_with_history_preserved(self):
        history = "\nHistorical example: 2.2.0 and 1.4.0.\n"
        for name in VERSION.DOCUMENTS:
            with (self.root / name).open("a") as output:
                output.write(history)
        changelog = (self.root / "CHANGELOG.md").read_bytes()
        for version in ["2.2.1-rc.2", "2.2.1", "2.3.0-beta.1"]:
            VERSION.prepare(version, self.root)
            snapshot = self.snapshot()
            mtimes = self.mtimes()
            VERSION.prepare(version, self.root)
            self.assertEqual(snapshot, self.snapshot())
            self.assertEqual(mtimes, self.mtimes())
            self.assertEqual(changelog, (self.root / "CHANGELOG.md").read_bytes())
            for name in VERSION.DOCUMENTS:
                text = (self.root / name).read_text()
                self.assertTrue(text.startswith(f"<!-- wp-xp-core-version: {version} -->"))
                self.assertTrue(text.endswith(history))
            package = json.loads((self.root / "package-lock.json").read_text())
            self.assertEqual(package["version"], version)
            self.assertEqual(package["packages"][""]["version"], version)
            for suffix in ["po", "pot"]:
                for path in (self.root / "languages").glob("*." + suffix):
                    self.assertIn("WP XP Core " + version + r"\n", path.read_text())
            self.assertIn(
                "prerelease" if "-" in version else "stable",
                (self.root / "README.en.md").read_text(),
            )

    def test_invalid_versions_and_missing_fields_leave_source_untouched(self):
        for value in ["v2.2.1", "02.2.1", "2.2", "2.2.1-rc.0", "2.2.1;evil"]:
            before = self.snapshot()
            with self.assertRaises(ValueError):
                VERSION.prepare(value, self.root)
            self.assertEqual(before, self.snapshot())
        (self.root / "docs/GUIDE.md").write_text("Missing version marker\n")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            VERSION.prepare("2.2.1", self.root)
        self.assertEqual(before, self.snapshot())

    def mtimes(self):
        return {
            p.relative_to(self.root): p.stat().st_mtime_ns
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def test_native_missing_translation_preserves_source_and_can_retry(self):
        path = self.root / "languages/js-strings.json"
        original = path.read_bytes()
        strings = json.loads(original)
        strings.append("Synthetic untranslated version fixture")
        path.write_text(json.dumps(strings, ensure_ascii=False))
        before, mtimes = self.snapshot(), self.mtimes()
        with self.assertRaises(subprocess.CalledProcessError):
            VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(mtimes, self.mtimes())
        path.write_bytes(original)
        VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(
            json.loads((self.root / "package.json").read_text())["version"], "2.2.1-rc.3"
        )

    def test_native_parse_error_preserves_source_and_can_retry(self):
        path = self.root / "languages/wp-xp-core-en_US.po"
        original = path.read_bytes()
        with path.open("a") as output:
            output.write('\nmsgid "unterminated fixture\n')
        before, mtimes = self.snapshot(), self.mtimes()
        with self.assertRaises(subprocess.CalledProcessError):
            VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(mtimes, self.mtimes())
        path.write_bytes(original)
        VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(
            json.loads((self.root / "package.json").read_text())["version"], "2.2.1-rc.3"
        )
