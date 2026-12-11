"""Exercise the Windows UI against an isolated loopback SFTP server."""

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from loopback import Loopback
from PyQt5.QtCore import QMimeData, QPointF, Qt, QUrl
from PyQt5.QtGui import QDropEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QInputDialog

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from app import Window, application
from store import Store
from widgets import ProfileDialog, compare_entries


def wait(predicate, seconds=12):
    until = time.monotonic() + seconds
    while not predicate():
        QTest.qWait(25)
        if time.monotonic() > until:
            raise TimeoutError("Workspace state did not settle")


class WorkspaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or application()

    def setUp(self):
        self.srv = self.enterContext(Loopback())
        self.store = Store(self.srv.data)
        self.addCleanup(self.store.db.close)
        self.srv.seed(self.store)
        self.win = Window(self.store)
        self.win.setAttribute(Qt.WA_DontShowOnScreen)
        self.win.show()
        self.addCleanup(self.win.close)
        self.errors = []
        self.win.alert = self.errors.append

    def connect(self):
        w = self.win
        w.connect_to(self.srv.profile)
        wait(
            lambda: (
                self.errors or (w.session and not w.local.busy and not w.remote.busy)
            )
        )
        self.assertEqual(self.errors, [])

    def test_auth_choices(self):
        dialog = ProfileDialog(self.win)
        for field, text in (("name", "Lab"), ("host", "[::1]"), ("user", "studio")):
            dialog.fields[field].setText(text)
        dialog.key.setText(str(self.srv.client))
        dialog.auth.setCurrentIndex(1)
        dialog.save(True)
        self.assertTrue(dialog.connect_now)
        self.assertEqual(
            dialog.profile,
            dict(
                name="Lab",
                host="::1",
                user="studio",
                port=22,
                auth="password",
                key="",
                remote="",
            ),
        )

    def test_compare_is_non_recursive(self):
        items = [
            ("file", "file", 10, 1),
            ("shared", "folder", 0, 2),
            ("abc", "file", 3, 4),
            ("new", "file", 10, 2),
        ]
        other = [
            ("file", "file", 10, 3),
            ("shared", "folder", 0, 4),
            ("abc", "file", 4, 4),
        ]
        self.assertEqual(
            compare_entries(items, other, True),
            {"file": "Older", "abc": "Size", "new": "Only local"},
        )

    def test_desktop_transfer_and_navigation(self):
        srv, w = self.srv, self.win
        (srv.local / "notes").mkdir()
        (srv.remote / "report.txt").write_text("verified")
        (srv.remote / "archive").mkdir()
        self.connect()
        w.compare.click()
        self.assertEqual(w.local.model.differences, {"notes": "Only local"})
        w.remote.search.setText("REPORT")
        self.assertEqual(w.remote.model.rowCount(), 1)
        w.remote.table.selectRow(0)
        w.remote.transfer.click()
        wait(lambda: len(w.local.all) == 2 and not w.batch)
        self.assertEqual((srv.local / "report.txt").read_text(), "verified")
        self.assertEqual(w.remote.model.rowCount(), 0)
        w.compare.click()
        w.remote.clear_filter()
        w.local.open(w.local.model.index(0, 0))
        wait(lambda: not w.local.busy)
        self.assertEqual(Path(w.local.path), srv.local / "notes")
        w.local.parent_folder()
        wait(lambda: not w.local.busy)
        self.assertEqual(Path(w.local.path), srv.local)
        with patch.object(QInputDialog, "getText", return_value=("design", True)):
            w.remote.new_folder.emit()
        wait(lambda: len(w.remote.all) == 3)
        w.remote.table.selectRow(1)
        with patch.object(QInputDialog, "getText", return_value=("images", True)):
            w.remote.rename.emit()
        wait(lambda: any(r[0] == "images" for r in w.remote.all))
        self.assertTrue((srv.remote / "images").is_dir())
        external = srv.root / "Explorer sample.txt"
        external.write_text("copied")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(external))])
        drop = QDropEvent(
            QPointF(3, 3),
            Qt.CopyAction | Qt.MoveAction,
            mime,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        w.remote.table.dropEvent(drop)
        self.assertEqual(drop.dropAction(), Qt.CopyAction)
        wait(lambda: len(w.remote.all) == 4 and not w.batch)
        self.assertEqual(
            (srv.remote / external.name).read_bytes(), external.read_bytes()
        )
        self.assertEqual(self.errors, [])
        self.assertTrue(all(j["status"] == "Complete" for j in self.store.jobs()))

    def test_editing_address_blocks_transfer_until_resolved(self):
        (self.srv.remote / "file").write_bytes(b"hello")
        self.connect()
        w = self.win
        w.remote.table.selectRow(0)
        self.assertTrue(w.remote.transfer.isEnabled())
        w.local.address.setText("another folder")
        self.assertFalse(w.remote.transfer.isEnabled())
        w.enqueue(w.remote)
        self.assertEqual(self.store.jobs(), [])
        w.local.cancel_edit()
        self.assertTrue(w.remote.transfer.isEnabled())
        w.remote.address.setText("/sites")
        self.assertFalse(w.remote.table.accepts_files)
        w.remote.cancel_edit()
        self.assertTrue(w.remote.table.accepts_files)

    def test_bookmark_reopens_pair(self):
        self.connect()
        w = self.win
        with patch.object(QInputDialog, "getText", return_value=("Saved pair", True)):
            w.save_pair()
        w.local.parent_folder()
        wait(lambda: not w.local.busy)
        w.bookmark_menu()
        action = next(
            a for a in w.bookmarks.menu().actions() if a.text() == "Saved pair"
        )
        action.trigger()
        wait(lambda: not w.local.busy and not w.remote.busy)
        self.assertEqual(Path(w.local.path), self.srv.local)
        w.remove_pair("bookmarks:loopback", "Saved pair")
        self.assertFalse(self.store.objects("settings")["bookmarks:loopback"])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
