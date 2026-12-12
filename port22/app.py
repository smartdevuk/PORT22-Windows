#!/usr/bin/python3
import posixpath
import sys
import threading
import time
import uuid
from pathlib import Path

from conflicts import POLICIES
from connection import Session, describe, load_key
from dialogs import QueueDialog, TransferDetails
from preferences import Preferences, parallel_limit
from PyQt5.QtCore import QLockFile, QObject, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QKeySequence, QPalette
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QScrollArea,
    QShortcut,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)
from store import Store, data_dir
from telemetry import FileLanes, Monitor, Throughput
from updates import VERSION
from visual import BG, LILAC, STYLES, SignalArt, button, frame, icon, label
from widgets import ProfileDialog, fmt
from workspace import Divider, Workspace, progress_text


def page():
    w = QWidget()
    w.setObjectName("page")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(24, 22, 24, 16)
    lay.setSpacing(13)
    return w, lay


def clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()


def scroll_list(layout):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    w = QWidget()
    w.setObjectName("page")
    v = QVBoxLayout(w)
    v.setAlignment(Qt.AlignTop)
    v.setContentsMargins(0, 0, 5, 0)
    v.setSpacing(8)
    scroll.setWidget(w)
    layout.addWidget(scroll, 1)
    return v


def title_row(layout, name, action=None):
    row = QHBoxLayout()
    row.addWidget(label(name, "h1"))
    row.addStretch()
    if action:
        row.addWidget(action)
    layout.addLayout(row)


def count_text(n, singular, plural=None):
    return f"{n:,} {singular if n == 1 else (plural or singular + 's')}"


class Dispatch(QObject):
    invoke = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.invoke.connect(lambda fn: fn(), Qt.QueuedConnection)

    def request(self, fn):
        ready = threading.Event()
        out = []

        def handle():
            try:
                out.append((True, fn()))
            except Exception as e:
                out.append((False, e))
            finally:
                ready.set()

        self.invoke.emit(handle)
        ready.wait()
        ok, val = out[0]
        if not ok:
            raise val
        return val


class ConnectionTabs(QTabBar):
    def tabSizeHint(self, index):
        # Keep targets still as live speeds fluctuate.
        size = super().tabSizeHint(index)
        size.setWidth(257)
        return size

    def minimumTabSizeHint(self, index):
        return self.tabSizeHint(index)


