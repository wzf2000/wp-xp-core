"""Version preparation changes only current identities, and uses native catalogs."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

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

    def modes(self):
        return {
            p.relative_to(self.root): p.stat().st_mode for p in self.root.rglob("*") if p.is_file()
        }

    @unittest.skipIf(os.geteuid() == 0, "Readonly filesystem check requires an ordinary user")
    def test_real_readonly_document_preserves_source_then_retries(self):
        path = self.root / "README.en.md"
        path.chmod(0o444)
        with self.assertRaises(PermissionError):
            path.open("wb")
        before, mtimes, modes = self.snapshot(), self.mtimes(), self.modes()
        with self.assertRaises(PermissionError):
            VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(mtimes, self.mtimes())
        self.assertEqual(modes, self.modes())
        path.chmod(0o640)
        VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_compilation_edit_of_translation_input_is_preserved(self):
        path = self.root / "languages/js-strings.json"
        strings = json.loads(path.read_text())
        strings.append("An editor added this while the compiler ran")
        edited = (json.dumps(strings, ensure_ascii=False, indent=2) + "\n").encode()
        compiler = self.root / "tools/languages.py"
        original_compiler = compiler.read_bytes()
        compiler.write_text(
            "from pathlib import Path\n"
            + "Path("
            + repr(str(path))
            + ").write_bytes("
            + repr(edited)
            + ")\n"
            + original_compiler.decode()
        )
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            VERSION.prepare("2.2.1-rc.3", self.root)
        before[path.relative_to(self.root)] = edited
        self.assertEqual(before, self.snapshot())
        self.assertEqual(path.read_bytes(), edited)
        compiler.write_bytes(original_compiler)
        # The editor resolves the new missing translation before retrying.
        with (self.root / "languages/wp-xp-core-en_US.po").open("a") as output:
            output.write(
                '\nmsgid "An editor added this while the compiler ran"\nmsgstr "New reviewed translation"\n'
            )
        VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(path.read_bytes(), edited)

    def test_real_replace_failure_restores_prior_writes_and_allows_retry(self):
        before, mtimes, modes = self.snapshot(), self.mtimes(), self.modes()
        replace = VERSION.os.replace
        calls = 0

        def fail_after_two_writes(source, target):
            nonlocal calls
            calls += 1
            if calls == 3:
                # Exercise a real filesystem error, not a fabricated return value.
                return replace(source, self.root / "missing-parent" / "destination")
            return replace(source, target)

        with patch.object(VERSION.os, "replace", side_effect=fail_after_two_writes):
            with self.assertRaises(FileNotFoundError):
                VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(mtimes, self.mtimes())
        self.assertEqual(modes, self.modes())
        VERSION.prepare("2.2.1-rc.3", self.root)

    def test_commit_conflict_preserves_editor_and_restores_own_writes(self):
        path = self.root / "README.en.md"
        before = self.snapshot()
        edited = path.read_bytes() + b"\nEditor text during commit.\n"
        replace = VERSION.os.replace
        calls = 0

        def edit_after_first_write(source, target):
            nonlocal calls
            result = replace(source, target)
            calls += 1
            if calls == 1:
                path.write_bytes(edited)
            return result

        with patch.object(VERSION.os, "replace", side_effect=edit_after_first_write):
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                VERSION.prepare("2.2.1-rc.3", self.root)
        before[path.relative_to(self.root)] = edited
        self.assertEqual(before, self.snapshot())
        VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertTrue(path.read_bytes().endswith(b"Editor text during commit.\n"))

    def test_symlink_target_conflict_is_rejected_without_changes(self):
        path = self.root / "README.en.md"
        original = path.read_bytes()
        path.unlink()
        other = self.root / "editor-document.md"
        other.write_bytes(original)
        path.symlink_to(other)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "symlink"):
            VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(path.is_symlink())

    def test_editor_change_to_written_target_is_not_overwritten_by_recovery(self):
        path = self.root / "package.json"
        original = path.read_bytes()
        edited = original + b"\n"
        replace = VERSION.os.replace
        calls = 0

        def edit_written_target(source, target):
            nonlocal calls
            result = replace(source, target)
            calls += 1
            if calls == 1:
                path.write_bytes(edited)
            return result

        with patch.object(VERSION.os, "replace", side_effect=edit_written_target):
            with self.assertRaisesRegex(RuntimeError, "edits preserved"):
                VERSION.prepare("2.2.1-rc.3", self.root)
        self.assertEqual(path.read_bytes(), edited)
        backups = list(self.root.glob(".version-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        backups[0].unlink()
        VERSION.prepare("2.2.1-rc.3", self.root)
