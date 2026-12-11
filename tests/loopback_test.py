"""End-to-end PORT22 checks over real SFTP, with a fresh server per test."""

import hashlib
import logging
import multiprocessing
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import paramiko
from loopback import Loopback

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from connection import Session, describe, fingerprint, load_key
from store import Store
from transfer import Batch


def manifest(root):
    """Include empty directories, zero-length files and hidden entries."""
    return {
        path.relative_to(root): hashlib.sha256(path.read_bytes()).digest()
        if path.is_file()
        else None
        for path in root.rglob("*")
    }


def exit_while_copying(data):
    """Only run in a child process, with the isolated server and disposable queue."""
    store = Store(data)
    profile = store.objects("profiles")["loopback"]
    identity = load_key(profile["key"], lambda: "")
    session = Session(profile, identity, data)
    session.connect()
    job = store.jobs()[0]
    store.retry(job["id"])
    batch = Batch(store, session, job, 1)
    batch.thread.start()
    while batch.thread.is_alive():
        if batch.snapshot()[1]:
            os._exit(41)  # No close handlers, SQLite shutdown or worker cleanup.
        time.sleep(0.005)
    raise AssertionError("Expected to stop while copying")


class Transfers(unittest.TestCase):
    def setUp(self):
        self.srv = self.enterContext(Loopback())
        self.local = self.srv.local
        self.remote = self.srv.remote
        self.reopen()

    def reopen(self):
        self.store = Store(self.srv.data)
        self.addCleanup(self.store.db.close)
        self.session = Session(self.srv.profile, self.srv.identity, self.store.path)
        self.addCleanup(self.session.close)

    def enqueue(self, direction, *names, policy="skip"):
        profile = self.srv.profile
        source, target = str(self.local), "/"
        root = self.local
        if direction == "Download":
            source, target = target, source
            root = self.remote
        entries = []
        for name in names:
            path = root / name
            kind = "folder" if path.is_dir() else "file"
            entries.append((name, kind, path.stat().st_size if kind == "file" else 0))
        return self.store.add(profile["id"], direction, source, target, entries, policy)

    def start(self, job_id):
        self.session.connect(lambda *args: args[-1] == fingerprint(self.srv.host))
        job = next(job for job in self.store.jobs() if job["id"] == job_id)
        batch = Batch(self.store, self.session, job, 4)
        batch.thread.start()
        self.addCleanup(batch.thread.join, 10)
        self.addCleanup(batch.pause)
        return batch

    def finish(self, batch, expected="Complete", timeout=40):
        batch.thread.join(timeout)
        self.assertFalse(batch.thread.is_alive(), "Transfer timed out")
        job = batch.job["id"]
        self.assertEqual(batch.outcome, expected, self.store.errors(job))
        self.assertEqual(self.store.jobs()[0]["status"], expected)
        self.assertFalse(list(self.srv.root.rglob("*.part")))
        return self.store.progress(job, {})

    def staged(self, job, destination=None):
        destination = destination or self.local
        batch = self.start(job)
        deadline = time.monotonic() + 10
        while batch.thread.is_alive() and time.monotonic() < deadline:
            if batch.snapshot()[1] and list(destination.glob("*.part")):
                return batch
            time.sleep(0.005)
        self.fail(f"Did not observe a partial transfer: {self.store.errors(job)}")

    def test_round_trip(self):
        folder = self.local / "Web release"
        (folder / "empty folder").mkdir(parents=True)
        (folder / "empty file").touch()
        (folder / ".env").write_bytes(b"TEST=1\n")
        count = max(6, int(os.environ.get("PORT22_TEST_FILES", "38")))
        for i in range(count - 6):
            target = folder / f"Site {i % 4}"
            target.mkdir(exist_ok=True)
            (target / f"Café [{i}].bin").write_bytes(os.urandom(230 + i))
        for i in range(4):
            (folder / f"clip-{i}").write_bytes(os.urandom(1024 * 1024 + 37))
        expected = manifest(self.local)
        timeout = 40 + count // 5
        progress = self.finish(
            self.start(self.enqueue("Upload", folder.name)), timeout=timeout
        )
        self.assertEqual(progress["copied"], count)
        self.assertEqual(progress["transferred"], progress["size"])
        self.assertEqual(manifest(self.remote), expected)
        self.local = self.srv.root / "restored"
        self.local.mkdir()
        self.finish(self.start(self.enqueue("Download", folder.name)), timeout=timeout)
        self.assertEqual(manifest(self.local), expected)

    def test_conflicts_and_safe_failure(self):
        src = self.local / "photo.jpg"
        dst = self.remote / src.name
        src.write_bytes(b"replacement")
        dst.write_bytes(b"original")
        progress = self.finish(self.start(self.enqueue("Upload", src.name)))
        self.assertEqual(progress["skipped"], 1)
        self.assertEqual(dst.read_bytes(), b"original")
        self.srv.can_replace = False
        other = self.local / "also.txt"
        other.write_bytes(b"once")
        job = self.enqueue("Upload", src.name, other.name, policy="replace")
        self.finish(self.start(job), "Needs attention")
        self.assertEqual(self.store.errors(job)[0]["rel"], src.name)
        self.assertEqual(dst.read_bytes(), b"original")
        self.assertEqual((self.remote / other.name).read_bytes(), b"once")
        other.write_bytes(b"changed after success")
        self.srv.can_replace = True
        self.store.retry(job)
        self.finish(self.start(job))
        self.assertEqual(dst.read_bytes(), src.read_bytes())
        self.assertEqual((self.remote / other.name).read_bytes(), b"once")

    def test_short_reads(self):
        self.srv.read_limit = 12288
        src = self.remote / "short.bin"
        src.write_bytes(os.urandom(1024 * 1024 + 19999))
        self.finish(self.start(self.enqueue("Download", src.name)))
        self.assertEqual((self.local / src.name).read_bytes(), src.read_bytes())

    def test_failed_write_in_middle_of_window(self):
        # Later writes can extend a file to its full size despite a failed block.
        self.srv.fail_write_at = 65536
        src = self.local / "image.bin"
        src.write_bytes(os.urandom(1024 * 1024))
        dst = self.remote / src.name
        dst.write_bytes(b"previous")
        job = self.enqueue("Upload", src.name, policy="replace")
        self.finish(self.start(job), "Needs attention")
        self.assertEqual(dst.read_bytes(), b"previous")

    def prepare_download(self):
        self.srv.delay = 0.003
        self.source = self.remote / "archive.bin"
        self.dest = self.local / self.source.name
        self.source.write_bytes(os.urandom(4 * 1024 * 1024 + 127))
        self.dest.write_bytes(b"previous")
        return self.enqueue("Download", self.source.name, policy="replace")

    def test_pause_and_reopen(self):
        job = self.prepare_download()
        batch = self.staged(job)
        batch.pause()
        self.finish(batch, "Paused")
        self.assertEqual(self.dest.read_bytes(), b"previous")
        self.session.close()
        self.store.db.close()
        self.reopen()
        self.assertEqual(self.store.jobs()[0]["status"], "Paused")
        self.session.connect()  # No second fingerprint prompt.
        self.store.retry(job)
        self.finish(self.start(job))
        self.assertEqual(self.dest.read_bytes(), self.source.read_bytes())

    def recover_after_exit(self, direction):
        self.srv.delay = 0.004
        self.srv.seed(self.store)
        source, dest = self.local / "update.bin", self.remote / "update.bin"
        if direction == "Download":
            source, dest = dest, source
        source.write_bytes(os.urandom(4 * 1024 * 1024 + 177))
        dest.write_bytes(b"original")
        job = self.enqueue(direction, source.name, policy="replace")
        self.store.db.close()
        child = multiprocessing.get_context("spawn").Process(
            target=exit_while_copying, args=(self.srv.data,)
        )
        child.start()
        child.join(20)
        if child.is_alive():
            child.terminate()
            child.join()
        self.assertEqual(child.exitcode, 41)
        self.assertEqual(dest.read_bytes(), b"original")
        self.assertTrue(list(dest.parent.glob("*.part")))
        self.reopen()
        self.assertEqual(self.store.jobs()[0]["status"], "Paused")
        self.store.retry(job)
        self.finish(self.start(job))
        self.assertEqual(dest.read_bytes(), source.read_bytes())

    def test_crash_during_download(self):
        self.recover_after_exit("Download")

    def test_crash_during_upload(self):
        self.recover_after_exit("Upload")

    def test_network_drop_during_download(self):
        job = self.prepare_download()
        batch = self.staged(job)
        self.srv.transports[-1].close()
        self.assertEqual(self.dest.read_bytes(), b"previous")
        self.finish(batch)
        self.assertGreaterEqual(len(self.srv.transports), 2)
        self.assertEqual(self.dest.read_bytes(), self.source.read_bytes())

    def test_network_drop_during_upload(self):
        self.srv.delay = 0.003
        src = self.local / "video.bin"
        dst = self.remote / src.name
        src.write_bytes(os.urandom(4 * 1024 * 1024 + 127))
        dst.write_bytes(b"previous")
        job = self.enqueue("Upload", src.name, policy="replace")
        batch = self.staged(job, self.remote)
        self.srv.transports[-1].close()
        self.assertEqual(dst.read_bytes(), b"previous")
        self.finish(batch)
        self.assertGreaterEqual(len(self.srv.transports), 2)
        self.assertEqual(dst.read_bytes(), src.read_bytes())

    def test_changed_source_is_not_published(self):
        job = self.prepare_download()
        batch = self.staged(job)
        with self.source.open("ab") as stream:
            stream.write(b"more")
        self.finish(batch, "Needs attention")
        self.assertEqual(self.dest.read_bytes(), b"previous")
        self.assertIn("changed", self.store.errors(job)[0]["error"].lower())


