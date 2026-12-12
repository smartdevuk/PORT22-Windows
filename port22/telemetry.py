"""Payload throughput sampled from the SFTP worker pool."""

import time
from collections import deque
from html import escape
from math import ceil, log2

from PyQt5.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QScrollBar, QToolTip, QWidget
from widgets import fmt

WINDOW = 12.0


class Throughput:
    def __init__(self):
        self.reset(0.0)

    def reset(self, now):
        self.start = self.last = now
        self.total = self.rate = self.peak = 0
        self.samples = deque()
        self.active = {}
        self.running = True
        self.previous_total = 0
        self.interval = 0.5

    def sample(self, now, total, active, finished=False):
        dt = now - self.last
        self.active = active
        # User actions can tick the UI between timer events. Accumulate those bytes.
        if dt < 0.15 and not finished:
            return
        if dt > 0:
            self.previous_total = self.total
            self.interval = dt
            self.rate = max(0, total - self.total) / dt
            self.peak = max(self.peak, self.rate)
            self.samples.append((now, self.rate))
        while len(self.samples) > 1 and self.samples[1][0] < now - WINDOW:
            self.samples.popleft()
        self.total, self.last = total, max(self.last, now)
        self.running = not finished

    @property
    def average(self):
        return self.total / max(0.001, self.last - self.start)

    @property
    def elapsed(self):
        hours, seconds = divmod(int(max(0, self.last - self.start)), 3600)
        minutes, seconds = divmod(seconds, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def number(p, rect, value, size, colour, *, bold=False, align=Qt.AlignLeft):
    f = QFont("Consolas")
    f.setPixelSize(size)
    f.setBold(bold)
    p.setFont(f)
    p.setPen(QColor(colour))
    p.drawText(rect, align | Qt.AlignVCenter, value)


class Monitor(QWidget):
    """A low-refresh oscilloscope. Geometry, ticks and cursor use actual sample times."""

    def __init__(self, series):
        super().__init__()
        self.series = series
        self.motion = True
        self.direction = "Download"
        self.outcome = ""
        self.setMinimumSize(280, 96)
        self.resize(self.sizeHint())
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.update)
        self.setAccessibleName("Transfer throughput")

    def sizeHint(self):
        return QSize(400, 169)

    def display(self, direction, outcome, motion):
        self.direction, self.outcome, self.motion = direction, outcome, motion
        self.setVisible(True)
        speed = self.series.rate if self.series.running else self.series.average
        self.setAccessibleDescription(
            f"{direction}, {outcome or 'running'}, {fmt(int(speed))} per second, "
            f"{self.series.elapsed} elapsed, peak {fmt(int(self.series.peak))} per second"
        )
        self.sync_timer()
        self.update()

    def sync_timer(self):
        animate = (
            self.isVisible()
            and self.motion
            and self.series.running
            and self.series.rate > 0
        )
        if animate and not self.timer.isActive():
            self.timer.start()
        elif not animate:
            self.timer.stop()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_timer()

    def paintEvent(self, event):
        s = self.series
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        width = self.width()
        route = self.height() >= 128
        height = self.height() - (31 if route else 0)
        outer = QRectF(0.7, 0.7, width - 1.4, self.height() - 1.4)
        bg = QLinearGradient(0, 0, width, height)
        bg.setColorAt(0, QColor("#241b33"))
        bg.setColorAt(0.52, QColor("#15101f"))
        bg.setColorAt(1, QColor("#13111c"))
        p.setBrush(bg)
        p.setPen(QPen(QColor("#544263"), 1))
        p.drawRoundedRect(outer, 10, 10)
        bright = "#acffe1" if self.direction == "Download" else "#debbff"
        main = s.rate if s.running else s.average
        amount, unit = fmt(int(main)).split(" ")
        split = max(112, min(205, int(width * 0.35)))
        small = height < 132
        margin = 10 if width < 400 else 17
        top = 9 if small else 17
        number(
            p,
            QRectF(margin, top, split - margin - 4, 14),
            "↓ DOWNLOAD" if self.direction == "Download" else "↑ UPLOAD",
            12,
            bright,
            bold=True,
        )
        number(
            p,
            QRectF(
                margin - 2, 23 if small else 36, split - margin, 34 if small else 48
            ),
            amount,
            min(28 if small else 36, int((split - 2 * margin) / (0.56 * len(amount)))),
            "#f7f3ff",
            bold=True,
        )
        number(
            p,
            QRectF(margin, 54 if small else 87, split - margin - 4, 17),
            unit + "/s  " + ("LIVE" if s.running else "AVG"),
            12,
            "#d1bbeb",
        )
        if height >= 162:
            number(
                p,
                QRectF(margin, 113, split - margin - 4, 16),
                f"TIME  {s.elapsed}",
                11,
                "#c8b6d7",
            )
        if height >= 186 and s.running:
            number(
                p,
                QRectF(margin, 135, split - margin - 4, 16),
                f"AVG  {fmt(int(s.average))}/s",
                11,
                "#c8b6d7",
            )
        caption = f"{len(s.active)} active" if s.running else self.outcome
        number(
            p,
            QRectF(margin, height - 22, split - margin - 4, 14),
            caption,
            11 if split < 132 else 12,
            bright,
        )
        p.setPen(QPen(QColor("#47354f"), 1))
        p.drawLine(QPointF(split, 14), QPointF(split, height - 14))
        box = QRectF(
            split + margin,
            29 if small else 42,
            width - split - 2 * margin,
            height - (56 if small else 76),
        )
        number(
            p,
            QRectF(box.left(), top, box.width(), 16),
            "THROUGHPUT   /   12 s" if box.width() >= 295 else "LAST 12 s",
            12,
            "#d1c2df",
            bold=True,
        )
        if box.width() >= 198:
            number(
                p,
                QRectF(box.left(), top, box.width(), 16),
                f"PEAK  {fmt(int(s.peak))}/s",
                12,
                "#b5a5c6",
                align=Qt.AlignRight,
            )
        p.setPen(QPen(QColor("#382d45"), 1, Qt.DotLine))
        for n in range(4):
            y = box.top() + box.height() * n / 3
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
        for n in range(7):
            x = box.left() + box.width() * n / 6
            p.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
        samples = list(s.samples)
        now = s.last
        if self.timer.isActive():
            now += max(0, min(0.55, time.monotonic() - s.last))
        upper = 2 ** ceil(log2(max([1024] + [v for _, v in samples])))
        if samples:
            points = [
                QPointF(
                    box.right() - (now - t) * box.width() / WINDOW,
                    box.bottom() - min(v / upper, 1) * box.height(),
                )
                for t, v in samples
            ]
            p.save()
            p.setClipRect(box.adjusted(-0.5, -4, 4, 4))
            trace = QPainterPath(points[0])
            prev = points[0]
            for nxt in points[1:]:
                # Connect adjacent samples without overshooting either measured value.
                mid = (prev.x() + nxt.x()) / 2
                trace.cubicTo(QPointF(mid, prev.y()), QPointF(mid, nxt.y()), nxt)
                prev = nxt
            fill = QPainterPath(trace)
            fill.lineTo(prev.x(), box.bottom())
            fill.lineTo(points[0].x(), box.bottom())
            fill.closeSubpath()
            gradient = QLinearGradient(0, box.top(), 0, box.bottom())
            tint = QColor(bright)
            tint.setAlpha(66)
            gradient.setColorAt(0, tint)
            tint.setAlpha(4)
            gradient.setColorAt(1, tint)
            p.fillPath(fill, gradient)
            p.setBrush(Qt.NoBrush)
            for line_width, alpha in ((7, 17), (4, 38), (1.9, 240)):
                tint = QColor(bright)
                tint.setAlpha(alpha)
                p.setPen(
                    QPen(tint, line_width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                )
                p.drawPath(trace)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(bright))
            p.drawEllipse(prev, 3.1, 3.1)
            p.restore()
        if box.width() > 195:
            number(
                p,
                QRectF(box.left(), height - 22, box.width(), 14),
                "−12 s",
                11,
                "#aa99b9",
            )
        number(
            p,
            QRectF(box.left(), height - 22, box.width(), 14),
            f"{fmt(s.total)} transferred",
            11,
            "#c8b6d7",
            align=Qt.AlignRight,
        )
        if route:
            self.draw_route(p, bright)
        p.end()

    def draw_route(self, p, colour):
        w, y = self.width(), self.height() - 18
        number(p, QRectF(18, y - 10, 110, 20), "THIS PC", 11, "#c8b9d4")
        number(
            p,
            QRectF(w - 103, y - 10, 85, 20),
            "SSH SERVER",
            11,
            "#c8b9d4",
            align=Qt.AlignRight,
        )
        start, end = 80, w - 101
        p.setPen(QPen(QColor("#52405d"), 1))
        p.drawLine(QPointF(start, y), QPointF(end, y))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#9e7cbb"))
        for x in (start, end):
            p.drawEllipse(QPointF(x, y), 2.8, 2.8)
        s = self.series
        if not s.running or not s.rate:
            return
        travel = (
            min(1, max(0, (time.monotonic() - s.last) / max(0.001, s.interval)))
            if self.motion
            else 1
        )
        # The route advances one marker spacing for each 16 MiB of payload.
        amount = s.previous_total + (s.total - s.previous_total) * travel
        phase = (amount / (16 * 1024 * 1024)) % 1
        count = max(1, min(8, len(s.active)))
        reverse = self.direction == "Download"
        for i in range(count):
            r = (i + phase) / count
            x = start + (end - start) * (1 - r if reverse else r)
            tail = min(32, (end - start) / (count * 2))
            behind = min(end, x + tail) if reverse else max(start, x - tail)
            if abs(behind - x) > 1:
                grad = QLinearGradient(behind, y, x, y)
                clear = QColor(colour)
                clear.setAlpha(0)
                grad.setColorAt(0, clear)
                grad.setColorAt(1, QColor(colour))
                p.setPen(QPen(grad, 2.4))
                p.drawLine(QPointF(behind, y), QPointF(x, y))
            p.setPen(Qt.NoPen)
            tint = QColor(colour)
            tint.setAlpha(36)
            p.setBrush(tint)
            p.drawEllipse(QPointF(x, y), 5, 5)
            p.setBrush(QColor(colour))
            p.drawEllipse(QPointF(x, y), 2.1, 2.1)


