"""Windows filename, staging and persistent queue regressions."""

import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from conflicts import Paused
from sftp_requests import BLOCK, read_window, write_window
from store import Store, data_dir
from transfer import (
    Batch,
    Endpoint,
    copy_file,
    install_exclusive,
    kind,
    remove_interrupted,
    windows_name,
)


class WindowsPaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = Endpoint()

    def test_profile_data_path_and_override(self):
        with patch.dict(
            os.environ, {"LOCALAPPDATA": str(self.root), "PORT22_DATA_DIR": ""}
        ):
            self.assertEqual(data_dir(), self.root / "PORT22")
            os.environ["PORT22_DATA_DIR"] = str(self.root / "isolated")
            self.assertEqual(data_dir(), self.root / "isolated")

    def test_names_are_validated_before_any_local_lookup(self):
        for name in (
            "",
            ".",
            "..",
            "path/name",
            "a\0",
            r"..\parent",
            r"X:\drive",
            r"\\server\share",
            r"\root",
            r"\\?\device",
            "stream:ads",
            "con",
            "cOn.txt",
            "LPT1.log",
            "aux .txt",
            "COM¹",
            "conout$",
            "NUL.",
            "PRN",
            "final ",
            "newline\n",
            "a|b",
            "wild*card",
            '"quote"',
            "a?b",
            "<tag>",
            "x" * 256,
            "📁" * 128,
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                windows_name(name)
        for rel in ("../outside", "/absolute", "ok/../../x", "ok/./x", "a//b", "a/C:x"):
            with (
                self.subTest(rel=rel),
                patch.object(self.local, "stat") as lookup,
                self.assertRaises(ValueError),
            ):
                self.local.inspect_path(str(self.root), rel)
            lookup.assert_not_called()

    def test_native_paths_and_unicode(self):
        for name in ("server.config.json", ".env", "Conrad", "report ➋", "📁" * 127):
            self.assertEqual(windows_name(name), name)
        rel = "équipe/quarter 4/.env"
        self.assertEqual(
            self.local.paths(str(self.root), rel)[-1], str(self.root / rel)
        )
        self.assertEqual(Endpoint(Mock()).paths("/srv", rel)[-1], "/srv/" + rel)

    def test_windows_junctions_do_not_redirect_transfers(self):
        directory = SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0)
        junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=0xA0000003)
        cloud = SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=0x9000001A)
        self.assertEqual(kind(junction), "link")
        self.assertEqual(kind(cloud), "file")
        with patch.object(
            self.local, "stat", side_effect=[directory, junction]
        ) as lookup:
            with self.assertRaisesRegex(ValueError, "became a link"):
                self.local.inspect_path(str(self.root), "redirect/secret")
        self.assertEqual(lookup.call_count, 2)

    def test_unsupported_download_is_isolated_from_its_siblings(self):
        store = Store(self.root / "state")
        self.addCleanup(store.db.close)
        job = store.add(
            "test",
            "Download",
            "/src",
            str(self.root),
            [(r"..\outside", "file", 12), ("allowed", "file", 1)],
            "replace",
        )
        batch = Batch(store, Mock(), store.jobs()[0], 2)
        batch.work(store.take(job))
        self.assertIn("Windows", store.errors(job)[0]["error"])
        batch.session.channel.assert_not_called()
        self.assertEqual(store.take(job)["rel"], "allowed")

    def test_windows_case_collisions_across_rescans_and_restart(self):
        root = self.root / "state"
        store = Store(root)
        job = store.add(
            "test",
            "Download",
            "/src",
            str(self.root),
            [("tree/TÉST", "file", 1)],
            "replace",
        )
        first = store.take(job)
        self.assertIsNone(store.download_collision(first))
        store.finish(first["id"], "done")
        store.discovered(job, "tree", [("tree/tést", "file", 2)])
        store.db.close()
        store = Store(root)
        self.addCleanup(store.db.close)
        batch = Batch(store, Mock(), store.jobs()[0], 2)
        batch.work(store.take(job))
        batch.session.channel.assert_not_called()
        self.assertIn("tree/TÉST", store.errors(job)[0]["error"])

    def test_no_clobber_if_target_appears(self):
        temp = self.root / ".part"
        dest = self.root / "target"
        temp.write_bytes(b"copy")
        dest.write_bytes(b"created after lookup")
        with self.assertRaises(FileExistsError):
            install_exclusive(temp, dest)
        self.assertEqual(dest.read_bytes(), b"created after lookup")
        self.assertEqual(temp.read_bytes(), b"copy")

    def test_stale_handle_cleanup_retries_briefly_and_only_for_permission_errors(self):
        stop = threading.Event()
        with (
            patch.object(stop, "wait") as wait,
            patch.object(self.local, "remove") as remove,
        ):
            remove.side_effect = [PermissionError(), PermissionError(), None]
            remove_interrupted(self.local, "test.part", stop)
            self.assertEqual(remove.call_count, 3)
            self.assertEqual(wait.call_count, 2)
            remove.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                remove_interrupted(self.local, "test.part", stop)
            self.assertEqual(remove.call_count, 9)
            remove.side_effect = OSError()
            with self.assertRaises(OSError):
                remove_interrupted(self.local, "test.part", stop)
            self.assertEqual(remove.call_count, 10)

    def test_reordered_packets_keep_offsets_and_detect_rejected_writes(self):
        from paramiko.sftp import CMD_DATA, CMD_READ, CMD_STATUS

        pending = []
        file = Mock()

        def send(receiver, opcode, handle, pos, data):
            request_id = len(pending) + 1
            msg = Mock()
            msg.offset = pos
            if opcode == CMD_READ:
                msg.get_binary.return_value = bytes([request_id]) * data
            reply = CMD_DATA if opcode == CMD_READ else CMD_STATUS
            pending.append((receiver, reply, msg, request_id))
            return request_id

        def receive():
            receiver, *reply = pending.pop()
            receiver._async_response(*reply)

        def status(msg):
            if msg.offset == BLOCK:
                raise OSError("write rejected")

        file.sftp._async_request.side_effect = send
        file.sftp._read_response.side_effect = receive
        file.sftp._convert_status.side_effect = status
        expected = b"\x01" * BLOCK + b"\x02" * BLOCK + b"\x03" * 7
        self.assertEqual(b"".join(read_window(file, 0, len(expected))), expected)
        with self.assertRaisesRegex(IOError, "write rejected"):
            write_window(file, 0, expected)
        self.assertEqual(pending, [])

    def copy(self, source, dest, stop=None, progress=lambda *_: None):
        return copy_file(
            self.local,
            self.local,
            str(source),
            str(dest),
            dict(id=3, rel=dest.name),
            dict(id="batch"),
            stop or threading.Event(),
            progress,
            lambda *_: True,
            source.stat(),
            self.local.existing(dest),
        )

    def test_restart_replaces_staging_file_and_preserves_mtime(self):
        source = self.root / "payload"
        dest = self.root / "café file"
        temp = self.root / ".port22-batch-3.part"
        source.write_bytes(b"fresh")
        os.utime(source, (1_600_000_000,) * 2)
        temp.write_bytes(b"interrupted")
        self.assertEqual(self.copy(source, dest), "done")
        self.assertEqual(dest.read_bytes(), b"fresh")
        self.assertEqual(dest.stat().st_mtime, source.stat().st_mtime)
        self.assertFalse(temp.exists())
        source.write_bytes(b"")
        self.assertEqual(self.copy(source, dest), "done")
        self.assertEqual(dest.read_bytes(), b"")

    def test_pause_removes_incomplete_stage_and_preserves_target(self):
        source = self.root / "payload"
        source.write_bytes(b"z" * (1024 * 1024 + 10))
        dest = self.root / "target"
        dest.write_bytes(b"original")
        stop = threading.Event()
        with self.assertRaises(Paused):
            self.copy(source, dest, stop, lambda n, _: stop.set() if n else None)
        self.assertEqual(dest.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob("*.part")))

    def test_source_changed_before_commit_preserves_existing_file(self):
        source = self.root / "payload"
        source.write_bytes(b"new")
        dest = self.root / "target"
        dest.write_bytes(b"previous")
        with self.assertRaisesRegex(OSError, "Source changed"):
            self.copy(
                source,
                dest,
                progress=lambda n, _: source.write_bytes(b"edited") if n else None,
            )
        self.assertEqual(dest.read_bytes(), b"previous")
        self.assertFalse(list(self.root.glob("*.part")))


if __name__ == "__main__":
    unittest.main()
