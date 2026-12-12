"""Live file activity stays readable across history updates and pane resizes."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QHelpEvent
from PyQt5.QtWidgets import QApplication, QToolTip

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "port22"))
from telemetry import FileLanes, Monitor, Throughput


class ActivityView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["port22"])

    def setUp(self):
        self.lanes = FileLanes()
        self.lanes.setAttribute(Qt.WA_DontShowOnScreen)
        self.addCleanup(self.lanes.close)

    def test_working_files_follow_recent_history(self):
        lanes = self.lanes
        files = {0: ("photos/trip/movie.mkv", 1024, 4096, "working")}
        files.update({i: (f"previews/{i}.png", 10, 10, "done") for i in range(1, 200)})
        lanes.set_files(files, 10, False)
        self.assertEqual(lanes.working, 1)
        self.assertEqual(lanes.visible_keys(), [197, 198, 199, 0])
        self.assertIn("photos/trip/movie.mkv", lanes.accessibleDescription())
        self.assertIn("1.0 KiB / 4.0 KiB", lanes.accessibleDescription())
        self.assertIn("25%", lanes.accessibleDescription())
        lanes.resize(305, 100)
        self.assertEqual(lanes.visible_keys(), [198, 199, 0])
        lanes.resize(800, 246)
        self.assertEqual(lanes.scroll.pageStep(), 8)
        self.assertEqual(lanes.visible_keys()[-1], 0)
        lanes.scroll.setValue(20)
        anchor = lanes.visible_keys()[0]
        del files[1]
        files[200] = ("icons/header.png", 10, 12, "working")
        lanes.set_files(files, 11, False)
        self.assertEqual(lanes.visible_keys()[0], anchor)
        lanes.scroll.setValue(lanes.scroll.maximum())
        self.assertEqual(lanes.visible_keys()[-2:], [0, 200])

    def test_scanning_and_escaped_tooltip(self):
        lanes = self.lanes
        folder = "Sites/Public/Images/2026/12"
        lanes.set_files({}, 10, False, scanning=folder)
        self.assertIn(folder, lanes.accessibleDescription())
        lanes.set_files({1: (folder + "/<b> & 5.png", 12, 30, "working")}, 11, False)
        pos = QPoint(25, 38)
        with patch.object(QToolTip, "showText") as tooltip:
            self.app.sendEvent(lanes, QHelpEvent(QEvent.ToolTip, pos, pos))
            text = tooltip.call_args.args[1]
        self.assertIn(folder + "/&lt;b&gt; &amp; 5.png", text)
        self.assertIn("12 B / 30 B", text)
        self.assertIn("40%", text)

    def test_monitor_resizes_and_uses_actual_elapsed_time(self):
        series = Throughput()
        series.reset(10)
        series.sample(3671, 123456, {})
        monitor = Monitor(series)
        self.addCleanup(monitor.close)
        monitor.setAttribute(Qt.WA_DontShowOnScreen)
        monitor.display("Upload", "", False)
        self.assertIn("01:01:01", monitor.accessibleDescription())
        for w, h in ((305, 100), (520, 169), (950, 280)):
            monitor.resize(w, h)
            self.assertEqual((monitor.width(), monitor.height()), (w, h))
            self.assertFalse(monitor.grab().isNull())
        self.assertFalse(monitor.timer.isActive())