class FileLanes(QWidget):
    """Resizable recent history. The live end always contains the working files."""

    HEADER = 26
    ROW = 27

    def __init__(self):
        super().__init__()
        self.tracks = {}
        self.keys = []
        self.states = {}
        self.offsets = {}
        self.scanning = None
        self.working = 0
        self.scroll = QScrollBar(Qt.Vertical, self)
        self.scroll.setAccessibleName("File activity history")
        self.scroll.setRange(0, 0)
        self.scroll.valueChanged.connect(self.describe)
        self.scroll.hide()
        self.sample_time = 0
        self.motion = True
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.animate)
        self.setAccessibleName("File activity")
        self.setMinimumSize(280, 96)
        self.resize(self.sizeHint())

    def sizeHint(self):
        return QSize(520, 30 + self.ROW * 4)

    @property
    def row_count(self):
        return max(1, round((self.height() - self.HEADER - 4) / self.ROW))

    @property
    def row_height(self):
        return (self.height() - self.HEADER - 4) / self.row_count

    def visible_keys(self):
        first = self.scroll.value()
        return self.keys[first : first + self.row_count]

    def set_files(self, active, now, motion, scanning=None):
        tracks = {}
        recent, working = [], []
        for key, (name, offset, size, state) in active.items():
            target = 1 if state == "done" else min(1, offset / size) if size else 0
            start = self.fraction(key, now) if key in self.tracks and motion else target
            tracks[key] = (name, start, target, size)
            (working if state == "working" else recent).append(key)
        anchor = self.keys[self.scroll.value()] if self.keys else None
        self.keys = recent + working
        self.working = len(working)
        self.states = {key: row[3] for key, row in active.items()}
        self.offsets = {key: row[1] for key, row in active.items()}
        self.scanning = scanning
        self.tracks = tracks
        self.sample_time = now
        self.motion = motion
        self.refresh_scroll(anchor)
        self.show()
        if (
            self.isVisible()
            and motion
            and any(abs(a - b) > 0.0001 for _, a, b, _ in tracks.values())
        ):
            self.timer.start()
        else:
            self.timer.stop()

    def refresh_scroll(self, anchor=None):
        follow = self.scroll.value() == self.scroll.maximum()
        self.scroll.setPageStep(self.row_count)
        self.scroll.setRange(0, max(0, len(self.keys) - self.row_count))
        self.scroll.setVisible(self.scroll.maximum() > 0)
        if follow:
            self.scroll.setValue(self.scroll.maximum())
        elif anchor in self.tracks:
            self.scroll.setValue(self.keys.index(anchor))
        self.describe()

    def file_info(self, key):
        name, _, target, size = self.tracks[key]
        state = self.states[key]
        status = f"{target:.0%}" if state == "working" else state.capitalize()
        return f"{name} · {fmt(self.offsets[key])} / {fmt(size)} · {status}"

    def describe(self):
        details = [self.file_info(key) for key in self.visible_keys()]
        if self.scanning:
            details.insert(0, f"Scanning {self.scanning}")
        self.setAccessibleDescription("\n".join(details))
        self.update()

    def resizeEvent(self, event):
        self.scroll.setGeometry(self.width() - 15, self.HEADER, 12, self.height() - 32)
        self.refresh_scroll()
        super().resizeEvent(event)

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            row = int((event.pos().y() - self.HEADER) // self.row_height)
            visible = self.visible_keys()
            if row < 0 and self.scanning:
                text = f"Scanning {self.scanning}"
            elif 0 <= row < len(visible):
                text = self.file_info(visible[row])
            else:
                QToolTip.hideText()
                return True
            QToolTip.showText(event.globalPos(), f"<qt>{escape(text)}</qt>", self)
            return True
        return super().event(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta and self.scroll.maximum():
            self.scroll.setValue(self.scroll.value() + (-1 if delta > 0 else 1))
            event.accept()
        else:
            super().wheelEvent(event)

    def fraction(self, key, now):
        _, start, target, _ = self.tracks[key]
        t = min(1, max(0, (now - self.sample_time) / 0.40))
        return start + (target - start) * t

    def animate(self):
        self.update()
        if time.monotonic() - self.sample_time >= 0.40:
            self.timer.stop()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        p.setBrush(QColor("#18131f"))
        p.setPen(QPen(QColor("#40334e"), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, self.height() - 1), 8, 8)
        number(p, QRectF(12, 1, 88, 24), "FILE ACTIVITY", 11, "#ccb6e5", bold=True)
        if self.scanning:
            width = w - 198
            path = p.fontMetrics().elidedText(self.scanning, Qt.ElideLeft, width - 36)
            number(p, QRectF(105, 1, width, 24), f"SCAN  {path}", 11, "#cbaeff")
        if self.keys:
            count = (
                f"{self.working} ACTIVE" if self.working else f"{len(self.keys)} RECENT"
            )
            number(
                p,
                QRectF(w - 88, 1, 76, 24),
                count,
                11,
                "#95efd4" if self.working else "#beadcd",
                bold=True,
                align=Qt.AlignRight,
            )
        else:
            text = "Scanning folders…" if self.scanning else "Waiting for files…"
            number(p, QRectF(12, 28, w - 24, 22), text, 11, "#ad9bbd")
        p.setPen(QPen(QColor("#352a41"), 1))
        p.drawLine(10, self.HEADER - 1, w - 10, self.HEADER - 1)
        now = time.monotonic()
        for i, key in enumerate(self.visible_keys()):
            self.draw_file(p, key, self.HEADER + i * self.row_height, now)
        p.end()

    def draw_file(self, p, key, row, now):
        name, _, target, size = self.tracks[key]
        state = self.states[key]
        active = state == "working"
        status = f"{target:.0%}" if active else state.capitalize()
        colour = {"working": "#9df6da", "failed": "#ffb9bb", "retry": "#ffdb9f"}.get(
            state, "#b7a9c7"
        )
        right = self.width() - (23 if self.scroll.maximum() else 12)
        wide = right >= 585
        centre = row + self.row_height / 2 - (0 if wide else 2)
        amount = fmt(self.offsets[key])
        total = fmt(size)
        if amount.split()[-1] == total.split()[-1]:
            amount = amount.split()[0]
        text = f"{amount} / {total}" if active else total
        number(
            p,
            QRectF(right - 53, centre - 9, 53, 18),
            status,
            11,
            colour,
            align=Qt.AlignRight,
        )
        end = right - (65 if wide else 53)
        number(
            p,
            QRectF(end - 139, centre - 9, 139, 18),
            text,
            11,
            "#c6b9d6",
            align=Qt.AlignRight,
        )
        if wide:
            limit = int(right * 0.44)
            bar = QRectF(limit + 15, centre - 2, right - 233 - limit, 4)
        else:
            limit = end - p.fontMetrics().horizontalAdvance(text) - 8
            bar = QRectF(12, row + self.row_height - 4, right - 12, 2)
        font = QFont("Consolas")
        font.setPixelSize(12)
        p.setFont(font)
        path = p.fontMetrics().elidedText(name, Qt.ElideLeft, limit - 12)
        number(
            p,
            QRectF(12, centre - 9, limit - 12, 18),
            path,
            12,
            "#f5f0fc" if active else "#b9afc8",
        )
        if wide or active:
            fraction = self.fraction(key, now) if self.motion else target
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#372b44"))
            p.drawRoundedRect(bar, 2, 2)
            if fraction:
                bar.setWidth(max(1, bar.width() * fraction))
                if active:
                    glow = QLinearGradient(bar.left(), 0, bar.right(), 0)
                    glow.setColorAt(0, QColor("#b791fc"))
                    glow.setColorAt(1, QColor("#91f2d0"))
                    p.setBrush(glow)
                else:
                    p.setBrush(QColor("#655079"))
                p.drawRoundedRect(bar, 2, 2)
