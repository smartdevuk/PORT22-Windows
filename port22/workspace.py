"""Each open server owns its panes, SSH session, transfers and live telemetry."""

import os
import posixpath
import stat
import time
from collections import defaultdict
from contextlib import nullcontext

from conflicts import ConflictRules
from connection import describe
from dialogs import ConflictDialog, PermissionDialog
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QInputDialog,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QVBoxLayout,
    QWidget,
)
from telemetry import FileLanes, Monitor, Throughput
from transfer import Batch, Endpoint, kind, safe_name, windows_name
from visual import button, frame, label
from widgets import Pane, compare_entries, download_dir, fmt


class Grip(QSplitterHandle):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#c2a6ff" if self.underMouse() else "#605271"))
        horizontal = self.orientation() == Qt.Horizontal
        w, h = (3, 36) if horizontal else (36, 3)
        painter.drawRoundedRect(
            (self.width() - w) // 2, (self.height() - h) // 2, w, h, 1.5, 1.5
        )

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.splitter().reset_layout()
        else:
            super().mouseDoubleClickEvent(event)


class Divider(QSplitter):
    """Store the user's proportions, never temporary sizes caused by hiding a panel."""

    def __init__(self, owner, key, orientation, widgets, defaults):
        super().__init__(orientation)
        self.owner = owner
        self.key = "layout:" + key
        self.defaults = defaults
        self.setChildrenCollapsible(False)
        self.setHandleWidth(12)
        for widget in widgets:
            self.addWidget(widget)
        self.restore_layout()
        self.splitterMoved.connect(self.save_layout)

    def createHandle(self):
        grip = Grip(self.orientation(), self)
        grip.setToolTip("Drag to resize · Double-click to reset")
        return grip

    def save_layout(self):
        sizes = self.sizes()
        if all(sizes):
            self.owner.settings[self.key] = sizes
            self.owner.store.save("settings", self.key, sizes)

    def restore_layout(self):
        self.setSizes(self.owner.settings.get(self.key, self.defaults))

    def reset_layout(self):
        self.setSizes(self.defaults)
        self.save_layout()


