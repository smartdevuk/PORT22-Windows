"""Transfer settings and user-controlled Windows updates."""

import hashlib
import os
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError

import updates
from PyQt5.QtCore import Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QMessageBox,
    QProgressBar,
    QSpinBox,
    QVBoxLayout,
)
from visual import button, frame, label


def parallel_limit(settings):
    return min(20, max(1, settings.get("parallel", 8)))


class Preferences(QDialog):
    """Keep the update state across visits without blocking the SFTP workspace."""

    progress = pyqtSignal(int)

    def __init__(self, window):
        super().__init__(window, Qt.Dialog | Qt.WindowCloseButtonHint)
        self.owner = window
        self.release = None
        self.setup = None
        self.cancelled = threading.Event()
        self.launched = False
        self.setWindowTitle("Preferences")
        self.setMinimumWidth(486)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        layout.addWidget(label("Transfers", "h2"))
        row = QHBoxLayout()
        row.addWidget(label("Simultaneous files per tab  ·  1–20"))
        row.addStretch()
        self.parallel = QSpinBox()
        self.parallel.setRange(1, 20)
        self.parallel.setAccessibleName("Simultaneous files per tab")
        self.parallel.setMinimumWidth(72)
        row.addWidget(self.parallel)
        layout.addLayout(row)
        layout.addWidget(
            label("Pause and resume to apply a new limit to an active batch.", "muted")
        )
        self.motion = QCheckBox("Animate live graphs and file progress")
        layout.addWidget(self.motion)
        layout.addSpacing(4)

        card = frame()
        panel = QVBoxLayout(card)
        panel.setContentsMargins(16, 14, 16, 16)
        panel.setSpacing(12)
        header = QHBoxLayout()
        header.addWidget(label("Updates", "h2"))
        header.addStretch()
        header.addWidget(label(f"PORT22  /  {updates.VERSION}", "mint"))
        panel.addLayout(header)
        self.status = label(
            "Check GitHub for the latest stable Windows version.", "muted"
        )
        self.status.setWordWrap(True)
        panel.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        self.bar.hide()
        self.progress.connect(self.bar.setValue)
        panel.addWidget(self.bar)
        actions = QHBoxLayout()
        self.check = button("Check for updates", self.start_check, "refresh")
        self.get = button("Download update", self.download, "down", "download")
        self.stop = button("Cancel download", self.cancelled.set)
        self.install = button("Close and install…", self.run_setup, None, "primary")
        self.notes = button("Release notes", self.open_notes)
        for b in (self.check, self.get, self.stop, self.install, self.notes):
            b.setAutoDefault(False)
            actions.addWidget(b)
            b.setVisible(b in (self.check, self.notes))
        actions.addStretch()
        panel.addLayout(actions)
        self.automatic = QCheckBox("Check for updates when PORT22 starts")
        panel.addWidget(self.automatic)
        layout.addWidget(card)

        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)
        self.adjustSize()

    def edit(self):
        settings = self.owner.settings
        self.parallel.setValue(parallel_limit(settings))
        self.motion.setChecked(settings.get("motion", True))
        self.automatic.setChecked(settings.get("check_updates", False))
        if not self.exec_():
            return False
        for key, value in (
            ("parallel", self.parallel.value()),
            ("motion", self.motion.isChecked()),
            ("check_updates", self.automatic.isChecked()),
        ):
            settings[key] = value
            self.owner.store.save("settings", key, value)
        return True

    def open_notes(self):
        link = self.release.url if self.release else updates.RELEASES
        if not QDesktopServices.openUrl(QUrl(link)):
            self.status.setText(f"Open {link} in your browser.")

    def start_check(self):
        if not self.check.isEnabled():
            return
        self.check.setEnabled(False)
        self.status.setText("Checking GitHub…")
        self.owner.background(
            updates.check_for_updates, self.checked, self.check_failed
        )

    def check_failed(self, error):
        self.check.setEnabled(True)
        if isinstance(error, HTTPError) and error.code in (403, 429):
            self.status.setText("GitHub has limited update checks. Try again later.")
        else:
            self.status.setText(
                "Couldn’t check GitHub. Check your connection and try again."
            )

    def checked(self, release):
        self.check.setEnabled(True)
        self.release = release
        self.owner.update_button.setVisible(bool(release))
        if not release:
            self.status.setText("You’re up to date.")
            return
        self.status.setText(f"PORT22 {release.version} is available.")
        if release.installer:
            self.check.hide()
            self.get.setText(
                f"Download update  ·  {release.installer.size / 1048576:.1f} MB"
            )
            self.get.show()
        else:
            self.status.setText(
                f"PORT22 {release.version} is available. See Release notes for downloads."
            )

    def download(self):
        asset = self.release.installer
        self.cancelled.clear()
        self.get.hide()
        self.stop.show()
        self.bar.setValue(0)
        self.bar.show()
        self.status.setText(f"Downloading PORT22 {self.release.version} from GitHub…")

        def fetch():
            directory = Path(tempfile.mkdtemp(prefix="PORT22-"))
            try:
                return updates.download_installer(
                    asset, directory, self.progress.emit, self.cancelled
                )
            except Exception:
                directory.rmdir()
                raise

        self.owner.background(fetch, self.downloaded, self.download_failed)

    def download_failed(self, error):
        self.bar.hide()
        self.stop.hide()
        self.get.show()
        if isinstance(error, InterruptedError):
            self.status.setText("Download cancelled.")
        elif isinstance(error, ValueError):
            self.status.setText(
                "Installer verification failed. Download again or check Release notes."
            )
        else:
            self.status.setText(
                "Download failed. Check your connection and free space, then try again."
            )

    def downloaded(self, path):
        self.setup = path
        self.bar.hide()
        self.stop.hide()
        self.install.show()
        self.status.setText(
            f"PORT22 {self.release.version} is ready. SHA-256 verified."
        )

    def run_setup(self):
        if self.busy():
            return
        message = (
            f"Save preferences, close PORT22 and open the {self.release.version} installer?\n\n"
            "Setup installs for this Windows account and keeps your saved connections. "
            "Windows may show an unknown publisher warning."
        )
        if (
            QMessageBox.question(
                self,
                "Install update",
                message,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        # A batch or connection can start while the confirmation is open.
        if self.busy():
            return
        try:
            with self.setup.open("rb") as stream:
                if (
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    != self.release.installer.sha256
                ):
                    raise ValueError()
            os.startfile(str(self.setup))
        except (OSError, ValueError):
            self.status.setText(
                "Couldn’t verify or open setup. Try downloading it again."
            )
            self.install.hide()
            self.get.show()
            self.discard()
            return
        self.launched = True
        self.accept()

    def busy(self):
        if self.owner.connecting:
            self.status.setText("Finish connecting before installing the update.")
            return True
        if self.owner.has_transfers():
            self.status.setText("Finish or pause active transfers before installing.")
            return True
        return False

    def discard(self):
        self.cancelled.set()
        if self.setup and not self.launched:
            try:
                self.setup.unlink(missing_ok=True)
                self.setup.parent.rmdir()
            except OSError:
                pass
            self.setup = None
