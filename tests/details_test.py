"""Inspect running and finished transfers from an isolated SQLite store."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from dialogs import TransferDetails
from store import Store


class DetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["port22"])

    def setUp(self):
        self.store = Store(Path(self.enterContext(TemporaryDirectory())))
        self.addCleanup(self.store.db.close)
        self.job = self.store.add(
            "test",
            "Download",
            "/source",
            "/target",
            [("tree", "folder", 0)]
            + [(f"tree/image-{i}.png", "file", 100) for i in range(90)],
            "skip",
        )
        self.folder = self.store.take(self.job)
        self.file = self.store.take(self.job)

    def open_details(self, status):
        self.store.status(self.job, status)
        job = self.store.jobs()[0]
        live = {self.file["id"]: (self.file["rel"], 39, 100, "working")}
        dlg = TransferDetails(None, self.store, job, "Lab 2", "Skip", lambda: live)
        dlg.setAttribute(Qt.WA_DontShowOnScreen)
        dlg.show()
        self.addCleanup(dlg.close)
        return dlg

    def test_running_and_completion(self):
        dlg = self.open_details("Running")
        self.assertEqual(dlg.filter.currentText(), "Active")
        self.assertEqual(dlg.table.rowCount(), 2)
        self.assertEqual(dlg.table.item(0, 2).text(), "Scanning")
        self.assertIn("39%", dlg.table.item(1, 3).text())
        self.assertLessEqual(dlg.width(), 780)
        self.assertLessEqual(dlg.height(), 520)
        self.store.finish(self.file["id"], "done")
        self.store.finish(self.folder["id"], "done")
        self.store.status(self.job, "Complete")
        dlg.refresh()
        self.assertFalse(dlg.timer.isActive())
        self.assertEqual(dlg.filter.currentText(), "All")
        self.assertEqual(dlg.table.rowCount(), dlg.PAGE)
        dlg.next.click()
        self.assertEqual(dlg.table.rowCount(), 91 - dlg.PAGE)
        dlg.search.setText("IMAGE-0.")
        dlg.search_timer.stop()
        dlg.reset_page()
        self.assertEqual(dlg.table.rowCount(), 1)
        self.assertIn("100%", dlg.table.item(0, 3).text())

    def test_failure_details(self):
        self.store.finish(self.file["id"], "failed", "Access denied")
        dlg = self.open_details("Needs attention")
        self.assertEqual(dlg.filter.currentText(), "Failed")
        self.assertEqual(dlg.table.rowCount(), 1)
        self.assertFalse(dlg.table.isColumnHidden(4))
        dlg.table.selectRow(0)
        self.assertEqual(dlg.error.text(), "Access denied")
        dlg.filter.setCurrentText("Waiting")
        self.assertTrue(dlg.table.isColumnHidden(4))