class Workspace(QWidget):
    def __init__(self, owner, session, home, name):
        super().__init__()
        self.setObjectName("page")
        self.owner = owner
        self.settings, self.store = owner.settings, owner.store
        self.name = name
        self.session = session
        self.remote_home = home
        self.profile = session.profile
        self.conflicts = ConflictRules(self.ask_conflict)
        self.batch = None
        self.monitor_job = None
        self.series = Throughput()
        self.activity = {}
        self.scanning = None
        self.outcome = ""
        self.direction = ""
        self.summary = ""
        self.build()

    def build(self):
        wl = QVBoxLayout(self)
        wl.setContentsMargins(22, 10, 22, 14)
        wl.setSpacing(9)
        top = QHBoxLayout()
        p = self.profile
        self.address_hint = label(
            f"●  SFTP    /    {p['user']}@{p['host']}   ·   {p['port']}", "mint"
        )
        self.address_hint.setToolTip(self.address_hint.text())
        self.address_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.address_hint, 1)
        self.compare = button("Differences", self.compare_folders, "compare")
        self.compare.setCheckable(True)
        self.compare.setToolTip(
            "Compare this level by name, type, file size and modified time. No files will be copied."
        )
        top.addWidget(self.compare)
        self.dotfiles = QCheckBox("Hidden files")
        self.dotfiles.setChecked(self.settings.get("hidden", False))
        self.dotfiles.toggled.connect(self.toggle_hidden)
        top.addWidget(self.dotfiles)
        self.duplicate = button("Same server", lambda: self.owner.connect_to(p), "plus")
        self.duplicate.setToolTip("Open another connection to this server in a new tab")
        top.addWidget(self.duplicate)
        wl.addLayout(top)
        self.local = Pane(True)
        self.remote = Pane(False)
        for pane in (self.local, self.remote):
            pane.goto.connect(lambda path, p=pane: self.browse(p, path))
            pane.send.connect(lambda p=pane: self.enqueue(p))
            pane.selection.connect(self.selection)
            pane.permissions.connect(lambda p=pane: self.permissions(p))
            pane.new_folder.connect(lambda p=pane: self.change_name(p, False))
            pane.rename.connect(lambda p=pane: self.change_name(p, True))
        self.local.table.dropped.connect(lambda _: self.enqueue(self.remote))
        self.remote.table.dropped.connect(lambda _: self.enqueue(self.local))
        self.remote.table.explorer_drop.connect(self.explorer_upload)
        self.panes = Divider(
            self.owner, "panes", Qt.Horizontal, [self.local, self.remote], [500, 500]
        )
        self.work_monitor = Monitor(self.series)
        self.work_lanes = FileLanes()
        self.instruments = Divider(
            self.owner,
            "instruments",
            Qt.Horizontal,
            [self.work_monitor, self.work_lanes],
            [380, 620],
        )
        self.split = Divider(
            self.owner,
            "workspace",
            Qt.Vertical,
            [self.panes, self.instruments],
            [360, 246],
        )
        self.instruments.hide()
        wl.addWidget(self.split, 1)
        strip = frame()
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(12, 8, 10, 8)
        self.work_note = label("", "muted")
        self.work_note.setWordWrap(True)
        strip_layout.addWidget(self.work_note, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedSize(126, 6)
        self.progress.hide()
        strip_layout.addWidget(self.progress)
        self.pause_button = button("Pause", self.pause_current)
        self.pause_button.hide()
        strip_layout.addWidget(self.pause_button)
        self.details = button("Activity", self.toggle_details)
        self.details.setCheckable(True)
        self.details.setChecked(True)
        self.details.hide()
        strip_layout.addWidget(self.details)
        strip_layout.addWidget(
            button("Transfers", lambda: self.owner.show_transfers(self), "queue")
        )
        wl.addWidget(strip)

    def toggle_details(self):
        self.instruments.setVisible(self.details.isChecked())
        if self.details.isChecked():
            self.split.restore_layout()

    def start(self):
        p = self.profile
        self.work_note.setText(
            "Unfinished transfers saved. Open Transfers to resume."
            if self.owner.unfinished(p)
            and not any(
                ws is not self and ws.profile["id"] == p["id"]
                for ws in self.owner.workspaces
            )
            else "Drag between panes or drop files from Explorer on the remote side."
        )
        remembered = self.settings.get("last_local:" + p["id"])
        self.browse(self.local, remembered or download_dir())
        self.browse(
            self.remote,
            p["remote"]
            or self.settings.get("last_remote:" + p["id"])
            or self.remote_home,
        )
        self.local.table.setFocus()

    def background(self, fn, ok, fail=None):
        # A different tab may be visible by the time an operation completes.
        self.owner.background(
            fn,
            lambda result: ok(result) if self.session else None,
            lambda error: (fail or self.alert)(error) if self.session else None,
        )

    def alert(self, error):
        self.owner.alert(
            f"{self.name}  ·  {describe(error) if isinstance(error, BaseException) else error}"
        )

    def add_job(self, profile, direction, source, target, items, policy):
        job = self.store.add(profile, direction, source, target, items, policy)
        self.owner.owners[job] = self

    def browse(self, p, path):
        if not self.session:
            return
        s = self.session
        p.seq += 1
        seq = p.seq
        previous = p.path
        p.busy = True
        p.note.setText("Reading folder…")
        self.selection()

        def read():
            if p.local:
                target = os.path.realpath(
                    os.path.join(previous or download_dir(), os.path.expanduser(path))
                )
                rows = list(Endpoint().list(target))
            else:
                with s.channel() as ch:
                    target = ch.normalize(
                        self.remote_home
                        if path == "."
                        else posixpath.join(previous or self.remote_home, path)
                    )
                    rows = list(Endpoint(ch).list(target))
            rows.sort(key=lambda r: (r[1] != "folder", r[0].casefold(), r[0]))
            return target, rows

        def current():
            return self.session is s and seq == p.seq

        def ok(result):
            if current():
                p.busy = False
                p.path, p.all = result
                p.address.setText(p.path)
                p.hidden = self.dotfiles.isChecked()
                if previous and previous != p.path:
                    p.clear_filter()
                if self.compare.isChecked():
                    self.compare_folders()
                else:
                    p.render()
                self.selection()
                setting = ("last_local:" if p.local else "last_remote:") + s.profile[
                    "id"
                ]
                self.settings[setting] = p.path
                self.store.save("settings", setting, p.path)

        def fail(e):
            if current():
                p.busy = False
                p.address.setText(p.path)
                self.selection()
                p.note.setText("Could not open folder")
                if not previous and not p.local and path != self.remote_home:
                    self.browse(p, self.remote_home)
                    self.work_note.setText(
                        "Saved folder unavailable. Opened the server home folder."
                    )
                    return
                if not previous and p.local and path != download_dir():
                    self.browse(p, download_dir())
                    self.work_note.setText(
                        "Saved folder unavailable. Opened the default local folder."
                    )
                    return
                self.alert(e)

        self.background(read, ok, fail)

    def compare_folders(self):
        for p, other in ((self.local, self.remote), (self.remote, self.local)):
            p.model.differences = (
                compare_entries(p.all, other.all, p.local)
                if self.compare.isChecked()
                else None
            )
            p.render()
        self.selection()

    def change_name(self, pane, rename):
        session, root, seq = self.session, pane.path, pane.seq
        if not session or not root or pane.busy or pane.address.text() != root:
            return
        chosen = pane.chosen()
        if rename and (len(chosen) != 1 or chosen[0][1] not in ("file", "folder")):
            return
        old = chosen[0][0] if rename else ""
        name, ok = QInputDialog.getText(
            self,
            "Rename" if rename else "New folder",
            "New name" if rename else "Folder name",
            text=old,
        )
        if not ok or session is not self.session or seq != pane.seq or name == old:
            return

        def edit():
            (windows_name if pane.local else safe_name)(name)
            target = pane.paths.join(root, name)
            with nullcontext(None) if pane.local else session.channel() as ch:
                if rename:
                    source = pane.paths.join(root, old)
                    if Endpoint(ch).existing(target):
                        raise FileExistsError("That name is already in use.")
                    (os.rename if pane.local else ch.rename)(source, target)
                else:
                    (os.mkdir if pane.local else ch.mkdir)(target)

        def refresh(_):
            if session is self.session and seq == pane.seq:
                self.browse(pane, root)

        self.background(edit, refresh)

    def explorer_upload(self, paths):
        session, remote = self.session, self.remote.path
        if (
            not session
            or self.remote.busy
            or not remote
            or not paths
            or self.remote.address.text() != remote
        ):
            return

        def collect():
            groups = defaultdict(list)
            for path in dict.fromkeys(paths):
                root, name = os.path.split(path)
                if not name or not os.path.isabs(path):
                    raise ValueError("Drop files or folders, not entire drives.")
                info = os.lstat(path)
                if kind(info) not in ("folder", "file"):
                    raise ValueError(
                        f"Links and special files are unsupported. Check {name}."
                    )
                groups[os.path.realpath(root)].append((name, kind(info), info.st_size))
            return groups

        def send(groups):
            if session is not self.session:
                return
            for folder, items in groups.items():
                self.add_job(
                    session.profile["id"], "Upload", folder, remote, items, "ask"
                )
            self.owner.tick()

        self.background(collect, send)

    def pause_current(self):
        if self.batch and self.batch.session is self.session:
            self.batch.pause()
            self.pause_button.setEnabled(False)

    def toggle_hidden(self, on):
        self.settings["hidden"] = on
        self.store.save("settings", "hidden", on)
        for p in (self.local, self.remote):
            p.hidden = on
            p.render()

    def selection(self):
        if not hasattr(self, "remote"):
            return
        ready = bool(
            self.session
            and self.local.path
            and self.remote.path
            and not self.local.busy
            and not self.remote.busy
            and self.local.address.text() == self.local.path
            and self.remote.address.text() == self.remote.path
        )
        self.compare.setEnabled(ready)
        self.remote.table.accepts_files = bool(
            self.session
            and self.remote.path
            and not self.remote.busy
            and self.remote.address.text() == self.remote.path
        )
        for p in (self.local, self.remote):
            p.summary()
            p.transfer.setEnabled(ready and bool(p.chosen()))

    def enqueue(self, p):
        if not self.session or not p.transfer.isEnabled():
            return
        entries = p.chosen()
        if not entries or not self.local.path or not self.remote.path:
            return
        dest = self.remote if p.local else self.local
        direction = "Upload" if p.local else "Download"
        self.add_job(
            self.session.profile["id"],
            direction,
            p.path,
            dest.path,
            entries,
            "ask",
        )
        self.work_note.setText(f"{direction} queued. Open Transfers to see progress.")
        self.owner.tick()

    def ask_conflict(self, batch, path, source, target):
        def prompt():
            if (
                self.owner.closing
                or self.session is not batch.session
                or batch.stop.is_set()
            ):
                return None
            dlg = ConflictDialog(
                self.owner, batch.job["direction"], path, source, target
            )
            dlg.setWindowTitle(f"{self.name} · {dlg.windowTitle()}")
            dlg.layout().insertWidget(0, label(f"To  {batch.job['dst']}", "micro"))
            guard = QTimer(dlg)
            guard.timeout.connect(
                lambda: (
                    dlg.reject() if batch.stop.is_set() or self.owner.closing else None
                )
            )
            guard.start(200)
            choice = dlg.choice()
            guard.stop()
            dlg.deleteLater()
            return choice

        # Only one connection may present a conflict decision at a time.
        with self.owner.conflict_prompt:
            return self.owner.bridge.request(prompt)

    def permissions(self, pane):
        entries = pane.chosen()
        session, folder, sequence = self.session, pane.path, pane.seq
        if not session or pane.local or not entries or pane.busy:
            return
        paths = [(posixpath.join(folder, name), typ) for name, typ, _ in entries]

        def inspect(path, typ, endpoint):
            mode = endpoint.stat(path).st_mode
            if not (
                (typ == "folder" and stat.S_ISDIR(mode))
                or (typ == "file" and stat.S_ISREG(mode))
            ):
                raise ValueError(f"Item changed type: {path}")
            return mode

        def read():
            with session.channel() as ch:
                endpoint = Endpoint(ch)
                return [inspect(path, typ, endpoint) for path, typ in paths]

        def edit(modes):
            if self.session is not session or pane.seq != sequence:
                return
            title = (
                entries[0][0]
                if len(entries) == 1
                else f"{len(entries):,} selected items"
            )
            dlg = PermissionDialog(self, title, modes)
            if not dlg.exec_() or self.session is not session:
                return
            mode = int(dlg.mode.text(), 8)

            def apply():
                with session.channel() as ch:
                    endpoint = Endpoint(ch)
                    for i, (path, typ) in enumerate(paths):
                        try:
                            inspect(path, typ, endpoint)
                            ch.chmod(path, mode)
                        except Exception as error:
                            raise ValueError(
                                f"Updated {i} of {len(paths)} items. {path}: {describe(error)}"
                            ) from error

            def complete(_):
                if self.session is session and pane.seq == sequence:
                    pane.note.setText(f"Permissions set to {mode:03o} · {title}")

            self.background(apply, complete)

        self.background(read, edit)

    def advance(self, nextjob, limit):
        if self.batch and not self.batch.thread.is_alive():
            self.finish_batch()
        if not self.batch and nextjob:
            self.batch = Batch(self.store, self.session, nextjob, limit, self.conflicts)
            self.direction = nextjob["direction"]
            self.outcome = ""
            self.monitor_job = nextjob["id"]
            self.work_lanes.set_files({}, time.monotonic(), False)
            self.series.reset(time.monotonic())
            self.pause_button.setEnabled(True)
            self.pause_button.show()
            if self.details.isHidden():
                self.details.show()
                self.toggle_details()
            self.batch.thread.start()
        if self.batch:
            now = time.monotonic()
            active, total = self.batch.snapshot()
            self.series.sample(now, total, active)
            self.activity = self.batch.activity()
            self.scanning = self.batch.scanning_folder()
            self.display(self.work_monitor, self.work_lanes)
            self.progress.setVisible(self.owner.width() > 1100)
            self.summary = progress_text(self.store, self.batch.job, active, self)
            if self.batch.channel_limit < self.batch.limit:
                self.summary += f"   ·   {self.batch.channel_limit} SFTP channels"
            self.work_note.setText(self.summary)

    def display(self, monitor, lanes):
        monitor.series = self.series
        motion = self.settings.get("motion", True)
        monitor.display(self.direction, self.outcome, motion)
        lanes.set_files(
            self.activity,
            time.monotonic(),
            motion and bool(self.batch),
            scanning=self.scanning,
        )

    def finish_batch(self):
        finished = self.batch
        self.batch = None
        self.pause_button.hide()
        self.progress.hide()
        _, total = finished.snapshot()
        self.series.sample(finished.finished_at, total, {}, finished=True)
        self.activity = finished.activity()
        self.scanning = None
        self.outcome = finished.outcome or "Stopped"
        self.display(self.work_monitor, self.work_lanes)
        pane = self.local if finished.job["direction"] == "Download" else self.remote
        if (
            pane.path == finished.job["dst"]
            and not pane.busy
            and pane.address.text() == pane.path
        ):
            self.browse(pane, pane.path)
        self.summary = progress_text(self.store, finished.job, {})
        self.work_note.setText(self.outcome + "   ·   " + self.summary)

    def clear_monitor(self):
        self.monitor_job = None
        self.instruments.hide()
        self.details.hide()
        self.activity = {}
        self.work_note.setText("Ready to transfer files.")


def progress_text(store, job, active, workspace=None):
    counts = store.progress(job["id"], active)
    text = (
        f"{counts['copied']:,}/{counts['files']:,} files   ·   "
        f"{fmt(counts['transferred'])} / {fmt(counts['size'])}"
    )
    if counts["discovering"]:
        text += (
            "   ·   Scanning and transferring…"
            if active
            else "   ·   Scanning folders…"
        )
    if counts["skipped"]:
        text += f"   ·   {counts['skipped']:,} skipped"
    if counts["failed"]:
        text += f"   ·   {counts['failed']:,} failed"
    if workspace:
        size = counts["size"]
        workspace.progress.setValue(
            int(1000 * counts["transferred"] / size) if size else 0
        )
        remaining = size - counts["transferred"]
        if size and not counts["discovering"]:
            text = f"{int(100 * counts['transferred'] / size)}%   ·   " + text
        if not counts["discovering"] and remaining > 0 and workspace.series.rate > 0:
            seconds = round(remaining / workspace.series.rate)
            if seconds >= 2:
                estimate = (
                    f"{seconds}s"
                    if seconds < 60
                    else f"{seconds // 60}m {seconds % 60:02d}s"
                )
                text += f"   ·   ~{estimate} left"
    return text
