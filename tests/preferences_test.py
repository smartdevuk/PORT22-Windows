"""Exercise the real Qt update flow with synthetic GitHub data and no setup launch."""

import json
import sys
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QApplication, QMessageBox
from updates_test import PAYLOAD, release
from workspace_test import wait

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
import updates
from app import Window, application
from store import Store


class UpdateFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or application()

    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(folder)
        self.addCleanup(self.store.db.close)
        self.request = self.enterContext(patch("updates._open"))
        self.launch = self.enterContext(patch("preferences.os.startfile", create=True))
        self.confirm = self.enterContext(patch("preferences.QMessageBox.question"))
        self.confirm.return_value = QMessageBox.Yes
        self.enterContext(
            patch("preferences.tempfile.mkdtemp", return_value=folder / "setup")
        )
        (folder / "setup").mkdir()
        self.future = release("42.0.0")
        self.open_window()

    def open_window(self):
        self.win = Window(self.store)
        self.win.setAttribute(Qt.WA_DontShowOnScreen)
        self.win.show()
        self.addCleanup(self.win.close)
        self.p = self.win.prefs
        self.p.setAttribute(Qt.WA_DontShowOnScreen)

    def test_new_parallel_default_and_saved_limit(self):
        seen = []

        def choose():
            seen.append(
                (
                    self.p.parallel.minimum(),
                    self.p.parallel.value(),
                    self.p.parallel.maximum(),
                )
            )
            self.p.parallel.setValue(20)
            self.p.accept()

        QTimer.singleShot(0, choose)
        self.win.preferences()
        self.assertEqual(seen, [(1, 8, 20)])
        self.assertEqual(self.store.objects("settings")["parallel"], 20)
        self.win.close()
        self.open_window()
        QTimer.singleShot(0, choose)
        self.win.preferences()
        self.assertEqual(seen[-1], (1, 20, 20))

    def test_startup_opt_in_and_transfer_settings(self):
        self.request.assert_not_called()

        def save():
            self.p.parallel.setValue(6)
            self.p.motion.setChecked(False)
            self.p.automatic.setChecked(True)
            self.p.accept()

        QTimer.singleShot(0, save)
        self.win.pref_button.click()
        self.assertEqual(
            self.store.objects("settings"),
            {"parallel": 6, "motion": False, "check_updates": True},
        )
        self.win.close()
        self.request.return_value = BytesIO(json.dumps(self.future).encode())
        self.open_window()
        wait(self.win.update_button.isVisible)
        self.assertIn("42.0.0", self.p.status.text())
        self.request.assert_called_once_with(updates.LATEST)
        self.launch.assert_not_called()
        self.assertFalse(self.p.isVisible())

    def test_failed_then_up_to_date(self):
        self.request.side_effect = [
            TimeoutError(),
            HTTPError(updates.LATEST, 403, "limited", {}, None),
            BytesIO(json.dumps(release(updates.VERSION)).encode()),
        ]
        self.p.show()
        for text in ("try again", "limited", "up to date"):
            self.p.check.click()
            wait(self.p.check.isEnabled)
            self.assertIn(text, self.p.status.text())
            self.assertFalse(self.win.update_button.isVisible())
            self.assertFalse(self.p.install.isVisible())

    def test_cancel_during_download(self):
        self.p.show()
        self.p.checked(updates.parse_release(self.future, updates.VERSION))
        resume = Event()
        self.request.side_effect = lambda url: resume.wait(5) and BytesIO(PAYLOAD)
        self.p.get.click()
        self.p.stop.click()
        resume.set()
        wait(self.p.get.isVisible)
        self.assertIn("cancelled", self.p.status.text())
        self.assertFalse(self.p.bar.isVisible())
        self.assertIsNone(self.p.setup)
        self.launch.assert_not_called()

    def get_update(self):
        self.p.show()
        self.request.side_effect = [
            BytesIO(json.dumps(self.future).encode()),
            BytesIO(PAYLOAD),
        ]
        self.p.check.click()
        wait(self.p.get.isVisible)
        self.p.get.click()
        wait(self.p.install.isVisible)
        self.assertEqual(self.p.setup.read_bytes(), PAYLOAD)
        self.assertEqual(self.p.bar.value(), 100)
        self.launch.assert_not_called()

    def test_decline_busy_or_modified_file_prevents_launch(self):
        self.get_update()
        self.confirm.return_value = QMessageBox.No
        self.p.install.click()
        self.confirm.return_value = QMessageBox.Yes
        with patch.object(self.win, "has_transfers", return_value=True):
            self.p.install.click()
        self.assertIn("pause", self.p.status.text())
        self.p.setup.write_bytes(b"different")
        self.p.install.click()
        self.assertTrue(self.p.get.isVisible())
        self.assertFalse(self.p.install.isVisible())
        self.launch.assert_not_called()

    def test_confirm_launch_and_close(self):
        self.get_update()
        setup = self.p.setup
        self.p.hide()
        QTimer.singleShot(0, self.p.install.click)
        self.win.update_button.click()
        self.launch.assert_called_once_with(str(setup))
        self.assertTrue(self.win.closing)
        self.assertFalse(self.win.isVisible())
        self.assertTrue(setup.exists())
