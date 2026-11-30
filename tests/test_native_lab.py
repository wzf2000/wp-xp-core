"""Native temporary lab and atomic swap guards, without WordPress or a database."""

import ctypes
import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("native_lab", ROOT / "tools/wp-integration.py")
LAB = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LAB)


class NativeLab(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wp-xp-native-", dir=Path("/tmp").resolve())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def unix_socket(self):
        path = self.root / "database.sock"
        connection = socket.socket(socket.AF_UNIX)
        self.addCleanup(connection.close)
        connection.bind(str(path))
        return path

    def test_new_direct_lab_accepts_only_system_tmp_alias_and_canonical_root(self):
        target = self.root.with_name(self.root.name + "-new")
        self.assertEqual(LAB.new_lab(target), target)
        self.assertEqual(LAB.new_lab(Path("/tmp") / target.name), target)
        for invalid in [self.root, self.root / "nested", Path("/var/tmp/foreign-lab")]:
            with self.assertRaises(ValueError):
                LAB.new_lab(invalid)

    def test_additional_symlinks_and_traversal_are_rejected(self):
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        for invalid in [alias, alias / "new", self.root / ".." / "new"]:
            with self.assertRaises(ValueError):
                LAB.temporary_path(invalid)

    def test_native_socket_alias_is_canonicalized_and_tcp_is_bounded(self):
        path = self.unix_socket()
        host = "localhost:" + str(path)
        self.assertEqual(LAB.database_host(host), host)
        alias = Path("/tmp") / path.relative_to(Path("/tmp").resolve())
        self.assertEqual(LAB.database_host("localhost:" + str(alias)), host)
        for port in ["1", "3306", "65535"]:
            self.assertEqual(LAB.database_host("127.0.0.1:" + port), "127.0.0.1:" + port)
        for invalid in ["localhost:3306", "0.0.0.0:3306", "127.0.0.1:0", "127.0.0.1:65536"]:
            with self.assertRaises(ValueError):
                LAB.database_host(invalid)

    def test_socket_must_be_existing_native_socket_without_extra_symlinks(self):
        path = self.unix_socket()
        alias = self.root / "alias.sock"
        alias.symlink_to(path)
        regular = self.root / "regular"
        regular.write_text("not a socket")
        for invalid in [alias, regular, self.root / "missing", Path("/var/run/mysql.sock")]:
            with self.assertRaises(ValueError):
                LAB.database_host("localhost:" + str(invalid))

    def test_real_native_exchange_preserves_both_paths_and_swaps_inodes(self):
        first, second = self.root / "installed", self.root / "staged"
        first.mkdir()
        second.mkdir()
        (first / "version").write_text("old")
        (second / "version").write_text("new")
        before = (first.stat().st_ino, second.stat().st_ino)
        LAB.exchange_directories(first, second)
        self.assertEqual((first.stat().st_ino, second.stat().st_ino), before[::-1])
        self.assertEqual((first / "version").read_text(), "new")
        self.assertEqual((second / "version").read_text(), "old")

    def test_exchange_rejects_symlinks_and_cross_directory_targets(self):
        first, second = self.root / "installed", self.root / "staged"
        first.mkdir()
        second.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(second, target_is_directory=True)
        child = second / "child"
        child.mkdir()
        for invalid in [first, alias, child, self.root / "missing"]:
            with self.assertRaises(ValueError):
                LAB.exchange_directories(first, invalid)

    def test_linux_retains_renameat2_flags_and_reports_failure(self):
        first, second = self.root / "installed", self.root / "staged"
        first.mkdir()
        second.mkdir()
        library = MagicMock()
        library.renameat2.return_value = -1
        with patch.object(LAB.sys, "platform", "linux"), patch.object(
            LAB.ctypes, "CDLL", return_value=library
        ), patch.object(LAB.ctypes, "get_errno", return_value=5):
            with self.assertRaises(OSError) as failure:
                LAB.exchange_directories(first, second)
        self.assertEqual(failure.exception.errno, 5)
        library.renameat2.assert_called_once_with(-100, bytes(first), -100, bytes(second), 2)
        self.assertEqual(library.renameat2.restype, ctypes.c_int)

    def test_php_fixture_guards_accept_native_socket_and_reject_aliases(self):
        path = self.unix_socket()
        alias = self.root / "alias.sock"
        alias.symlink_to(path)
        probe = """require $argv[1];
$values = json_decode($argv[2], true);
echo json_encode(array_map('wp_xp_test_database_host', $values));"""
        hosts = [
            "localhost:" + str(path),
            "localhost:" + str(alias),
            "127.0.0.1:3306",
            "127.0.0.1:65536",
        ]
        output = subprocess.check_output(
            ["php", "-r", probe, str(ROOT / "tests/temporary-lab.php"), json.dumps(hosts)],
            text=True,
        )
        self.assertEqual(json.loads(output), [True, False, True, False])
