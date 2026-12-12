"""Measure actual concurrent file reads on one disposable SFTP connection."""

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from loopback import Loopback, _File

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from connection import Session
from store import Store
from transfer import Batch


class ParallelDownloads(unittest.TestCase):
    def run_batch(self, server_limit):
        srv = self.enterContext(Loopback())
        srv.max_channels = server_limit
        store = Store(srv.data)
        self.addCleanup(store.db.close)
        srv.seed(store)
        session = Session(srv.profile, srv.identity, srv.data)
        self.addCleanup(session.close)
        session.connect()

        # Include a second wave to exercise reuse of the accepted channels.
        files = {f"sample-{i}.bin": bytes([i]) * (65536 + i) for i in range(25)}
        for name, payload in files.items():
            (srv.remote / name).write_bytes(payload)
        job = store.add(
            srv.profile["id"],
            "Download",
            "/",
            str(srv.local),
            [(name, "file", len(data)) for name, data in files.items()],
            "skip",
        )
        batch = Batch(store, session, store.jobs()[0], limit=20)
        expected = server_limit or 20
        waiting = set()
        lock = threading.Lock()
        full = threading.Event()
        release = threading.Event()
        read = _File.read

        def gate(handle, offset, length):
            # Hold the first real response from each file until we see overlap.
            data = read(handle, offset, length)
            if offset == 0 and not release.is_set():
                with lock:
                    waiting.add(Path(handle.readfile.name).name)
                    if len(waiting) == expected:
                        full.set()
                if not release.wait(20):
                    raise TimeoutError("SFTP read gate was not released")
            return data

        self.enterContext(patch.object(_File, "read", gate))
        batch.thread.start()
        self.addCleanup(batch.thread.join, 10)
        self.addCleanup(batch.pause)
        try:
            self.assertTrue(full.wait(15), f"Only {len(waiting)} files overlapped")
            active, _ = batch.snapshot()
            with lock:
                self.assertEqual(len(waiting), expected)
                self.assertEqual({row[0] for row in active.values()}, waiting)
        finally:
            release.set()

        batch.thread.join(30)
        self.assertFalse(batch.thread.is_alive(), "Download batch timed out")
        self.assertEqual(batch.outcome, "Complete", store.errors(job))
        self.assertEqual(len(srv.transports), 1)
        self.assertEqual(len(srv.subsystems), expected)
        self.assertEqual(store.progress(job, {})["copied"], len(files))
        self.assertEqual({p.name for p in srv.local.iterdir()}, set(files))
        for name, payload in files.items():
            self.assertEqual((srv.local / name).read_bytes(), payload)

    def test_twenty_simultaneous_downloads(self):
        self.run_batch(server_limit=None)

    def test_twenty_requested_on_three_channel_server(self):
        self.run_batch(server_limit=3)


if __name__ == "__main__":
    unittest.main()
