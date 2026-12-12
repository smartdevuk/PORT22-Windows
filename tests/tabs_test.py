"""Concurrent Windows workspaces against real, isolated loopback SFTP sessions."""

import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from loopback import Loopback, _File
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMessageBox, QTabBar
from workspace_test import wait

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from app import Window, application
from connection import fingerprint
from sftp_requests import WINDOW
from store import Store


class ParallelTabs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or application()

    def setUp(self):
        self.errors = []
        self.gates = {}
        read = _File.read

        def hold_second_window(handle, offset, length):
            # Let the first MiB travel over the wire, then hold the next response.
            # Both downloads must get this far before either is allowed to finish.
            gate = self.gates.get(Path(handle.readfile.name))
            if gate and offset == WINDOW:
                started, resume = gate
                started.set()
                if not resume.wait(25):
                    raise TimeoutError("Timed out waiting for the other workspace")
            return read(handle, offset, length)

        self.enterContext(patch.object(_File, "read", hold_second_window))

    def sample(self, path, byte):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(byte * (WINDOW + 17))
        self.gates[path] = threading.Event(), threading.Event()
        return self.gates[path]

    def window(self, *servers):
        self.store = Store(servers[0].data)
        self.addCleanup(self.store.db.close)
        for i, srv in enumerate(servers):
            srv.profile.update(id=f"test-{i}", name=f"Server {i}")
            self.store.save("profiles", srv.profile["id"], srv.profile)
            self.store.save(
                "settings", "last_local:" + srv.profile["id"], str(srv.local)
            )
        trusted = {f"[127.0.0.1]:{s.port}": fingerprint(s.host) for s in servers}
        w = self.win = Window(self.store)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.alert = self.errors.append
        w.trust = lambda host, algorithm, fp: trusted.get(host) == fp
        w.show()
        self.addCleanup(self.close_window)
        return w

    def close_window(self):
        for _, resume in self.gates.values():
            resume.set()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.win.close()
            wait(lambda: not self.win.isVisible())

    def connect(self, srv):
        w = self.win
        count = len(w.workspaces)
        w.show_page(0)
        w.connect_to(srv.profile)
        wait(
            lambda: (
                self.errors
                or (
                    len(w.workspaces) == count + 1
                    and w.current
                    and w.current.session
                    and w.current.remote.path
                    and w.current.local.path
                    and not w.current.remote.busy
                    and not w.current.local.busy
                )
            )
        )
        self.assertEqual(self.errors, [])
        self.assertEqual(w.stack.currentIndex(), 1)
        self.assertEqual(w.current.session.profile["port"], srv.port)
        return w.current

    def download(self, tab, name):
        before = {j["id"] for j in self.store.jobs()}
        names = [row[0] for row in tab.remote.model.rows]
        tab.remote.table.selectRow(names.index(name))
        self.assertTrue(tab.remote.transfer.isEnabled())
        tab.remote.transfer.click()
        [job] = [j for j in self.store.jobs() if j["id"] not in before]
        return job["id"]

    def job(self, key):
        return next(j for j in self.store.jobs() if j["id"] == key)

    def test_two_servers_progress_together_and_pause_in_background(self):
        a = self.enterContext(Loopback())
        b = self.enterContext(Loopback())
        src_a = a.remote / "Site" / "assets" / "first.bin"
        src_b = b.remote / "Site" / "assets" / "second.bin"
        started_a, release_a = self.sample(src_a, b"A")
        started_b, release_b = self.sample(src_b, b"B")
        w = self.window(a, b)
        first = self.connect(a)
        job_a = self.download(first, "Site")
        wait(started_a.is_set)
        second = self.connect(b)
        job_b = self.download(second, "Site")
        wait(started_b.is_set)
        w.tick()
        self.assertIsNot(first.series, second.series)
        for tab, job, path in (
            (first, job_a, "Site/assets/first.bin"),
            (second, job_b, "Site/assets/second.bin"),
        ):
            self.assertIs(tab.batch.session, tab.session)
            self.assertEqual(tab.batch.job["id"], job)
            self.assertEqual(self.job(job)["status"], "Running")
            self.assertEqual(
                list(tab.series.active.values()), [(path, WINDOW, WINDOW + 17)]
            )
            self.assertEqual([t[0] for t in tab.work_lanes.tracks.values()], [path])
            self.assertFalse(tab.work_lanes.isHidden())

        w.show_page(2)
        self.assertEqual(set(w.queue_widgets), {job_a, job_b})
        self.assertEqual(w.picker.count(), 2)
        w.picker.setCurrentIndex(1)
        self.assertIs(w.queue_monitor.series, second.series)
        self.assertIn("second.bin", w.lanes.accessibleDescription())
        self.assertTrue(w.prefs.busy())
        w.action(self.job(job_a))
        release_a.set()
        wait(lambda: not first.batch and self.job(job_a)["status"] == "Paused")
        self.assertEqual(self.job(job_b)["status"], "Running")
        self.assertFalse(second.batch.stop.is_set())
        w.action(self.job(job_a))
        wait(lambda: self.job(job_a)["status"] == "Complete" and not first.batch)
        self.assertEqual(self.job(job_b)["status"], "Running")
        release_b.set()
        wait(lambda: self.job(job_b)["status"] == "Complete" and not second.batch)
        for srv, path in ((a, src_a), (b, src_b)):
            target = srv.local / path.relative_to(srv.remote)
            self.assertEqual(target.read_bytes(), path.read_bytes())
            self.assertEqual(list(target.parent.iterdir()), [target])
        self.assertEqual(self.errors, [])

    def test_duplicate_button_tab_switch_and_saved_panel_layout(self):
        srv = self.enterContext(Loopback())
        w = self.window(srv)
        first = self.connect(srv)
        first.duplicate.click()
        wait(lambda: len(w.workspaces) == 2 and not w.remote.busy and not w.local.busy)
        second = w.current
        self.assertNotEqual(first.name, second.name)
        self.assertIsNot(first.session, second.session)
        QTest.mouseClick(w.tabs, Qt.LeftButton, pos=w.tabs.tabRect(0).center())
        self.assertIs(w.current, first)
        w.cycle(1)
        self.assertIs(w.current, second)
        second.panes.moveSplitter(412, 1)
        self.assertEqual(
            self.store.objects("settings")["layout:panes"], second.panes.sizes()
        )
        w.tabs.tabButton(0, QTabBar.RightSide).click()
        self.assertIs(w.current, second)
        self.assertEqual(w.workspaces, [second])
        other = self.connect(srv)
        self.assertAlmostEqual(second.panes.sizes()[0], other.panes.sizes()[0], delta=3)
        QTest.mouseDClick(other.panes.handle(1), Qt.LeftButton)
        a, b = other.panes.sizes()
        self.assertAlmostEqual(a, b, delta=2)
        self.assertEqual(self.errors, [])

    def test_same_profile_has_independent_navigation_and_queues(self):
        srv = self.enterContext(Loopback())
        started_a, release_a = self.sample(srv.remote / "Alpha" / "one.bin", b"1")
        started_b, release_b = self.sample(srv.remote / "Beta" / "two.bin", b"2")
        (srv.remote / "Alpha" / "later.txt").write_bytes(b"paused")
        (srv.remote / "Beta" / "next.txt").write_bytes(b"completed")
        destination = srv.local / "Second tab"
        destination.mkdir()

        w = self.window(srv)
        first = self.connect(srv)
        first.remote.goto.emit("/Alpha")
        wait(lambda: first.remote.path == "/Alpha" and not first.remote.busy)
        job_a = self.download(first, "one.bin")
        wait(started_a.is_set)
        later = self.download(first, "later.txt")
        second = self.connect(srv)
        self.assertIsNot(first.session, second.session)
        self.assertIsNot(
            first.session.client.get_transport(), second.session.client.get_transport()
        )
        second.remote.goto.emit("/Beta")
        second.local.goto.emit(str(destination))
        wait(lambda: not second.remote.busy and not second.local.busy)
        job_b = self.download(second, "two.bin")
        wait(started_b.is_set)
        next_job = self.download(second, "next.txt")
        w.activate(first)
        self.assertIs(w.current, first)
        self.assertEqual(first.remote.path, "/Alpha")
        self.assertEqual(Path(first.local.path), srv.local)
        self.assertEqual(first.batch.job["id"], job_a)
        self.assertEqual(second.batch.job["id"], job_b)
        self.assertEqual(self.job(later)["status"], "Queued")
        self.assertEqual(self.job(next_job)["status"], "Queued")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w.disconnect()
        release_a.set()
        wait(
            lambda: first not in w.workspaces and self.job(job_a)["status"] == "Paused"
        )
        self.assertIs(w.current, second)
        self.assertEqual(self.job(later)["status"], "Paused")
        self.assertEqual(self.job(job_b)["status"], "Running")
        self.assertEqual(self.job(next_job)["status"], "Queued")
        self.assertEqual(second.remote.path, "/Beta")
        self.assertEqual(Path(second.local.path), destination)
        release_b.set()
        wait(lambda: self.job(next_job)["status"] == "Complete" and not second.batch)
        self.assertEqual(self.job(job_b)["status"], "Complete")
        for name in ("two.bin", "next.txt"):
            self.assertEqual(
                (destination / name).read_bytes(),
                (srv.remote / "Beta" / name).read_bytes(),
            )
        self.assertFalse((srv.local / "one.bin").exists())
        self.assertFalse((srv.local / "later.txt").exists())
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
