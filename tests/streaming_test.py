"""Real SFTP regressions for streaming discovery and restrictive server limits."""

import hashlib
import logging
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from loopback import Loopback

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from connection import Session
from sftp_requests import StatRequests, _Requests
from store import Store
from transfer import Batch, Endpoint


class StreamingTest(unittest.TestCase):
    def setUp(self):
        self.srv = self.enterContext(Loopback())
        self.store = Store(self.srv.data)
        self.addCleanup(self.store.db.close)
        self.srv.seed(self.store)
        self.session = Session(self.srv.profile, self.srv.identity, self.srv.data)
        self.addCleanup(self.session.close)
        self.session.connect()

    def copy(self, direction, folder, limit=1, expected="Complete"):
        src, dst = str(self.srv.local), "/"
        if direction == "Download":
            src, dst = dst, src
        identifier = self.store.add(
            self.srv.profile["id"], direction, src, dst, [(folder, "folder", 0)], "skip"
        )
        job = next(job for job in self.store.jobs() if job["id"] == identifier)
        batch = Batch(self.store, self.session, job, limit)
        batch.thread.start()
        self.addCleanup(batch.thread.join, 10)
        self.addCleanup(batch.pause)
        batch.thread.join(20)
        self.assertFalse(batch.thread.is_alive(), "Transfer stalled")
        self.assertEqual(batch.outcome, expected, self.store.errors(identifier))
        return batch

    def test_copy_while_first_listing_is_still_open(self):
        self.srv.max_channels = 2
        # The listing cannot deliver its second name until the first file lands.
        # This covers both the scanner's first partial page and eager worker wakeup.
        for direction in ("Upload", "Download"):
            with self.subTest(direction=direction):
                src, dest = self.srv.local, self.srv.remote
                if direction == "Download":
                    src, dest = dest, src
                src, dest = src / direction, dest / direction
                src.mkdir()
                for name in ("first", "second", "third"):
                    (src / name).write_bytes(name.encode())
                listing = Endpoint.list
                observed = threading.Event()

                def gated(endpoint, path):
                    for index, row in enumerate(listing(endpoint, path)):
                        yield row
                        if index == 0:
                            deadline = time.monotonic() + 8
                            while not (dest / row[0]).is_file():
                                if time.monotonic() >= deadline:
                                    raise AssertionError(
                                        "No file landed during discovery"
                                    )
                                time.sleep(0.01)
                            observed.set()

                with patch.object(Endpoint, "list", gated):
                    self.copy(direction, direction)
                self.assertTrue(observed.is_set())
                for file in src.iterdir():
                    self.assertEqual(file.read_bytes(), (dest / file.name).read_bytes())

    def test_deep_path_and_changed_ancestor(self):
        # Single-character components avoid legacy MAX_PATH in the test runner.
        rel = "/".join(["d"] * (StatRequests.limit + 2))
        base = self.srv.remote
        (base / rel).mkdir(parents=True)
        (base / rel / "payload").write_bytes(b"deep")
        (base / "changed").write_bytes(b"file replaces folder")
        with self.session.channel() as channel:
            for source, root in ((Endpoint(channel), "/"), (Endpoint(), str(base))):
                self.assertEqual(source.inspect_path(root, rel + "/payload").st_size, 4)
                self.assertIsNone(source.inspect_path(root, rel + "/missing"))
                with self.assertRaisesRegex(ValueError, "changed type"):
                    source.inspect_path(root, "changed/payload")

    def test_metadata_replies_match_request_ids(self):
        (self.srv.remote / "first").write_bytes(b"a")
        (self.srv.remote / "other").write_bytes(b"abc")
        with self.session.channel() as channel:
            queries = StatRequests(channel, ["/first", "/missing", "/other"])
            receive = queries._async_response
            buffered = []

            def reorder(*reply):
                buffered.append(reply)
                if len(buffered) == 3:
                    for response in reversed(buffered):
                        receive(*response)

            with patch.object(queries, "_async_response", reorder):
                a, missing, b = queries.results()
            self.assertEqual((a.st_size, missing, b.st_size), (1, None, 3))
            # The channel can service an unrelated request after the whole batch.
            self.assertEqual(channel.lstat("/other").st_size, 3)

    def test_directory_eof_arriving_first_does_not_drop_entries(self):
        names = {f"item-{n}" for n in range(24)}
        for name in names:
            (self.srv.remote / name).touch()
        receive = _Requests._async_response
        buffered = []

        def reverse_window(receiver, *reply):
            buffered.append(reply)
            if len(buffered) == 4:
                for response in reversed(buffered):
                    receive(receiver, *response)
                buffered.clear()

        with self.session.channel() as channel:
            with patch.object(_Requests, "_async_response", reverse_window):
                listed = list(Endpoint(channel).list("/"))
            self.assertCountEqual([row[0] for row in listed], names)
            self.assertFalse(channel._expecting)
            self.assertEqual(channel.lstat("/item-0").st_size, 0)

    def test_source_changes_after_last_read(self):
        src, dest = self.srv.remote, self.srv.local
        (src / "tree").mkdir(parents=True)
        payload = src / "tree" / "payload"
        payload.write_bytes(b"original")
        fsync = os.fsync

        def change_source(fd):
            fsync(fd)
            payload.write_bytes(b"changed size")

        with patch("transfer.os.fsync", side_effect=change_source):
            batch = self.copy("Download", "tree", expected="Needs attention")
        self.assertIn("Source changed", str(self.store.errors(batch.job["id"])))
        self.assertEqual(list((dest / "tree").iterdir()), [])

    def test_server_with_one_sftp_channel_drains_both_queues(self):
        self.srv.max_channels = 1
        src, dest = self.srv.remote, self.srv.local
        for i in range(18):
            folder = src / "tree" / str(i) / "leaf"
            folder.mkdir(parents=True)
            (folder / "payload").write_bytes(str(i).encode() * 1024)
        batch = self.copy("Download", "tree", limit=8)
        self.assertEqual(batch.worker_count, 1)

        def hashes(base):
            return {
                p.relative_to(base): hashlib.sha256(p.read_bytes()).digest()
                for p in base.rglob("payload")
            }

        self.assertEqual(hashes(src), hashes(dest))


if __name__ == "__main__":
    logging.getLogger("paramiko.transport").setLevel(logging.CRITICAL)
    unittest.main()
