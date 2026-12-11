import os
import posixpath
import time
from pathlib import Path

from PyQt5.QtCore import (
    QAbstractTableModel,
    QMimeData,
    QModelIndex,
    QStandardPaths,
    Qt,
    QUrl,
    pyqtSignal,
)
from PyQt5.QtGui import QColor, QDesktopServices, QDrag, QPainter, QPalette
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QShortcut,
    QSpinBox,
    QStyle,
    QStyleOptionFrame,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from visual import LILAC, MINT, button, frame, icon, label


def fmt(size):
    if size < 1024:
        return f"{size} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        size /= 1024
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"


def download_dir():
    folder = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    paths = [Path(folder) if folder else Path.home() / "Downloads", Path.home()]
    return str(next((p for p in paths if p.is_dir()), Path.home()))


class ProfileDialog(QDialog):
    def __init__(self, parent, profile=None):
        super().__init__(parent)
        self.setWindowTitle("Saved connection")
        self.setMinimumWidth(472)
        self.profile = profile or {}
        top = QVBoxLayout(self)
        top.setContentsMargins(24, 22, 24, 22)
        top.setSpacing(14)
        top.addWidget(label("Edit connection" if profile else "New connection", "h1"))
        form = QFormLayout()
        form.setVerticalSpacing(12)
        self.fields = {}
        for k, title, hint in (
            ("name", "Name", "e.g. Production server"),
            ("host", "Host", "IP address or hostname"),
            ("user", "Username", "e.g. deploy"),
        ):
            field = QLineEdit(self.profile.get(k, ""))
            field.setPlaceholderText(hint)
            form.addRow(title, field)
            self.fields[k] = field
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(self.profile.get("port", 22))
        form.addRow("Port", self.port)
        self.auth = QComboBox()
        self.auth.addItem("SSH private key", "key")
        self.auth.addItem("Password · ask when connecting", "password")
        self.auth.addItem("SSH agent · Pageant or OpenSSH", "agent")
        form.addRow("Sign in with", self.auth)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.key = QLineEdit(self.profile.get("key", ""))
        self.key.setPlaceholderText("OpenSSH or PEM file")
        row.addWidget(self.key, 1)
        browse = button("Browse…", self.pick)
        row.addWidget(browse)
        form.addRow("Private key", row)
        self.remote = QLineEdit(self.profile.get("remote", ""))
        self.remote.setPlaceholderText("Server home directory")
        form.addRow("Remote folder", self.remote)
        top.addLayout(form)
        tip = label("", "muted")
        tip.setWordWrap(True)
        top.addWidget(tip)
        self.error = label("", "warning")
        self.error.setWordWrap(True)
        self.error.hide()
        top.addWidget(self.error)

        def show_auth():
            method = self.auth.currentData()
            for control in (form.labelForField(row), self.key, browse):
                control.setVisible(method == "key")
            tip.setText(
                "For a .ppk file, choose Add Key in Pageant before connecting. "
                "PORT22 uses Pageant first, then Windows OpenSSH if Pageant is closed."
                if method == "agent"
                else "Passwords and passphrases are never saved."
            )
            self.error.hide()

        self.auth.setCurrentIndex(
            max(0, self.auth.findData(self.profile.get("auth", "key")))
        )
        self.auth.currentIndexChanged.connect(show_auth)
        show_auth()
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.connect_now = False
        if not profile:
            connect = box.addButton("Save and connect", QDialogButtonBox.ActionRole)
            connect.setObjectName("primary")
            connect.clicked.connect(lambda: self.save(True))
            connect.setDefault(True)
        box.accepted.connect(self.save)
        box.rejected.connect(self.reject)
        top.addWidget(box)

    def pick(self):
        start = Path(self.key.text() or "~/.ssh").expanduser()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose your SSH private key",
            str(start if start.exists() else Path.home()),
        )
        if path:
            self.key.setText(os.path.normpath(path))

    def save(self, connect=False):
        p = {k: v.text().strip() for k, v in self.fields.items()}
        p["host"] = p["host"].strip("[]")
        auth = self.auth.currentData()
        key = self.key.text().strip().strip('"')
        p.update(
            auth=auth,
            key=os.path.abspath(os.path.expanduser(key))
            if auth == "key" and key
            else "",
            port=self.port.value(),
            remote=self.remote.text().strip(),
        )
        if not all((p["name"], p["host"], p["user"])):
            msg = "Enter a name, host and username."
        elif any(c.isspace() or c in "/\\@,|*?[]" for c in p["host"]):
            msg = "Enter just the hostname or IP address."
        elif auth == "key" and not os.path.isfile(p["key"]):
            msg = (
                "Choose a private key file or switch to password or SSH agent sign-in."
            )
        elif p["key"].lower().endswith(".ppk"):
            msg = (
                "In Pageant, use Add Key to load this .ppk, then select SSH agent above. "
                "You can also export an OpenSSH key with PuTTYgen."
            )
        else:
            self.profile.update(p)
            self.connect_now = connect
            self.accept()
            return
        self.error.setText(msg)
        self.error.show()


class FilesModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.differences = None
        self.icons = {
            k: icon(
                k if k != "special" else "file", LILAC if k == "folder" else "#ab9bbd"
            )
            for k in ("folder", "file", "link", "special")
        }
        self.formats = {}
        for extensions, symbol, colour in (
            ("jpg jpeg png webp gif svg bmp tif", "image", "#87ded4"),
            ("gz bz2 zip rar 7z xz tar", "archive", "#f0be82"),
            ("html js ts json py css php xml yaml yml sh ps1", "code", "#95baff"),
            ("pdf docx txt md log csv", "text", "#dca3da"),
        ):
            badge = icon(symbol, colour)
            for ext in extensions.split():
                self.formats[ext] = badge

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 4

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return ("Name", "Size", "Modified", "Difference")[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        name, typ, size, mtime = self.rows[index.row()]
        col = index.column()
        status = self.differences.get(name, "") if self.differences is not None else ""
        if role == Qt.DisplayRole:
            if col == 3:
                return status
            if col == 0:
                return name
            if col == 1:
                return fmt(size) if typ == "file" else "—"
            try:
                return (
                    time.strftime("%d %b %Y", time.localtime(mtime)) if mtime else "—"
                )
            except (OSError, ValueError, OverflowError):
                return "—"
        if role == Qt.DecorationRole and col == 0:
            if typ == "file":
                return self.formats.get(
                    name.rpartition(".")[2].lower(), self.icons[typ]
                )
            return self.icons[typ]
        if role == Qt.ForegroundRole and status and col in (0, 3):
            return QColor(MINT if status.startswith("Only") else "#ffcc91")
        if role == Qt.ToolTipRole:
            return name + " · " + (status or typ)
        if role == Qt.TextAlignmentRole:
            if col == 1:
                return Qt.AlignRight | Qt.AlignVCenter
            if col in (2, 3):
                return Qt.AlignCenter

    def sort(self, column, order=Qt.AscendingOrder):
        if column not in (0, 1, 2, 3):
            return
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        names = [self.rows[i.row()][0] for i in old]
        key = (lambda r: r[0].casefold()) if column == 0 else (lambda r: r[column + 1])
        if column == 3:
            key = lambda r: (self.differences or {}).get(r[0], "")
        self.rows.sort(key=key, reverse=order == Qt.DescendingOrder)
        self.rows.sort(key=lambda r: r[1] != "folder")
        positions = {r[0]: i for i, r in enumerate(self.rows)} if old else {}
        self.changePersistentIndexList(
            old, [self.index(positions[n], i.column()) for n, i in zip(names, old)]
        )
        self.layoutChanged.emit()

    def reset(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class FileTable(QTableView):
    dropped = pyqtSignal(object)
    explorer_drop = pyqtSignal(list)
    accepts_files = False

    def external(self, e):
        return (
            self.accepts_files
            and e.source() is None
            and e.mimeData().hasUrls()
            and all(url.isLocalFile() for url in e.mimeData().urls())
        )

    def startDrag(self, actions):
        if not self.selectionModel().selectedRows():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData("application/x-port22", b"selected")
        drag.setMimeData(mime)
        drag.exec_(Qt.CopyAction)

    def dragEnterEvent(self, e):
        if isinstance(e.source(), FileTable) and e.source() != self:
            e.acceptProposedAction()
        elif self.external(e):
            e.setDropAction(Qt.CopyAction)
            e.accept()

    def dragMoveEvent(self, e):
        self.dragEnterEvent(e)

    def dropEvent(self, e):
        if isinstance(e.source(), FileTable) and e.source() != self:
            self.dropped.emit(e.source())
            e.acceptProposedAction()
        elif self.external(e):
            paths = [os.path.normpath(u.toLocalFile()) for u in e.mimeData().urls()]
            e.setDropAction(Qt.CopyAction)
            e.accept()
            self.explorer_drop.emit(paths)


def compare_entries(rows, other, local):
    """One level, no implied recursion or equality of file contents."""
    peers = {r[0]: r for r in other}
    results = {}
    for name, typ, size, stamp in rows:
        peer = peers.get(name)
        if not peer:
            results[name] = "Only local" if local else "Only remote"
        elif typ != peer[1]:
            results[name] = "Type"
        elif typ == "file":
            if size != peer[2]:
                results[name] = "Size"
            elif not stamp or not peer[3]:
                results[name] = "Time unknown"
            elif int(stamp) != int(peer[3]):
                results[name] = "Newer" if stamp > peer[3] else "Older"
    return results


class PathEdit(QLineEdit):
    """Keep the full path for editing and accessibility, elide only the painting."""

    def paintEvent(self, event):
        if self.hasFocus() or not self.text():
            return super().paintEvent(event)
        option = QStyleOptionFrame()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SE_LineEditContents, option, self)
        rect.adjust(2, 0, -2, 0)
        fm = self.fontMetrics()
        if fm.horizontalAdvance(self.text()) <= rect.width():
            return super().paintEvent(event)
        painter = QPainter(self)
        self.style().drawPrimitive(QStyle.PE_PanelLineEdit, option, painter, self)
        painter.setPen(self.palette().color(QPalette.Text))
        painter.drawText(
            rect,
            Qt.AlignVCenter | Qt.AlignLeft,
            fm.elidedText(self.text(), Qt.ElideLeft, rect.width()),
        )
        painter.end()


class Pane(QWidget):
    goto = pyqtSignal(str)
    send = pyqtSignal()
    selection = pyqtSignal()
    permissions = pyqtSignal()
    new_folder = pyqtSignal()
    rename = pyqtSignal()

    def __init__(self, local):
        super().__init__()
        self.local = local
        self.paths = os.path if local else posixpath
        self.path = ""
        self.all = []
        self.seq = 0
        self.hidden = False
        self.busy = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = frame("pane")
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(label("This PC" if local else "Remote server", "h2"))
        heading.addStretch()
        for symbol, tip, callback in (
            ("folder_plus", "New folder  ·  Ctrl+Shift+N", self.new_folder.emit),
            ("search", "Find in this folder  ·  Ctrl+F", self.find),
        ):
            tool = button("", callback, symbol)
            tool.setFixedWidth(32)
            tool.setToolTip(tip)
            tool.setAccessibleName(tip)
            heading.addWidget(tool)
        self.transfer = button(
            "Upload" if local else "Download",
            self.send.emit,
            "up" if local else "down",
            "upload" if local else "download",
        )
        heading.addWidget(self.transfer)
        layout.addLayout(heading)
        toolbar = QHBoxLayout()
        for symbol, tip, callback in (
            (
                "up",
                "Parent folder",
                self.parent_folder,
            ),
            (
                "folder" if local else "home",
                "Choose a folder or drive" if local else "Server home",
                self.pick_folder if local else lambda: self.goto.emit("."),
            ),
        ):
            w = button("", callback, symbol)
            w.setToolTip(tip)
            w.setAccessibleName(tip)
            w.setFixedWidth(31)
            toolbar.addWidget(w)
        self.address = PathEdit()
        self.address.textChanged.connect(lambda _: self.selection.emit())
        self.address.setPlaceholderText("Folder path")
        self.address.setAccessibleName("Folder path")
        self.address.returnPressed.connect(
            lambda: self.goto.emit(self.address.text() or ".")
        )
        toolbar.addWidget(self.address, 1)
        w = button("", lambda: self.goto.emit(self.path), "refresh")
        w.setFixedWidth(31)
        w.setToolTip("Refresh folder")
        w.setAccessibleName("Refresh folder")
        toolbar.addWidget(w)
        layout.addLayout(toolbar)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Filter by name · Esc to close")
        self.search.textChanged.connect(self.render)
        self.search.hide()
        layout.addWidget(self.search)
        self.table = FileTable()
        self.table.accepts_files = not local
        self.table.setAccessibleName("Local files" if local else "Server files")
        self.model = FilesModel()
        self.table.setModel(self.model)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setDragEnabled(True)
        self.table.setAcceptDrops(True)
        self.table.setDragDropMode(QAbstractItemView.DragDrop)
        self.table.setDefaultDropAction(Qt.CopyAction)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 86)
        self.table.setColumnWidth(2, 106)
        self.table.setColumnWidth(3, 112)
        self.table.setColumnHidden(3, True)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.AscendingOrder)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(27)
        self.table.selectionModel().selectionChanged.connect(
            lambda *args: self.selection.emit()
        )
        self.table.doubleClicked.connect(self.open)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        layout.addWidget(self.table, 1)
        self.note = label("", "micro")
        layout.addWidget(self.note)
        for key, callback in (
            ("Ctrl+F", self.find),
            ("Ctrl+L", self.focus_path),
            ("Ctrl+Shift+N", self.new_folder.emit),
            ("F5", lambda: self.goto.emit(self.path)),
            ("Alt+Up", self.parent_folder),
            ("Escape", self.cancel_edit),
        ):
            QShortcut(
                key, self, activated=callback, context=Qt.WidgetWithChildrenShortcut
            )
        for key, callback in (
            ("Backspace", self.parent_folder),
            ("F2", self.rename.emit),
            ("Return", self.open_current),
            ("Ctrl+C", self.copy_paths),
        ):
            QShortcut(key, self.table, activated=callback, context=Qt.WidgetShortcut)

    def parent_folder(self):
        self.goto.emit(self.paths.dirname(self.path) or "/")

    def pick_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, "Choose a local folder", self.path
        )
        if path:
            self.goto.emit(os.path.normpath(path))

    def find(self):
        self.search.show()
        self.search.setFocus()
        self.search.selectAll()

    def clear_filter(self):
        self.search.clear()
        self.search.hide()
        self.table.setFocus()

    def cancel_edit(self):
        if self.address.text() != self.path or self.address.hasFocus():
            self.address.setText(self.path)
            self.table.setFocus()
        else:
            self.clear_filter()

    def focus_path(self):
        self.address.setFocus()
        self.address.selectAll()

    def open_current(self):
        if self.table.currentIndex().isValid():
            if len(self.chosen()) > 1:
                self.send.emit()
            else:
                self.open(self.table.currentIndex())

    def copy_paths(self):
        paths = [self.paths.join(self.path, r[0]) for r in self.chosen()]
        if paths:
            QApplication.clipboard().setText("\n".join(paths))

    def columns(self):
        comparing = self.model.differences is not None
        self.table.setColumnHidden(2, self.width() < (515 if comparing else 390))
        self.table.setColumnHidden(1, comparing and self.width() < 365)
        self.table.setColumnHidden(3, not comparing)

    def resizeEvent(self, event):
        self.columns()
        super().resizeEvent(event)

    def context_menu(self, point):
        index = self.table.indexAt(point)
        if self.busy or not self.path:
            return
        if not index.isValid():
            self.table.clearSelection()
        elif not self.table.selectionModel().isRowSelected(index.row(), QModelIndex()):
            self.table.selectRow(index.row())
        entries = self.chosen()
        menu = QMenu(self)
        if len(entries) == 1 and entries[0][1] == "folder":
            open_folder = menu.addAction("Open folder")
            open_folder.triggered.connect(
                lambda: self.goto.emit(self.paths.join(self.path, entries[0][0]))
            )
        send = menu.addAction("Upload" if self.local else "Download")
        send.setEnabled(self.transfer.isEnabled())
        send.triggered.connect(lambda checked=False: self.send.emit())
        menu.addSeparator()
        menu.addAction("New folder…", self.new_folder.emit)
        if entries:
            menu.addAction("Copy full path", self.copy_paths)
            if len(entries) == 1 and entries[0][1] in ("file", "folder"):
                menu.addAction("Rename…", self.rename.emit)
        if self.local:
            menu.addAction(
                "Open in Explorer",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.path)),
            )
        elif entries:
            permissions = menu.addAction("Permissions…")
            permissions.setEnabled(all(r[1] in ("file", "folder") for r in entries))
            permissions.triggered.connect(lambda checked=False: self.permissions.emit())
        menu.exec_(self.table.viewport().mapToGlobal(point))
        menu.deleteLater()

    def open(self, index):
        name, typ, *_ = self.model.rows[index.row()]
        if typ == "folder":
            self.goto.emit(self.paths.join(self.path, name))
        elif typ == "file":
            self.send.emit()

    def chosen(self):
        return [
            self.model.rows[i.row()][:3]
            for i in self.table.selectionModel().selectedRows()
        ]

    def render(self):
        term = self.search.text().casefold()
        diff = self.model.differences
        visible = [
            r
            for r in self.all
            if (self.hidden or not r[0].startswith("."))
            and term in r[0].casefold()
            and (diff is None or r[0] in diff)
        ]
        self.model.reset(visible)
        self.columns()
        header = self.table.horizontalHeader()
        self.model.sort(header.sortIndicatorSection(), header.sortIndicatorOrder())
        self.address.setToolTip(self.path)
        self.summary()
        self.note.setToolTip(self.path)

    def summary(self):
        if self.address.text() != self.path and not self.busy:
            self.note.setText("Enter to open · Esc to cancel")
            return
        rows = self.chosen()
        if rows:
            amount = fmt(sum(r[2] for r in rows if r[1] == "file"))
            suffix = "" if any(r[1] == "folder" for r in rows) else f"  ·  {amount}"
            self.note.setText(f"{len(rows):,} selected" + suffix)
        elif not self.busy:
            n = self.model.rowCount()
            unit = "difference" if self.model.differences is not None else "item"
            self.note.setText(f"{n:,} {unit}{'' if n == 1 else 's'}")