class Window(QMainWindow):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.bridge = Dispatch()
        self.profiles = store.objects("profiles")
        self.settings = store.objects("settings")
        self.workspaces = []
        self.retiring = []
        self.current = None
        # Only the UI thread dispatches jobs. A saved profile can have many active
        # SSH connections, so its id alone must never select a queue for scheduling.
        self.owners = {}
        self.conflict_prompt = threading.Lock()
        self.connecting = False
        self.follow = None
        self.monitored = []
        self.closing = False
        self.queue_widgets = {}
        self.queue_key = None
        self.monitor_job = None
        self.setWindowTitle("PORT22")
        root_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        self.setWindowIcon(QIcon(str(root_dir / "assets" / "port22.png")))
        self.resize(1240, 800)
        self.setMinimumSize(780, 520)
        root = QWidget()
        root.setObjectName("page")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        rail = frame("rail")
        self.rail = rail
        rail.setFixedWidth(192)
        outer.addWidget(rail)
        v = QVBoxLayout(rail)
        v.setContentsMargins(13, 23, 13, 15)
        v.setSpacing(7)
        brand = QHBoxLayout()
        logo = label()
        logo.setPixmap(icon("mark", LILAC, 28).pixmap(28, 28))
        brand.addWidget(logo)
        self.brand_text = label("PORT22", "brand")
        brand.addWidget(self.brand_text)
        brand.addStretch()
        v.addLayout(brand)
        v.addSpacing(25)
        self.nav = []
        for i, (name, symbol) in enumerate(
            (
                ("Connections", "server"),
                ("Workspace", "workspace"),
                ("Transfers", "queue"),
            )
        ):
            b = button(name, lambda i=i: self.show_page(i), symbol, "nav")
            b.setCheckable(True)
            b.setToolTip(name)
            b.setAccessibleName(name)
            v.addWidget(b)
            self.nav.append(b)
        self.bookmarks = button("Bookmarks", None, "bookmark", "nav")
        self.bookmarks.setMenu(QMenu(self.bookmarks))
        self.bookmarks.menu().aboutToShow.connect(self.bookmark_menu)
        self.bookmarks.hide()
        v.addWidget(self.bookmarks)
        v.addStretch()
        self.update_button = button(
            "Update available", self.preferences, "down", "download"
        )
        self.update_button.hide()
        v.addWidget(self.update_button)
        self.pref_button = button("Preferences", self.preferences, "settings", "nav")
        v.addWidget(self.pref_button)
        self.status = label("○  Disconnected", "micro")
        v.addWidget(self.status)
        column = QVBoxLayout()
        column.setSpacing(0)
        outer.addLayout(column, 1)
        self.tab_strip = QWidget()
        bar = QHBoxLayout(self.tab_strip)
        bar.setContentsMargins(22, 12, 22, 4)
        bar.setSpacing(8)
        self.tabs = ConnectionTabs()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.ElideMiddle)
        self.tabs.setAccessibleName("Open SFTP connections")
        self.tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.tabs.currentChanged.connect(self.select_tab)
        self.tabs.tabBarClicked.connect(self.select_tab)
        bar.addWidget(self.tabs, 1)
        new_tab = button("New tab", lambda: self.show_page(0), "plus")
        new_tab.setToolTip("Choose a connection for another tab  ·  Ctrl+T")
        bar.addWidget(new_tab)
        self.tab_strip.hide()
        column.addWidget(self.tab_strip)
        self.stack = QStackedWidget()
        column.addWidget(self.stack, 1)
        saved, lay = page()
        self.stack.addWidget(saved)
        self.hero = SignalArt()
        self.hero.setFixedHeight(184)
        h = QVBoxLayout(self.hero)
        h.setContentsMargins(22, 16, 0, 15)
        h.setSpacing(4)
        h.addWidget(label("S F T P    /    W I N D O W S", "mint"))
        h.addWidget(label("Saved connections", "h1"))
        self.lead = label("", "muted")
        h.addWidget(self.lead)
        self.new_connection = button("New connection", self.edit, "plus", "primary")
        h.addWidget(self.new_connection, 0, Qt.AlignLeft)
        lay.addWidget(self.hero)
        self.saved_sub = label("", "micro")
        sub = QHBoxLayout()
        sub.addWidget(self.saved_sub, 1)
        self.profile_filter = QLineEdit()
        self.profile_filter.setPlaceholderText("Find a server or username")
        self.profile_filter.setFixedWidth(238)
        self.profile_filter.setClearButtonEnabled(True)
        self.profile_filter.textChanged.connect(self.draw_profiles)
        sub.addWidget(self.profile_filter)
        lay.addLayout(sub)
        self.cards = scroll_list(lay)
        self.saved_foot = label("", "micro")
        lay.addWidget(self.saved_foot)
        self.pages = QStackedWidget()
        self.stack.addWidget(self.pages)
        queue, ql = page()
        self.stack.addWidget(queue)
        self.clear_done = button("Clear completed", self.clear_history)
        title_row(ql, "Transfers", self.clear_done)
        self.queue_top = label("", "micro")
        filters = QHBoxLayout()
        filters.addWidget(self.queue_top, 1)
        self.failed_only = QCheckBox("Failed transfers only")
        self.failed_only.toggled.connect(self.draw_queue)
        self.picker = QComboBox()
        self.picker.setAccessibleName("Transfer activity by tab")
        self.picker.setMaximumWidth(248)
        self.picker.currentIndexChanged.connect(self.choose_monitor)
        self.picker.hide()
        filters.addWidget(self.picker)
        filters.addWidget(self.failed_only)
        ql.addLayout(filters)
        self.queue_monitor = Monitor(Throughput())
        self.lanes = FileLanes()
        batch_list = QWidget()
        batch_list.setObjectName("page")
        batch_list.setMinimumHeight(108)
        batch_layout = QVBoxLayout(batch_list)
        batch_layout.setContentsMargins(0, 0, 0, 0)
        self.queue_cards = scroll_list(batch_layout)
        self.queue_split = Divider(
            self,
            "transfers",
            Qt.Vertical,
            [self.queue_monitor, self.lanes, batch_list],
            [154, 180, 251],
        )
        self.queue_monitor.hide()
        self.lanes.hide()
        ql.addWidget(self.queue_split, 1)
        self.show_page(0)
        self.draw_profiles()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.edit)
        QShortcut(
            QKeySequence("Ctrl+H"),
            self,
            activated=lambda: (
                self.current.dotfiles.toggle()
                if self.stack.currentIndex() == 1
                else None
            ),
        )
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.show_page(0))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.show_page(1))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.show_page(2))
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self.save_pair)
        QShortcut(QKeySequence("Ctrl+T"), self, activated=lambda: self.show_page(0))
        QShortcut(QKeySequence("Ctrl+W"), self, activated=self.disconnect)
        QShortcut(QKeySequence("Ctrl+Tab"), self, activated=lambda: self.cycle(1))
        QShortcut(
            QKeySequence("Ctrl+Shift+Tab"), self, activated=lambda: self.cycle(-1)
        )
        self.prefs = Preferences(self)
        if self.settings.get("check_updates", False):
            self.prefs.start_check()
        self.tick()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "pref_button"):
            return
        compact = self.width() < 940
        self.rail.setFixedWidth(66 if compact else 192)
        if hasattr(self, "hero"):
            self.hero.setFixedHeight(155 if self.height() < 650 else 184)
        self.brand_text.setVisible(not compact)
        self.status.setVisible(not compact)
        for obj, name in zip(
            [*self.nav, self.pref_button, self.bookmarks, self.update_button],
            [
                "Connections",
                "Workspace",
                "Transfers",
                "Preferences",
                "Bookmarks",
                "Update available",
            ],
        ):
            obj.setText("" if compact else name)
            obj.setToolTip(name)
            obj.setAccessibleName(name)
        for key_label in getattr(self, "key_labels", []):
            key_label.setVisible(self.width() >= 1000)
        self.compact = compact

    def background(self, fn, ok, fail=None):
        def run():
            try:
                result = fn()
            except Exception as e:
                self.bridge.invoke.emit(
                    lambda e=e: (fail or self.alert)(e) if not self.closing else None
                )
            else:
                self.bridge.invoke.emit(
                    lambda: ok(result) if not self.closing else None
                )

        threading.Thread(target=run, daemon=True).start()

    def alert(self, e):
        dlg = QMessageBox(self)
        dlg.setWindowTitle("PORT22")
        dlg.setTextFormat(Qt.PlainText)
        dlg.setText(describe(e) if isinstance(e, BaseException) else str(e))
        dlg.exec_()

    def show_page(self, i):
        if i == 1 and not self.session:
            i = 0
        self.stack.setCurrentIndex(i)
        for j, b in enumerate(self.nav):
            b.setChecked(i == j)
        self.nav[1].setEnabled(bool(self.session))
        self.bookmarks.setVisible(bool(self.session))
        if i == 2:
            self.draw_queue()

    def draw_profiles(self):
        clear(self.cards)
        self.key_labels = []
        profiles = list(self.profiles.values())
        profiles.sort(key=lambda p: p["name"].casefold())
        self.new_connection.setEnabled(not self.connecting)
        self.profile_filter.setVisible(len(profiles) > 1)
        term = self.profile_filter.text().casefold() if len(profiles) > 1 else ""
        self.lead.setText(
            "Choose a server to open a new tab. Other tabs keep transferring."
            if profiles
            else "Add your first server to get started."
        )
        self.saved_sub.setText(
            count_text(len(profiles), "SAVED SERVER", "SAVED SERVERS").upper()
        )
        if not profiles:
            self.saved_sub.setText("FIRST CONNECTION")
            panel = frame()
            intro = QVBoxLayout(panel)
            intro.setContentsMargins(22, 20, 22, 22)
            intro.setSpacing(15)
            for symbol, title, note in (
                (
                    "server",
                    "Choose a server",
                    "Enter a hostname, username and port. SFTP usually uses port 22.",
                ),
                (
                    "key",
                    "Sign in",
                    "Choose an SSH key or enter your password each time. Verify the server fingerprint on first use.",
                ),
                (
                    "workspace",
                    "Move files",
                    "Drag from Explorer or between panes. Compare folders and track each transfer as it runs.",
                ),
            ):
                line = QHBoxLayout()
                mark = label()
                mark.setPixmap(icon(symbol, LILAC, 23).pixmap(23, 23))
                mark.setFixedWidth(35)
                line.addWidget(mark)
                copy = QVBoxLayout()
                copy.setSpacing(3)
                copy.addWidget(label(title, "strong"))
                desc = label(note, "muted")
                desc.setWordWrap(True)
                copy.addWidget(desc)
                line.addLayout(copy, 1)
                intro.addLayout(line)
            self.cards.addWidget(panel)
        for p in profiles:
            if term and not any(
                term in p[k].casefold() for k in ("host", "name", "user")
            ):
                continue
            w = frame()
            row = QHBoxLayout(w)
            row.setContentsMargins(16, 12, 14, 12)
            row.setSpacing(12)
            logo = label()
            logo.setFixedSize(40, 40)
            logo.setAlignment(Qt.AlignCenter)
            logo.setStyleSheet("background:#2b2138; border-radius:8px;")
            logo.setPixmap(icon("server", LILAC, 24).pixmap(24, 24))
            row.addWidget(logo)
            pair = QVBoxLayout()
            pair.setSpacing(2)
            server_name = label(p["name"], "strong")
            server_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            pair.addWidget(server_name)
            address = label(f"{p['user']}@{p['host']}  ·  {p['port']}", "micro")
            address.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            address.setToolTip(address.text())
            pair.addWidget(address)
            row.addLayout(pair, 1)
            auth_label = "SSH agent" if p.get("auth") == "agent" else "Password prompt"
            identity = label(Path(p["key"]).name or auth_label, "micro")
            identity.setToolTip(p["key"])
            identity.setMaximumWidth(180)
            identity.setVisible(self.width() >= 1000)
            self.key_labels.append(identity)
            row.addWidget(identity)
            here = self.open_for(p["id"])
            go = button(
                "New tab" if here else "Connect",
                lambda p=p: self.connect_to(p),
                "plus" if here else "right",
            )
            go.setEnabled(not self.connecting)
            if here:
                go.setToolTip("Connect again in a separate tab")
            row.addWidget(go)
            menu = button("", symbol="more")
            menu.setFixedWidth(34)
            menu.setToolTip("Connection options")
            menu.setAccessibleName("Connection options")
            m = QMenu(menu)
            m.addAction("Edit connection").triggered.connect(
                lambda checked=False, profile=p: self.edit(profile)
            )
            m.addAction("Remove connection").triggered.connect(
                lambda checked=False, profile=p: self.remove(profile)
            )
            menu.setMenu(m)
            row.addWidget(menu)
            self.cards.addWidget(w)
        if term and not self.cards.count():
            self.cards.addWidget(label("No matching connections.", "muted"))
        self.saved_foot.setText(
            "Connecting…"
            if self.connecting
            else f"PORT22   /   {VERSION}     ·     {parallel_limit(self.settings)} simultaneous files per tab"
        )

    def unfinished(self, p):
        return any(
            j["profile"] == p["id"] and j["status"] != "Complete"
            for j in self.store.jobs()
        )

    def edit(self, p=None):
        if self.connecting:
            return
        if p and self.open_for(p["id"]):
            self.alert("Disconnect before editing this connection.")
            return
        dlg = ProfileDialog(self, dict(p) if p else None)
        if dlg.exec_() != QDialog.Accepted:
            return
        new = dlg.profile
        changed_host = p and any(new[k] != p[k] for k in ("host", "user", "port"))
        if changed_host and self.unfinished(p):
            self.alert(
                "This connection has unfinished transfers. Save the new server as a separate connection."
            )
            return
        if changed_host:
            self.forget_locations(p)
        new.setdefault("id", uuid.uuid4().hex)
        self.store.save("profiles", new["id"], new)
        self.profiles[new["id"]] = new
        self.profile_filter.clear()
        self.draw_profiles()
        if dlg.connect_now:
            self.connect_to(new)

    def remove(self, p):
        if self.connecting or self.open_for(p["id"]) or self.unfinished(p):
            self.alert(
                "Disconnect and finish or remove this server’s queued transfers first."
            )
            return
        if (
            QMessageBox.question(
                self,
                "Remove saved connection",
                f"Remove {p['name']} from saved connections?",
            )
            != QMessageBox.Yes
        ):
            return
        with self.store.write() as db:
            db.execute("DELETE FROM profiles WHERE id=?", (p["id"],))
        del self.profiles[p["id"]]
        self.forget_locations(p)
        self.draw_profiles()

    def forget_locations(self, profile):
        with self.store.write() as db:
            for prefix in ("last_local:", "last_remote:", "bookmarks:"):
                key = prefix + profile["id"]
                self.settings.pop(key, None)
                db.execute("DELETE FROM settings WHERE id=?", (key,))

    def bookmark_menu(self):
        menu = self.bookmarks.menu()
        menu.clear()
        if not self.session:
            return
        key = "bookmarks:" + self.session.profile["id"]
        menu.addAction("Save folder pair…    Ctrl+D", self.save_pair).setEnabled(
            self.stack.currentIndex() == 1 and self.current.compare.isEnabled()
        )
        pairs = self.settings.get(key, {})
        if pairs:
            menu.addSeparator()
            for name, pair in sorted(pairs.items()):
                action = menu.addAction(icon("bookmark"), name.replace("&", "&&"))
                action.setToolTip("\n".join(pair))
                action.triggered.connect(
                    lambda checked=False, paths=pair: self.open_pair(paths)
                )
            menu.setToolTipsVisible(True)
            menu.addSeparator()
            remove = menu.addMenu("Remove bookmark")
            for name in sorted(pairs):
                remove.addAction(name.replace("&", "&&")).triggered.connect(
                    lambda checked=False, name=name: self.remove_pair(key, name)
                )

    def save_pair(self):
        if (
            not self.session
            or self.stack.currentIndex() != 1
            or not self.current.compare.isEnabled()
        ):
            return
        key = "bookmarks:" + self.session.profile["id"]
        pairs = self.settings.setdefault(key, {})
        pair = [self.local.path, self.remote.path]
        name, ok = QInputDialog.getText(
            self,
            "Save folder pair",
            "Bookmark name",
            text=posixpath.basename(pair[1]) or "Home",
        )
        name = name.strip()
        if not ok or not name:
            return
        if name in pairs and pairs[name] != pair:
            self.alert("That bookmark name is already in use. Choose another name.")
            return
        pairs[name] = pair
        self.store.save("settings", key, pairs)
        if not self.current.batch:
            self.current.work_note.setText(
                f"Saved both folders in Bookmarks  ·  {name}"
            )

    def open_pair(self, paths):
        self.show_page(1)
        for pane, path in zip((self.local, self.remote), paths):
            self.current.browse(pane, path)

    def remove_pair(self, key, name):
        pairs = self.settings[key]
        pairs.pop(name, None)
        self.store.save("settings", key, pairs)

    def ask_key(self, name, password=False):
        value, ok = QInputDialog.getText(
            self,
            "Sign in" if password else "Unlock private key",
            f"Password for {name}" if password else f"Passphrase for {name}",
            QLineEdit.Password,
        )
        if not ok:
            raise InterruptedError("Sign-in cancelled.")
        return value

    def trust(self, host, algorithm, fp):
        box = QMessageBox(self)
        box.setWindowTitle("Verify server identity")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"Trust the SSH host key for {host}?")
        box.setInformativeText(
            f"{algorithm}\n{fp}\n\nCompare this fingerprint with the server administrator or hosting console before continuing."
        )
        box.setDetailedText(
            'From a trusted Linux server console, run\nfor key in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$key"; done'
        )
        yes = box.addButton("Trust and connect", QMessageBox.AcceptRole)
        no = box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(no)
        box.exec_()
        return box.clickedButton() == yes

    @property
    def session(self):
        return self.current.session if self.current else None

    @property
    def local(self):
        return self.current.local

    @property
    def remote(self):
        return self.current.remote

    @property
    def compare(self):
        return self.current.compare

    @property
    def batch(self):
        return self.current.batch if self.current else None

    def enqueue(self, pane):
        if self.current and pane in (self.local, self.remote):
            self.current.enqueue(pane)

    def has_transfers(self):
        return any(ws.batch for ws in self.workspaces + self.retiring)

    def open_for(self, profile_id):
        return [ws for ws in self.workspaces if ws.profile["id"] == profile_id]

    def select_tab(self, index):
        if 0 <= index < len(self.workspaces):
            self.activate(self.workspaces[index])

    def cycle(self, step):
        if self.workspaces:
            self.select_tab((self.tabs.currentIndex() + step) % len(self.workspaces))

    def activate(self, ws):
        if ws not in self.workspaces:
            return
        self.current = ws
        with QSignalBlocker(self.tabs):
            self.tabs.setCurrentIndex(self.workspaces.index(ws))
        self.pages.setCurrentWidget(ws)
        self.show_page(1)

    def status_text(self):
        count = len(self.workspaces)
        self.status.setStyleSheet("color: #8ee0ca" if count else "")
        self.status.setText(
            "◌  Connecting"
            if self.connecting
            else (f"●  {count} connected" if count else "○  Disconnected")
        )

    def connect_to(self, p):
        if self.connecting or self.closing:
            return
        self.connecting = True
        self.draw_profiles()
        self.status_text()

        def connect():
            if p.get("auth") == "agent":
                key = None
            elif p.get("auth") == "password":
                key = self.bridge.request(
                    lambda: self.ask_key(f"{p['user']}@{p['host']}", True)
                )
            else:
                key = load_key(
                    p["key"],
                    lambda: self.bridge.request(
                        lambda: self.ask_key(Path(p["key"]).name)
                    ),
                )
            s = Session(dict(p), key, self.store.path)
            try:
                s.connect(lambda *a: self.bridge.request(lambda: self.trust(*a)))
                with s.channel() as ch:
                    home = ch.normalize(".")
                return s, home
            except BaseException:
                s.close()
                raise

        def ok(result):
            self.connecting = False
            session, home = result
            name = p["name"]
            taken = {ws.name for ws in self.workspaces}
            number = 1
            while name in taken:
                number += 1
                name = f"{p['name']} · {number}"
            ws = Workspace(self, session, home, name)
            self.workspaces.append(ws)
            self.pages.addWidget(ws)
            with QSignalBlocker(self.tabs):
                index = self.tabs.addTab(icon("server"), name.replace("&", "&&"))
                close = button(
                    "×",
                    lambda: self.close_tab(self.workspaces.index(ws)),
                    style="tabClose",
                )
                close.setFixedSize(23, 23)
                close.setAccessibleName(f"Close {name}")
                close.setToolTip(f"Close {name}")
                self.tabs.setTabButton(index, QTabBar.RightSide, close)
            self.tab_strip.show()
            self.activate(ws)
            self.status_text()
            self.draw_profiles()
            ws.start()

        def failed(e):
            self.connecting = False
            self.draw_profiles()
            self.status_text()
            if not isinstance(e, InterruptedError):
                self.alert(e)

        self.background(connect, ok, failed)

    def disconnect(self):
        if self.current:
            return self.close_tab(self.workspaces.index(self.current))
        return True

    def close_tab(self, index):
        if not 0 <= index < len(self.workspaces):
            return False
        ws = self.workspaces[index]
        owned = {key for key, owner in self.owners.items() if owner is ws}
        pending = any(
            j["id"] in owned and j["status"] == "Queued" for j in self.store.jobs()
        )
        if pending or (ws.batch and ws.batch.thread.is_alive()):
            if (
                QMessageBox.question(
                    self,
                    "Pause transfers",
                    f"Pause transfers in {ws.name} and close this tab? Other connections will stay open.",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return False
        with self.store.write() as db:
            db.executemany(
                "UPDATE jobs SET status='Paused' WHERE id=? AND status='Queued'",
                [(key,) for key in owned],
            )
        for key in owned:
            self.owners.pop(key)
        if ws.batch:
            ws.batch.pause()
        ws.session.close()
        ws.session = None
        with QSignalBlocker(self.tabs):
            self.tabs.removeTab(index)
        self.workspaces.remove(ws)
        self.pages.removeWidget(ws)
        if ws.batch and ws.batch.thread.is_alive():
            self.retiring.append(ws)
        else:
            ws.deleteLater()
        if ws is self.follow:
            self.follow = None
            self.monitor_job = None
        if ws in self.monitored:
            self.monitored = []
            self.picker.clear()
        if ws is self.current:
            self.current = (
                self.workspaces[self.tabs.currentIndex()] if self.workspaces else None
            )
            if self.current:
                self.pages.setCurrentWidget(self.current)
        self.tab_strip.setVisible(bool(self.workspaces))
        self.status_text()
        self.show_page(self.stack.currentIndex())
        self.draw_profiles()
        self.tick()
        return True

    def preferences(self):
        if self.prefs.edit():
            if self.prefs.launched:
                self.close()
                return
            self.tick()
            self.draw_profiles()
            self.draw_queue()

    def tick(self):
        if self.closing:
            return
        activation = self.store.path / "activate"
        if activation.exists() and not QApplication.activeModalWidget():
            activation.unlink(missing_ok=True)
            if self.isMinimized():
                self.showNormal()
            self.show_page(0)
            self.raise_()
            self.activateWindow()
        for ws in self.retiring[:]:
            if not ws.batch.thread.is_alive():
                self.retiring.remove(ws)
                ws.deleteLater()
        jobs = self.store.jobs()
        waiting = {}
        for job in jobs:
            if job["status"] == "Queued":
                waiting[self.owners.get(job["id"])] = job
        for index, ws in enumerate(self.workspaces):
            # If the worker has started but hasn't published Running yet,
            # never pick the same id from a stale database snapshot.
            nextjob = waiting.get(ws)
            if nextjob and ws.batch and ws.batch.job["id"] == nextjob["id"]:
                nextjob = None
            ws.advance(nextjob, parallel_limit(self.settings))
            self.update_tab(index, ws)
        n = sum(j["status"] not in ("Complete",) for j in jobs)
        self.nav[2].setText(
            ""
            if getattr(self, "compact", False)
            else "Transfers" + (f"  ·  {n}" if n else "")
        )
        if self.stack.currentIndex() == 2:
            self.draw_queue()

    def update_tab(self, index, ws):
        text = ws.name
        tip = f"{ws.name}  ·  {ws.profile['user']}@{ws.profile['host']}  ·  {ws.profile['port']}"
        if ws.batch:
            text += "    " + fmt(int(ws.series.rate)) + "/s"
            tip += "\n" + ws.summary
        elif ws.outcome in ("Paused", "Needs attention"):
            text += "   ·   " + ws.outcome
        symbol = (
            ("down" if ws.direction == "Download" else "up") if ws.batch else "server"
        )
        if self.tabs.tabData(index) != symbol:
            self.tabs.setTabIcon(
                index, icon(symbol, "#8ee0ca" if symbol == "down" else LILAC)
            )
            self.tabs.setTabData(index, symbol)
        text = text.replace("&", "&&")
        if self.tabs.tabText(index) != text:
            self.tabs.setTabText(index, text)
        self.tabs.setTabToolTip(index, tip)

    def show_transfers(self, ws):
        self.follow = ws
        self.show_page(2)

    def choose_monitor(self, index):
        if 0 <= index < len(self.monitored):
            self.follow = self.monitored[index]
            self.draw_queue()

    def refresh_monitor(self):
        available = [ws for ws in self.workspaces if ws.monitor_job]
        if self.follow not in available:
            self.follow = next((ws for ws in available if ws.batch), None)
            if not self.follow and available:
                self.follow = available[-1]
        with QSignalBlocker(self.picker):
            if self.monitored != available:
                self.monitored = available
                self.picker.clear()
                self.picker.addItems([ws.name for ws in available])
            self.picker.setVisible(bool(available))
            if self.follow:
                self.picker.setCurrentIndex(available.index(self.follow))
        if not self.follow:
            if not self.monitor_job:
                self.queue_monitor.hide()
                self.lanes.hide()
            return
        restore = self.queue_monitor.isHidden()
        if self.monitor_job != self.follow.monitor_job:
            self.lanes.set_files({}, time.monotonic(), False)
            self.lanes.scroll.setValue(0)
        self.monitor_job = self.follow.monitor_job
        self.follow.display(self.queue_monitor, self.lanes)
        if restore:
            self.queue_split.restore_layout()

    def clear_history(self, job_id=None):
        with self.store.write() as db:
            if job_id is None:
                db.execute("DELETE FROM jobs WHERE status='Complete'")
            else:
                db.execute(
                    "DELETE FROM jobs WHERE id=? AND status='Complete'", (job_id,)
                )
        existing = {j["id"] for j in self.store.jobs()}
        for key in set(self.owners) - existing:
            self.owners.pop(key)
        for ws in self.workspaces:
            if ws.monitor_job and ws.monitor_job not in existing:
                ws.clear_monitor()
        if self.monitor_job not in existing:
            self.monitor_job = None
        self.draw_queue()

    def action(self, job):
        id_ = job["id"]
        row = next((j for j in self.store.jobs() if j["id"] == id_), None)
        if not row:
            return
        state = row["status"]
        ws = self.owners.get(id_)
        if ws and ws.batch and ws.batch.job["id"] == id_ and ws.batch.thread.is_alive():
            ws.batch.pause()
        elif state == "Queued":
            self.store.status(id_, "Paused")
        elif state in ("Paused", "Needs attention"):
            # A disconnected or restored job can move only to the same saved site.
            if any(tab.batch.job["id"] == id_ for tab in self.retiring):
                return
            choices = self.open_for(job["profile"])
            if not choices:
                name = self.profiles.get(job["profile"], {}).get(
                    "name", "the saved server"
                )
                self.alert(f"Connect to {name} first, then resume this transfer.")
                return
            if ws not in choices:
                ws = self.current if self.current in choices else choices[0]
            self.owners[id_] = ws
            self.store.retry(id_)
        self.tick()

    def remove_job(self, j):
        ws = self.owners.get(j["id"])
        if ws and ws.batch and ws.batch.job["id"] == j["id"]:
            return
        if (
            QMessageBox.question(
                self,
                "Remove from queue",
                "Remove this batch from the queue? Files already copied will stay in place.",
            )
            == QMessageBox.Yes
        ):
            with self.store.write() as db:
                db.execute(
                    "DELETE FROM jobs WHERE id=? AND status IN ('Paused','Needs attention')",
                    (j["id"],),
                )
            self.owners.pop(j["id"], None)
            if ws and ws.monitor_job == j["id"]:
                ws.clear_monitor()
            self.draw_queue()

    def details(self, j):
        nm = self.profiles.get(j["profile"], {}).get("name", "Removed connection")
        rule = next(
            (row["policy"] for row in self.store.jobs() if row["id"] == j["id"]),
            j["policy"],
        )
        policy = POLICIES.get(rule, "Ask on conflict")
        ws = self.owners.get(j["id"])
        if ws:
            nm = ws.name
            if rule == "ask" and ws.conflicts.session_rule:
                policy = POLICIES[ws.conflicts.session_rule] + " (this session)"

        def activity():
            if ws and ws.batch and ws.batch.job["id"] == j["id"]:
                return ws.batch.activity()
            return {}

        TransferDetails(self, self.store, j, nm, policy, activity).exec_()

    def draw_queue(self):
        self.refresh_monitor()
        jobs = self.store.jobs()
        self.clear_done.setEnabled(any(j["status"] == "Complete" for j in jobs))
        if self.failed_only.isChecked():
            jobs = [j for j in jobs if self.store.errors(j["id"])]
        self.queue_top.setText(
            f"{count_text(len(jobs), 'batch', 'batches')}  /  {parallel_limit(self.settings)} files per tab"
        )
        signature = (
            self.failed_only.isChecked(),
            tuple((j["id"], j["status"], self.owners.get(j["id"])) for j in jobs),
        )
        if signature != self.queue_key:
            self.queue_key = signature
            clear(self.queue_cards)
            self.queue_widgets = {}
            if not jobs:
                w = frame()
                l = QVBoxLayout(w)
                l.setContentsMargins(18, 18, 18, 18)
                if self.failed_only.isChecked():
                    l.addWidget(label("No failed transfers", "h2"))
                else:
                    l.addWidget(label("Your queue is empty", "h2"))
                    l.addWidget(
                        label(
                            "Upload or download a selection from the workspace.",
                            "muted",
                        )
                    )
                self.queue_cards.addWidget(w)
            for j in jobs:
                w = frame()
                col = QVBoxLayout(w)
                col.setContentsMargins(14, 10, 14, 10)
                col.setSpacing(5)
                row = QHBoxLayout()
                title = label(j["title"], "strong")
                title.setWordWrap(True)
                row.addWidget(title, 1)
                row.addWidget(
                    label(j["status"], "mint" if j["status"] == "Complete" else "micro")
                )
                ws = self.owners.get(j["id"])
                if ws and j["status"] == "Running":
                    row.addWidget(
                        button("Watch", lambda ws=ws: self.show_transfers(ws))
                    )
                row.addWidget(button("Details", lambda j=j: self.details(j)))
                if j["status"] == "Complete":
                    dismiss = button("×", lambda j=j: self.clear_history(j["id"]))
                    dismiss.setAccessibleName(
                        f"Remove {j['title']} from transfer history"
                    )
                    dismiss.setToolTip("Remove from transfer history")
                    dismiss.setFixedWidth(32)
                    row.addWidget(dismiss)
                else:
                    row.addWidget(
                        button(
                            "Queue",
                            lambda j=j: QueueDialog(self, self.store, j).exec_(),
                        )
                    )
                action = {
                    "Running": "Pause",
                    "Queued": "Pause",
                    "Paused": "Resume batch",
                    "Needs attention": "Retry failed",
                }.get(j["status"])
                if action:
                    control = button(action, lambda j=j: self.action(j))
                    if j["status"] in ("Paused", "Needs attention"):
                        control.setToolTip(
                            "Completed files stay completed. Partial files restart from the beginning."
                        )
                    row.addWidget(control)
                if j["status"] in ("Paused", "Needs attention"):
                    row.addWidget(button("Remove", lambda j=j: self.remove_job(j)))
                col.addLayout(row)
                p = self.profiles.get(j["profile"], {}).get(
                    "name", "Removed connection"
                )
                dest = j["dst"]
                if len(dest) > 64:
                    dest = "…" + dest[-60:]
                route = label(
                    f"{j['direction']}  ·  {ws.name if ws else p}    →    {dest}",
                    "micro",
                )
                route.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                route.setToolTip(f"From {j['src']}\nTo {j['dst']}")
                col.addWidget(route)
                errors = self.store.errors(j["id"])
                if errors:
                    first = errors[0]
                    reason = label(f"{first['rel']}  ·  {first['error']}", "warning")
                    reason.setWordWrap(True)
                    col.addWidget(reason)
                status = label("", "muted")
                status.setWordWrap(True)
                col.addWidget(status)
                self.queue_widgets[j["id"]] = status
                self.queue_cards.addWidget(w)
                self.update_summary(j)
        for ws in self.workspaces:
            if ws.batch and ws.batch.job["id"] in self.queue_widgets:
                self.update_summary(ws.batch.job)

    def update_summary(self, j):
        ws = self.owners.get(j["id"])
        if ws and ws.batch and ws.batch.job["id"] == j["id"]:
            text = ws.summary
            live = [row[0] for row in ws.activity.values() if row[3] == "working"]
            if live:
                text += f"\n{fmt(int(ws.series.rate))}/s   ·   {len(live)} active   ·   {live[0]}"
            elif ws.scanning:
                text += f"\nScanning   ·   {ws.scanning}"
        else:
            text = progress_text(self.store, j, {})
        self.queue_widgets[j["id"]].setText(text)

    def closeEvent(self, event):
        if self.connecting:
            self.alert("Finish or cancel the connection prompt before closing.")
            event.ignore()
            return
        tabs = self.workspaces + self.retiring
        running = [ws for ws in tabs if ws.batch and ws.batch.thread.is_alive()]
        if running and not self.closing:
            if (
                QMessageBox.question(
                    self,
                    "Pause and quit",
                    "Pause transfers in all tabs and close PORT22? You can resume the queues next time.",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                event.ignore()
                return
        if not self.closing:
            self.closing = True
            self.timer.stop()
            self.prefs.discard()
            for ws in tabs:
                if ws.batch:
                    ws.batch.pause()
            for ws in self.workspaces:
                ws.session.close()
        if running:
            event.ignore()
            QTimer.singleShot(150, self.close)
            return
        event.accept()


def application():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(["port22", *sys.argv[1:]])
    app.setApplicationName("port22")
    app.setApplicationVersion(VERSION)
    app.setApplicationDisplayName("PORT22")
    app.setDesktopFileName("port22")
    app.setStyle("Fusion")
    palette = app.palette()
    for role, col in (
        (QPalette.Window, BG),
        (QPalette.Base, "#14111b"),
        (QPalette.Text, "#f5f1ff"),
        (QPalette.WindowText, "#f5f1ff"),
        (QPalette.ButtonText, "#f5f1ff"),
        (QPalette.Button, "#241e2e"),
        (QPalette.Highlight, "#614a78"),
        (QPalette.HighlightedText, "#ffffff"),
    ):
        palette.setColor(role, QColor(col))
    app.setPalette(palette)
    app.setStyleSheet(STYLES)
    return app


def main():
    app = application()
    directory = data_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = QLockFile(str(directory / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        (directory / "activate").touch(mode=0o600)
        return 0
    window = Window(Store(directory))
    size = app.primaryScreen().availableGeometry()
    window.resize(
        min(window.width(), size.width() - 28), min(window.height(), size.height() - 50)
    )
    window.show()
    try:
        return app.exec_()
    finally:
        window.store.db.close()
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())
