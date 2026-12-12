"""Transfer decisions and queue controls for the two-pane workspace."""

import stat
import time

from conflicts import POLICIES, can_keep_both, copy_name
from PyQt5.QtCore import QRegularExpression, Qt, QTimer
from PyQt5.QtGui import QRegularExpressionValidator
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)
from visual import button, label
from widgets import fmt


class ConflictDialog(QDialog):
    def __init__(self, parent, direction, path, source, target):
        super().__init__(parent)
        self.setWindowTitle(f"{direction} · File already exists")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        title = label(path, "h2")
        title.setWordWrap(True)
        layout.addWidget(title)
        form = QFormLayout()
        for caption, info in zip(("Source", "Destination"), (source, target)):
            try:
                modified = (
                    time.strftime("%d %b %Y  %H:%M:%S", time.localtime(info.st_mtime))
                    if info.st_mtime is not None
                    else "Unknown time"
                )
            except (ValueError, OSError, OverflowError):
                modified = "Unknown time"
            name = "Folder" if stat.S_ISDIR(info.st_mode) else fmt(info.st_size or 0)
            details = label(f"{name}   ·   {modified}")
            if stat.S_ISREG(info.st_mode):
                details.setToolTip(f"{info.st_size:,} bytes")
            form.addRow(caption, details)
        self.rule = QComboBox()
        for key, text in POLICIES.items():
            self.rule.addItem(text, key)
        suggestion = None
        if can_keep_both(source, target):
            try:
                suggestion = copy_name(path)
            except ValueError:
                pass
            else:
                self.rule.insertItem(1, "Keep both", "keep")
        form.addRow("When names match", self.rule)
        self.scope = QComboBox()
        for text, key in (
            ("Just this file", "once"),
            ("This transfer", "transfer"),
            ("This connection session", "session"),
        ):
            self.scope.addItem(text, key)
        self.scope.setCurrentIndex(0)
        form.addRow("Apply to", self.scope)
        layout.addLayout(form)
        if suggestion:
            preview = label(
                f"Suggested name   {suggestion}\nThe number increases if that name is taken.",
                "muted",
            )
            preview.setTextFormat(Qt.PlainText)
            preview.setWordWrap(True)
            preview.hide()
            layout.addWidget(preview)

            def update_scope():
                keep = self.rule.currentData() == "keep"
                if keep:
                    self.scope.setCurrentIndex(0)
                self.scope.setEnabled(not keep)
                preview.setVisible(keep)

            self.rule.currentIndexChanged.connect(update_scope)
        box = QDialogButtonBox()
        box.addButton("Pause transfer", QDialogButtonBox.RejectRole)
        box.addButton("Apply", QDialogButtonBox.AcceptRole).setDefault(True)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def choice(self):
        if self.exec_():
            return self.rule.currentData(), self.scope.currentData()


class PermissionDialog(QDialog):
    def __init__(self, parent, title, modes):
        super().__init__(parent)
        self.setWindowTitle("Permissions")
        self.setMinimumWidth(365)
        layout = QVBoxLayout(self)
        heading = label(title, "h2")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        form = QFormLayout()
        self.mode = QLineEdit()
        self.mode.setPlaceholderText("Mixed permissions")
        self.mode.setValidator(
            QRegularExpressionValidator(QRegularExpression("[0-7]{3,4}"), self)
        )
        form.addRow("Octal permissions", self.mode)
        layout.addLayout(form)
        preview = label("", "micro")
        layout.addWidget(preview)
        if len(modes) > 1 or any(stat.S_ISDIR(m) for m in modes):
            layout.addWidget(label("Applies to selected items only.", "muted"))
        box = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        apply = box.button(QDialogButtonBox.Apply)
        apply.clicked.connect(self.accept)
        box.rejected.connect(self.reject)

        def changed(value):
            valid = self.mode.hasAcceptableInput()
            apply.setEnabled(valid)
            preview.setText(
                stat.filemode(int(value, 8))[1:]
                if valid
                else "Enter a mode such as 644 or 755."
            )

        self.mode.textChanged.connect(changed)
        unique = {stat.S_IMODE(m) for m in modes}
        self.mode.setText(format(unique.pop(), "03o") if len(unique) == 1 else "")
        changed(self.mode.text())
        layout.addWidget(box)
        self.mode.selectAll()


