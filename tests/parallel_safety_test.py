"""Two SFTP sessions can overlap safely, including identical destinations."""

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from loopback import Loopback

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from connection import Session
from store import Store
from transfer import Batch, Endpoint, _available, publish_copy


class ParallelSafety(unittest.TestCase):
    def setUp(self):
        self.srv = self.enterContext(Loopback())
        self.store = Store(self.srv.data)
        self.addCleanup(self.store.db.close)
        self.srv.seed(self.store)

    def make_batch(self, entries, upload=False):
        s = self.srv
        session = Session(dict(s.profile), s.identity, s.data)
        self.addCleanup(session.close)
        session.connect()
        direction, src, dst = "Download", "/", str(s.local)
        if upload:
            direction, src, dst = "Upload", dst, src
        identifier = self.store.add(
            s.profile["id"], direction, src, dst, entries, "skip"
        )
        job = next(j for j in self.store.jobs() if j["id"] == identifier)
        return Batch(self.store, session, job, 8)

    def start(self, batch):
        batch.thread.start()
        self.addCleanup(batch.thread.join, 10)
        self.addCleanup(batch.pause)

    def finish(self, batch, outcome="Complete"):
        batch.thread.join(15)
        self.assertFalse(batch.thread.is_alive(), "Transfer stalled")
        self.assertEqual(batch.outcome, outcome, self.store.errors(batch.job["id"]))
        self.assertFalse(batch.snapshot()[0])
        self.assertIsNone(batch.scanning_folder())

    def same_destination(self, upload):
        s = self.srv
        src, dst = (s.local, s.remote) if upload else (s.remote, s.local)
        (src / "same").write_bytes(b"payload")
        first, second = (
            self.make_batch([("same", "file", 7)], upload) for _ in range(2)
        )
        staged = threading.Event()
        release = threading.Event()
        waiting = threading.Event()
        commit, wait = Endpoint.commit, _available.wait

        def hold(endpoint, temp, dest, replace):
            staged.set()
            if not release.wait(10):
                raise TimeoutError("The other session never reached the destination")
            commit(endpoint, temp, dest, replace)

        def blocked(timeout):
            waiting.set()
            return wait(timeout)

        with (
            patch.object(Endpoint, "commit", hold),
            patch.object(_available, "wait", blocked),
        ):
            try:
                self.start(first)
                self.assertTrue(staged.wait(5))
                self.start(second)
                self.assertTrue(waiting.wait(5))
                self.assertEqual(len(list(dst.glob("*.part"))), 1)
                if upload:
                    second.pause()
                    self.finish(second, "Paused")
            finally:
                release.set()
            self.finish(first)
            if not upload:
                self.finish(second)
                self.assertEqual(
                    self.store.progress(second.job["id"], {})["skipped"], 1
                )
        self.assertEqual((dst / "same").read_bytes(), b"payload")
        self.assertFalse(list(dst.glob("*.part")))

    def test_download_waits_then_applies_conflict_policy(self):
        self.same_destination(False)

    def test_upload_can_pause_while_waiting_for_same_path(self):
        self.same_destination(True)

    def test_numbered_copy_skips_a_reserved_windows_name(self):
        dst = Endpoint()
        stop = threading.Event()
        temp = self.srv.local / "stage"
        temp.write_bytes(b"copy")
        with dst.reserve(str(self.srv.local / "Notes (2).txt"), stop):
            publish_copy(dst, str(temp), str(self.srv.local / "notes.txt"), stop)
        self.assertEqual((self.srv.local / "notes (3).txt").read_bytes(), b"copy")

    def test_folder_discovery_is_concurrent_and_visible(self):
        (self.srv.remote / "tree").mkdir()
        batches = [self.make_batch([("tree", "folder", 0)]) for _ in range(2)]
        scan = threading.Barrier(3, timeout=8)
        release = threading.Event()
        listing = Endpoint.list

        def gated(endpoint, path):
            scan.wait()
            release.wait(8)
            yield from listing(endpoint, path)

        with patch.object(Endpoint, "list", gated):
            try:
                for batch in batches:
                    self.start(batch)
                scan.wait()
                self.assertEqual(
                    [b.scanning_folder() for b in batches], ["tree", "tree"]
                )
            finally:
                release.set()
            for batch in batches:
                self.finish(batch)
        self.assertTrue((self.srv.local / "tree").is_dir())


if __name__ == "__main__":
    unittest.main()