class Trust(unittest.TestCase):
    @patch("paramiko.client.Agent")
    def test_agent_only_on_request_and_after_verification(self, agent):
        with Loopback() as srv:
            profile = dict(srv.profile, auth="agent", key="")
            session = Session(profile, None, srv.data)
            try:
                with self.assertRaises(ValueError):
                    session.connect(lambda *_: False)
                agent.assert_not_called()
                agent.return_value.get_keys.return_value = ()
                with self.assertRaises(paramiko.AuthenticationException) as failure:
                    session.connect(lambda *args: args[-1] == fingerprint(srv.host))
                self.assertIn("Pageant", describe(failure.exception))
                agent.return_value.get_keys.return_value = (srv.identity,)
                session.connect()
                with session.channel() as channel:
                    self.assertEqual(channel.normalize("."), "/")
            finally:
                session.close()
            self.assertEqual(agent.return_value.get_keys.call_count, 2)
            self.assertEqual(srv.password_attempts, 0)
            agent.reset_mock()
            session = Session(srv.profile, None, srv.data)
            try:
                with self.assertRaises(paramiko.SSHException):
                    session.connect()
                agent.assert_not_called()
            finally:
                session.close()

    def test_password_only_after_verification(self):
        with Loopback() as srv:
            session = Session(srv.profile, srv.password, srv.data)
            try:
                with self.assertRaises(ValueError):
                    session.connect(lambda *_: False)
                self.assertEqual(srv.password_attempts, 0)
                session.connect(lambda *args: args[-1] == fingerprint(srv.host))
                self.assertEqual(srv.password_attempts, 1)
                with session.channel() as channel:
                    self.assertEqual(channel.listdir("/"), [])
            finally:
                session.close()
            self.assertIsNone(session.identity)

    def test_encrypted_key_and_server_pinning(self):
        with Loopback(passphrase="temporary") as srv:
            with self.assertRaises(ValueError):
                load_key(srv.client, lambda: "incorrect")
            identity = load_key(srv.client, lambda: "temporary")
            session = Session(srv.profile, identity, srv.data)
            known = srv.data / "known_hosts"
            try:
                with self.assertRaises(ValueError):
                    session.connect(lambda *_: False)
                self.assertFalse(known.exists())
                session.connect(lambda *args: args[-1] == fingerprint(srv.host))
                pinned = known.read_bytes()
                with session.channel() as channel:
                    self.assertEqual(channel.normalize("."), "/")
            finally:
                session.close()
            srv.host = paramiko.RSAKey.generate(2048)
            session = Session(srv.profile, identity, srv.data)
            try:
                with self.assertRaises(paramiko.BadHostKeyException):
                    session.connect(lambda *_: True)
                self.assertEqual(known.read_bytes(), pinned)
            finally:
                session.close()


if __name__ == "__main__":
    # Closing test sockets deliberately produces transport reset diagnostics.
    logging.getLogger("paramiko.transport").setLevel(logging.CRITICAL)
    unittest.main(verbosity=2)