class QueueDialog(QDialog):
    PAGE = 150

    def __init__(self, parent, store, job):
        super().__init__(parent)
        self.store, self.job = store, job
        self.offset = 0
        self.signature = None
        self.setWindowTitle("Transfer queue")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(620, 430)
        layout = QVBoxLayout(self)
        layout.addWidget(label(job["title"], "h2"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a queued path…")
        self.search.textChanged.connect(self.search_changed)
        layout.addWidget(self.search)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Queued path", "Type"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)
        self.note = label("", "micro")
        layout.addWidget(self.note)
        self.feedback = label("", "muted")
        self.feedback.hide()
        layout.addWidget(self.feedback)
        row = QHBoxLayout()
        self.prev = button("Previous", lambda: self.page(-1))
        self.next = button("Next", lambda: self.page(1))
        self.remove = button("Remove selected", self.remove_selected)
        for b in (self.prev, self.next):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(self.remove)
        row.addWidget(button("Close", self.accept))
        layout.addLayout(row)
        self.table.itemSelectionChanged.connect(
            lambda: self.remove.setEnabled(bool(self.selected()))
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(self.timer.stop)
        self.timer.start(700)
        self.refresh()

    def selected(self):
        return [
            self.table.item(i.row(), 0).data(Qt.UserRole)
            for i in self.table.selectionModel().selectedRows()
        ]

    def search_changed(self):
        self.offset = 0
        self.refresh()

    def page(self, step):
        self.offset = max(0, self.offset + step * self.PAGE)
        self.refresh()

    def refresh(self):
        rows = self.store.queued_entries(
            self.job["id"], self.search.text(), self.PAGE + 1, self.offset
        )
        if not rows and self.offset:
            self.offset = 0
            return self.refresh()
        self.prev.setEnabled(self.offset > 0)
        self.next.setEnabled(len(rows) > self.PAGE)
        rows = rows[: self.PAGE]
        signature = [r["id"] for r in rows]
        if signature != self.signature:
            selected = set(self.selected())
            scroll = self.table.verticalScrollBar().value()
            self.table.clearSelection()
            self.table.setRowCount(0)
            self.table.setRowCount(len(rows))
            for i, entry in enumerate(rows):
                name = QTableWidgetItem(entry["rel"])
                name.setData(Qt.UserRole, entry["id"])
                name.setToolTip(entry["rel"])
                self.table.setItem(i, 0, name)
                self.table.setItem(i, 1, QTableWidgetItem(entry["kind"].capitalize()))
                if entry["id"] in selected:
                    name.setSelected(True)
                    self.table.item(i, 1).setSelected(True)
            self.table.verticalScrollBar().setValue(scroll)
            self.signature = signature
        self.remove.setEnabled(bool(self.selected()))
        self.note.setText(
            f"Items {self.offset + 1}–{self.offset + len(rows)} · Active files finish normally."
            if rows
            else ("No matching paths." if self.search.text() else "No items waiting.")
        )

    def remove_selected(self):
        removed, folders = self.store.remove_entries(self.job["id"], self.selected())
        message = f"Removed {removed:,} queued items."
        if folders:
            message += " Remaining contents of selected folders are excluded."
        elif not removed:
            message = "The selected files have already started."
        self.feedback.setText(message)
        self.feedback.show()
        self.refresh()


class TransferDetails(QDialog):
    """Inspect one batch without loading the entire discovered tree into Qt."""

    PAGE = 80
    FILTERS = {
        "Active": "working",
        "All": "",
        "Waiting": "ready",
        "Completed": "done",
        "Failed": "failed",
        "Skipped": "skipped",
        "Removed": "removed",
    }

    def __init__(self, parent, store, job, name, policy, activity):
        super().__init__(parent)
        self.store, self.job, self.activity = store, job, activity
        self.status = job["status"]
        self.offset = 0
        self.ids = []
        self.setWindowTitle("Transfer details")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setSizeGripEnabled(True)
        self.resize(760, 458)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(self.line(f"{job['direction']}   ·   {name}", "h2"), 1)
        self.badge = label("", "mint")
        top.addWidget(self.badge)
        layout.addLayout(top)
        for caption, value in (
            ("From", job["src"]),
            ("To", job["dst"]),
            ("Existing files", policy),
        ):
            row = QHBoxLayout()
            key = label(caption, "muted")
            key.setFixedWidth(90)
            row.addWidget(key)
            row.addWidget(self.line(value, "micro"), 1)
            layout.addLayout(row)

        self.filter = QComboBox()
        self.filter.addItems(self.FILTERS.keys())
        self.filter.setAccessibleName("Transfer state")
        self.filter.setMinimumWidth(126)
        self.filter.setCurrentText(
            "Active"
            if self.status == "Running"
            else "Failed"
            if self.status == "Needs attention"
            else "All"
        )
        self.search = QLineEdit()
        self.search.setPlaceholderText("Find a file or folder…")
        self.search.setClearButtonEnabled(True)
        filters = QHBoxLayout()
        filters.addWidget(self.filter)
        filters.addWidget(self.search, 1)
        layout.addLayout(filters)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Path", "Type", "State", "Progress", "Error"]
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setTextElideMode(Qt.ElideLeft)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        for col, width in enumerate((66, 91, 201, 165), 1):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        self.error = self.line("", "warning")
        self.error.hide()
        layout.addWidget(self.error)
        self.table.itemSelectionChanged.connect(self.show_error)
        footer = QHBoxLayout()
        self.prev = button("Previous", lambda: self.page(-1))
        self.next = button("Next", lambda: self.page(1))
        self.note = label("", "muted")
        for control in (self.prev, self.next, self.note):
            footer.addWidget(control)
        footer.addStretch()
        footer.addWidget(button("Close", self.accept))
        layout.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.reset_page)
        self.search.textChanged.connect(lambda: self.search_timer.start(180))
        self.filter.currentIndexChanged.connect(self.reset_page)
        self.finished.connect(self.timer.stop)
        self.finished.connect(self.search_timer.stop)
        self.refresh()

    @staticmethod
    def tooltip(text):
        from html import escape

        return f"<qt>{escape(text)}</qt>"

    def line(self, text, style):
        from PyQt5.QtWidgets import QSizePolicy

        item = label(text, style)
        item.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        item.setTextInteractionFlags(Qt.TextSelectableByMouse)
        item.setToolTip(self.tooltip(text))
        return item

    def reset_page(self):
        self.offset = 0
        self.refresh()

    def page(self, step):
        self.offset = max(0, self.offset + step * self.PAGE)
        self.refresh()

    def refresh(self):
        if self.search_timer.isActive():
            return
        jobs = self.store.rows("SELECT status FROM jobs WHERE id=?", (self.job["id"],))
        if not jobs:
            self.reject()
            return
        status = jobs[0]["status"]
        if (
            self.status == "Running"
            and status != "Running"
            and self.filter.currentText() == "Active"
        ):
            self.filter.blockSignals(True)
            self.filter.setCurrentText(
                "Failed" if status == "Needs attention" else "All"
            )
            self.filter.blockSignals(False)
            self.offset = 0
        self.status = status
        self.badge.setText(status)
        state = self.FILTERS[self.filter.currentText()]
        args = [self.job["id"]]
        sql = "SELECT id,rel,kind,state,size,error FROM entries WHERE job=?"
        if state:
            sql += " AND state=?"
            args.append(state)
        if self.search.text():
            sql += " AND instr(lower(rel),lower(?))>0"
            args.append(self.search.text())
        # Each ordering matches an existing index. One lookahead replaces COUNT(*).
        sql += " ORDER BY id" if state else " ORDER BY rel"
        rows = self.store.rows(
            sql + " LIMIT ? OFFSET ?", (*args, self.PAGE + 1, self.offset)
        )
        if not rows and self.offset:
            self.reset_page()
            return
        self.prev.setEnabled(self.offset > 0)
        self.next.setEnabled(len(rows) > self.PAGE)
        rows = rows[: self.PAGE]
        self.note.setText(
            f"Items {self.offset + 1:,}–{self.offset + len(rows):,}"
            if rows
            else "No matching paths"
        )
        self.render(rows, self.activity() if status == "Running" else {})
        if status in ("Running", "Queued"):
            self.timer.start(600 if state == "working" else 1800)
        else:
            self.timer.stop()

    def render(self, rows, activity):
        ids = [entry["id"] for entry in rows]
        if ids != self.ids:
            self.table.clearSelection()
            self.table.setRowCount(len(rows))
            self.ids = ids
        self.table.setColumnHidden(4, not any(r["error"] for r in rows))
        for i, entry in enumerate(rows):
            kind, state, size = entry["kind"], entry["state"], entry["size"]
            status = {"ready": "Waiting", "done": "Completed"}.get(
                state, state.capitalize()
            )
            amount = fmt(size) if kind == "file" else "—"
            if kind == "folder":
                status = {"working": "Scanning", "done": "Scanned"}.get(state, status)
            elif kind == "file" and state == "working":
                status = "Copying"
                live = activity.get(entry["id"])
                if live:
                    _, offset, total, phase = live
                    percent = int(offset * 100 / total) if total else 0
                    amount = f"{percent}%  ·  {fmt(offset)} / {fmt(total)}"
                    if phase == "retry":
                        status = "Retrying"
            elif kind == "file" and state == "done":
                amount = "100%  ·  " + amount
            for col, text in enumerate(
                (entry["rel"], kind.capitalize(), status, amount, entry["error"])
            ):
                cell = self.table.item(i, col)
                if cell is None:
                    cell = QTableWidgetItem()
                    self.table.setItem(i, col, cell)
                if cell.text() != text:
                    cell.setText(text)
                    cell.setToolTip(self.tooltip(text))
        self.show_error()

    def show_error(self):
        selected = self.table.selectedItems()
        text = selected[4].text() if len(selected) == 5 else ""
        self.error.setText(text)
        self.error.setToolTip(self.tooltip(text))
        self.error.setVisible(bool(text))
