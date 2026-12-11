"""One-file Keep both decisions on both ends of a real SFTP connection."""

import logging
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from loopback import Loopback
from PyQt5.QtWidgets import QApplication, QLabel

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from conflicts import ConflictRules, copy_name
from connection import Session
from dialogs import ConflictDialog
from store import Store
from transfer import Batch, Endpoint


class KeepBothTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["port22"])

    def test_one_file_dialog_and_default(self):
        file = Path(__file__).stat()
        folder = Path(__file__).parent.stat()
        dialog = ConflictDialog(None, "Download", "folder/order.csv", file, file)
        self.addCleanup(dialog.close)
        self.assertEqual(
            (dialog.rule.currentData(), dialog.scope.currentData()), ("skip", "once")
        )
        dialog.scope.setCurrentIndex(2)
        dialog.rule.setCurrentIndex(dialog.rule.findData("keep"))
        self.assertFalse(dialog.scope.isEnabled())
        self.assertEqual(dialog.scope.currentData(), "once")
        self.assertTrue(
            any("order (2).csv" in w.text() for w in dialog.findChildren(QLabel))
        )
        dialog.rule.setCurrentIndex(0)
        self.assertTrue(dialog.scope.isEnabled())
        for source, target in ((folder, file), (file, folder)):
            dialog = ConflictDialog(None, "Upload", "folder", source, target)
            self.addCleanup(dialog.close)
            self.assertEqual(dialog.rule.findData("keep"), -1)
        self.assertEqual(copy_name(".env"), ".env (2)")
        self.assertLessEqual(len(copy_name("é" * 125 + ".txt").encode()), 255)

    def check_direction(self, direction):
        srv = self.enterContext(Loopback())
        store = Store(srv.data)
        self.addCleanup(store.db.close)
        srv.seed(store)
        session = Session(srv.profile, srv.identity, srv.data)
        self.addCleanup(session.close)
        session.connect()
        src, dst, source, target = srv.local, srv.remote, str(srv.local), "/"
        if direction == "Download":
            src, dst, source, target = dst, src, target, source
        (src / "notes.txt").write_bytes(b"new")
        (dst / "notes.txt").write_bytes(b"original")
        (dst / "notes (2).txt").write_bytes(b"earlier copy")
        job = store.add(
            srv.profile["id"],
            direction,
            source,
            target,
            [("notes.txt", "file", 3)],
            "ask",
        )
        rules = ConflictRules(lambda *_: ("keep", "once"))
        batch = Batch(store, session, store.jobs()[0], 1, rules)
        commit = Endpoint.commit
        attempts = []

        def race(endpoint, temp, dest, replace):
            attempts.append((Path(dest).name, replace))
            if len(attempts) == 1:
                (dst / "notes (3).txt").write_bytes(b"appeared during rename")
            return commit(endpoint, temp, dest, replace)

        with patch.object(Endpoint, "commit", race):
            batch.run()
        self.assertEqual(batch.outcome, "Complete", store.errors(job))
        self.assertIsNone(rules.session_rule)
        self.assertEqual(store.jobs()[0]["policy"], "ask")
        self.assertEqual(attempts, [("notes (3).txt", False), ("notes (4).txt", False)])
        self.assertEqual((dst / "notes.txt").read_bytes(), b"original")
        self.assertEqual((dst / "notes (2).txt").read_bytes(), b"earlier copy")
        self.assertEqual(
            (dst / "notes (3).txt").read_bytes(), b"appeared during rename"
        )
        self.assertEqual((dst / "notes (4).txt").read_bytes(), b"new")
        self.assertFalse(list(dst.glob("*.part")))

    def test_download_rename_race(self):
        self.check_direction("Download")

    def test_upload_rename_race(self):
        self.check_direction("Upload")


if __name__ == "__main__":
    logging.getLogger("paramiko.transport").setLevel(logging.CRITICAL)
    unittest.main()
