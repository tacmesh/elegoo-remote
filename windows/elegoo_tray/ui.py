"""The panel that opens from the tray icon: one card per printer, plus settings."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPainterPath, QPalette,
                           QPixmap)
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QCheckBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from . import winutil
from .camera import INLINE, OFF, WINDOW, CameraState, stream_status
from .store import GREEN, ORANGE, RED, Printer, PrinterConfig, PrinterStore

WIDTH = 340

# Code points in Segoe Fluent Icons (Windows 11) and Segoe MDL2 Assets (Windows 10).
PLAY, PAUSE, STOP, VIDEO, FULL_SCREEN, ADD, WAIT = "", "", "", "", "", "", ""
CHEVRON_RIGHT, CHEVRON_DOWN = "", ""


def text_color() -> QColor:
    return QApplication.palette().color(QPalette.ColorRole.WindowText)


def rgba(color: QColor | str, alpha: float) -> str:
    c = QColor(color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.3f})"


def glyph_font() -> str:
    return "Segoe Fluent Icons" if "Segoe Fluent Icons" in QFontDatabase.families() else "Segoe MDL2 Assets"


def glyph_icon(glyph: str, color: QColor | str) -> QIcon:
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    font = QFont(glyph_font())
    font.setPixelSize(40)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
    painter.end()
    return QIcon(pixmap)


def dot_icon(color: str) -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(6, 6, 20, 20)
    painter.end()
    return QIcon(pixmap)


def make_label(text: str = "", size: int = 0, bold: bool = False, secondary: bool = False, wrap: bool = False,
               color: str = "") -> QLabel:
    """`size` is in points relative to the application font."""
    label = QLabel(text)
    font = label.font()
    font.setPointSize(font.pointSize() + size)
    font.setBold(bold)
    label.setFont(font)
    label.setWordWrap(wrap)
    if color or secondary:
        label.setStyleSheet(f"color: {color or rgba(text_color(), 0.62)};")
    return label


def separator() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {rgba(text_color(), 0.14)};")
    return line


def row(*items, spacing: int = 6) -> QHBoxLayout:
    """Widgets in a row; `None` is a stretch."""
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for item in items:
        if item is None:
            layout.addStretch(1)
        else:
            layout.addWidget(item)
    return layout


def column(parent: QWidget | None = None, spacing: int = 6) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    return layout


class PanelButton(QPushButton):
    """Button look used throughout the panel: a soft fill that brightens under the pointer and when pressed.
    `flat` buttons (Settings, Printer info, Quit) have no fill until hovered."""

    def __init__(self, text: str = "", glyph: str = "", tint: str = "", flat: bool = False):
        super().__init__(text)
        self._look = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(13, 13))
        self.set_look(glyph, tint, flat)

    def set_look(self, glyph: str = "", tint: str = "", flat: bool = False, dot: str = "") -> None:
        if (glyph, tint, flat, dot) == self._look:
            return
        self._look = (glyph, tint, flat, dot)
        color = QColor(tint) if tint else text_color()
        strength = 1.0 if tint else 0.6

        def fill(alpha: float) -> str:
            return rgba(color, alpha * strength)

        self.setStyleSheet(
            f"QPushButton {{ border: none; border-radius: 6px; padding: 4px 8px; text-align: left;"
            f" color: {color.name()}; background: {fill(0 if flat else 0.13)}; }}"
            f"QPushButton:hover {{ background: {fill(0.26)}; }}"
            f"QPushButton:pressed {{ background: {fill(0.38)}; }}"
            f"QPushButton:disabled {{ color: {rgba(color, 0.4)}; background: {fill(0 if flat else 0.06)}; }}")
        self.setIcon(dot_icon(dot) if dot else glyph_icon(glyph, color) if glyph else QIcon())


class Dot(QWidget):
    def __init__(self, diameter: int = 9):
        super().__init__()
        self._color = QColor("gray")
        self.setFixedSize(diameter, diameter)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(self.rect())


class ProgressBar(QWidget):
    def __init__(self):
        super().__init__()
        self._fraction, self._color = 0.0, QColor("gray")
        self.setFixedHeight(6)

    def set_value(self, fraction: float, color: str) -> None:
        self._fraction, self._color = fraction, QColor(color)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        track = QColor(text_color())
        track.setAlphaF(0.12)
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(self.rect()), 3, 3)
        painter.setBrush(self._color)
        painter.drawRoundedRect(QRectF(0, 0, max(6.0, self.width() * self._fraction), self.height()), 3, 3)


class ElidedLabel(QLabel):
    """One line that shortens in the middle instead of widening the panel; the tooltip has the full text."""

    def __init__(self, size: int = 0):
        super().__init__()
        font = self.font()
        font.setPointSize(font.pointSize() + size)
        self.setFont(font)
        self._full = ""

    def setText(self, text: str) -> None:
        if text != self._full:
            self._full = text
            self.setToolTip(text)
            self.update()

    def minimumSizeHint(self) -> QSize:
        return QSize(20, self.fontMetrics().height())

    def sizeHint(self) -> QSize:
        return QSize(min(self.fontMetrics().horizontalAdvance(self._full), 2000), self.fontMetrics().height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


def rounded(pixmap: QPixmap, radius: float) -> QPixmap:
    result = QPixmap(pixmap.size())
    result.setDevicePixelRatio(pixmap.devicePixelRatio())
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, pixmap.width() / pixmap.devicePixelRatio(),
                               pixmap.height() / pixmap.devicePixelRatio()), radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, pixmap)
    painter.end()
    return result


class Card(QWidget):
    """Status, progress and controls for one printer. Built once and updated in place."""

    def __init__(self, printer: Printer, cam: CameraState, open_model, open_camera):
        super().__init__()
        self.printer, self.cam = printer, cam
        self._open_model, self._open_camera = open_model, open_camera
        self._thumbnail_source = None
        self._info_rows: list[tuple[str, str]] = []
        self._source_buttons: list[PanelButton] = []
        layout = column(self, spacing=10)

        self.dot = Dot()
        self.name = ElidedLabel(size=1)
        font = self.name.font()
        font.setBold(True)
        self.name.setFont(font)
        self.state = make_label(secondary=True)
        header = row(self.dot, self.name, self.state, spacing=7)
        header.setStretch(1, 1)
        layout.addLayout(header)

        self.offline = make_label(secondary=True, wrap=True)
        layout.addWidget(self.offline)

        self.online_box = QWidget()
        online = column(self.online_box, spacing=10)
        layout.addWidget(self.online_box)
        online.addWidget(self._build_progress())
        online.addWidget(self._build_confirmation())
        online.addWidget(self._build_controls())
        online.addWidget(self._build_camera())

        self.action_message = make_label(size=-1, secondary=True, wrap=True)
        layout.addWidget(self.action_message)

        self.info_box = QWidget()
        info = column(self.info_box, spacing=6)
        info.addWidget(separator())
        self.info_toggle = PanelButton("Printer info", CHEVRON_RIGHT, flat=True)
        self.info_toggle.clicked.connect(lambda: printer.set_show_info(not printer.show_info))
        info.addLayout(row(self.info_toggle, None))
        self.info_grid_box = QWidget()
        self.info_grid = QGridLayout(self.info_grid_box)
        self.info_grid.setContentsMargins(8, 0, 0, 0)
        self.info_grid.setHorizontalSpacing(10)
        self.info_grid.setVerticalSpacing(3)
        self.info_grid.setColumnStretch(1, 1)
        info.addWidget(self.info_grid_box)
        layout.addWidget(self.info_box)

    def _build_progress(self) -> QWidget:
        box = QWidget()
        layout = column(box)
        self.job_box = QWidget()
        self.thumbnail = QPushButton()
        self.thumbnail.setCursor(Qt.CursorShape.PointingHandCursor)
        self.thumbnail.setToolTip("Open the large, rotatable view")
        self.thumbnail.setStyleSheet("QPushButton { border: none; padding: 0; background: transparent; }")
        self.thumbnail.clicked.connect(lambda: self._open_model(self.printer))
        self.filename = ElidedLabel(size=-1)
        self.summary = make_label(size=-1, secondary=True)
        texts = column(spacing=3)
        texts.addWidget(self.filename)
        texts.addWidget(self.summary)
        texts.addStretch(1)
        job = QHBoxLayout(self.job_box)
        job.setContentsMargins(0, 0, 0, 0)
        job.setSpacing(10)
        job.addWidget(self.thumbnail)
        job.addLayout(texts, 1)
        layout.addWidget(self.job_box)

        self.bar = ProgressBar()
        layout.addWidget(self.bar)
        self.percent = make_label(bold=True)
        self.remaining = make_label()
        layout.addLayout(row(self.percent, None, self.remaining))
        self.layer = make_label(size=-1, secondary=True)
        self.uv = make_label(size=-1, secondary=True)
        layout.addLayout(row(self.layer, None, self.uv))
        self.error = make_label(color=RED)
        layout.addWidget(self.error)
        return box

    def _build_confirmation(self) -> QWidget:
        """Replaces the control row until the user confirms or cancels."""
        self.confirm_box = QFrame()
        self.confirm_box.setObjectName("confirm")
        layout = QVBoxLayout(self.confirm_box)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.confirm_title = make_label(bold=True)
        self.confirm_text = make_label(size=-1, secondary=True, wrap=True)
        cancel = PanelButton("Cancel")
        cancel.clicked.connect(lambda: self.printer.ask(None))
        self.confirm_button = PanelButton()
        self.confirm_button.clicked.connect(self.printer.confirm_pending)
        layout.addWidget(self.confirm_title)
        layout.addWidget(self.confirm_text)
        layout.addLayout(row(cancel, None, self.confirm_button))
        return self.confirm_box

    def _build_controls(self) -> QWidget:
        self.controls_box = QWidget()
        self.resume = PanelButton("Resume", PLAY, GREEN)
        self.resume.clicked.connect(self.printer.resume)
        # The printer finishes the layer and lifts before it reports Paused; Resume appears then.
        self.pausing = PanelButton("Pausing…", WAIT, ORANGE)
        self.pausing.setEnabled(False)
        self.pause = PanelButton("Pause", PAUSE, ORANGE)
        self.pause.clicked.connect(lambda: self.printer.ask("pause"))
        self.stop = PanelButton("Stop", STOP, RED)
        self.stop.clicked.connect(lambda: self.printer.ask("stop"))
        self.camera = PanelButton("Camera", VIDEO)
        self.camera.clicked.connect(self._toggle_camera)
        layout = row(self.resume, self.pausing, self.pause, self.stop, None, self.camera)
        self.controls_box.setLayout(layout)
        return self.controls_box

    def _build_camera(self) -> QWidget:
        self.camera_box = QWidget()
        layout = column(self.camera_box)
        self.video = QVideoWidget()
        self.video.setFixedHeight(164)
        layout.addWidget(self.video)
        self.sources = row(spacing=2)
        self.camera_status = make_label(size=-1, secondary=True, wrap=True)
        full_screen = PanelButton("Full screen", FULL_SCREEN)
        full_screen.clicked.connect(self._open_camera)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.addLayout(self.sources)
        bottom.addWidget(self.camera_status, 1)
        bottom.addWidget(full_screen)
        layout.addLayout(bottom)
        return self.camera_box

    def _toggle_camera(self) -> None:
        cam = self.cam
        showing = cam.printer_id == self.printer.id and cam.mode != OFF
        if showing and cam.mode == WINDOW:
            # Already playing in the external window: bring it forward.
            self._open_camera()
        elif showing:
            cam.unload()
            cam.set_mode(OFF)
        else:
            cam.show(self.printer.id)

    def _select_source(self, index: int) -> None:
        self.cam.source = index
        self.cam.start(self.printer.camera_url(index), self.video, force=True)

    def refresh(self) -> None:
        p, s, cam = self.printer, self.printer.status, self.cam
        self.dot.set_color(p.color)
        self.name.setText(p.display_name)
        self.state.setText(s.state_name if p.online else "Offline")
        self.offline.setVisible(not p.online)
        self.offline.setText(p.offline_reason)
        self.online_box.setVisible(p.online)
        self.action_message.setVisible(bool(p.last_action_message))
        self.action_message.setText(p.last_action_message)

        self.job_box.setVisible(bool(s.filename))
        self.filename.setText(s.filename)
        self.summary.setVisible(bool(p.job_summary))
        self.summary.setText(p.job_summary)
        if p.thumbnail is not self._thumbnail_source:
            self._thumbnail_source = p.thumbnail
            self.thumbnail.setVisible(p.thumbnail is not None)
            if p.thumbnail is not None:
                ratio = self.devicePixelRatioF()
                pixmap = QPixmap.fromImage(p.thumbnail).scaledToWidth(
                    int(96 * ratio), Qt.TransformationMode.SmoothTransformation)
                pixmap.setDevicePixelRatio(ratio)
                size = QSize(96, round(pixmap.height() / ratio))
                self.thumbnail.setIcon(QIcon(rounded(pixmap, 6)))
                self.thumbnail.setIconSize(size)
                self.thumbnail.setFixedSize(size)
        elif p.thumbnail is None:
            self.thumbnail.setVisible(False)
        self.bar.set_value(s.fraction, p.color)
        self.percent.setText(f"{s.percent}%")
        self.remaining.setText(f"{s.remaining} left" if s.is_active else "")
        self.layer.setText(f"Layer {s.current_layer} / {s.total_layer}")
        self.uv.setText(f"UV {s.uv_temp:.1f} °C")
        self.error.setVisible(s.error_number != 0)
        self.error.setText(f"⚠ Error code {s.error_number}")

        pending = p.pending_action
        self.confirm_box.setVisible(pending is not None)
        self.controls_box.setVisible(pending is None)
        if pending is not None:
            stop = pending == "stop"
            tint = RED if stop else ORANGE
            self.confirm_box.setStyleSheet(f"#confirm {{ background: {rgba(tint, 0.10)}; border-radius: 8px; }}")
            self.confirm_title.setText("Stop and cancel this print?" if stop else "Pause this print?")
            self.confirm_text.setText(
                "This cannot be undone." if stop else
                "The printer finishes the current layer and lifts the plate. You can resume afterwards.")
            self.confirm_button.setText("Stop print" if stop else "Pause print")
            self.confirm_button.set_look(STOP if stop else PAUSE, tint)
        running = s.is_active and s.status != 7
        self.resume.setVisible(s.is_paused)
        self.pausing.setVisible(s.status == 5)
        self.pause.setVisible(running and s.status not in (5, 6))
        self.stop.setVisible(running)
        for button in (self.resume, self.pause, self.stop, self.camera):
            button.setEnabled(not p.busy)

        showing = cam.printer_id == p.id and cam.mode != OFF
        self.camera.setVisible(bool(p.cameras))
        self.camera.setText("Hide camera" if showing and cam.mode == INLINE else "Camera")
        self.camera_box.setVisible(showing and cam.mode == INLINE)
        if self.camera_box.isVisible():
            self._refresh_sources()
            text, warning = stream_status(cam, p)
            self.camera_status.setText(text)
            self.camera_status.setStyleSheet(f"color: {RED if warning else rgba(text_color(), 0.62)};")
            cam.start(p.camera_url(cam.source), self.video)

        rows = p.info if p.online else []
        self.info_box.setVisible(bool(rows))
        self.info_toggle.set_look(CHEVRON_DOWN if p.show_info else CHEVRON_RIGHT, flat=True)
        self.info_grid_box.setVisible(p.show_info)
        if p.show_info and rows != self._info_rows:
            self._info_rows = rows
            while self.info_grid.count():
                self.info_grid.takeAt(0).widget().deleteLater()
            for index, (label, value) in enumerate(rows):
                text = make_label(value, size=-1, wrap=True)
                text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self.info_grid.addWidget(make_label(label, size=-1, secondary=True), index, 0,
                                         Qt.AlignmentFlag.AlignTop)
                self.info_grid.addWidget(text, index, 1)

    def _refresh_sources(self) -> None:
        """Switch between a printer's streams; absent when it has only one."""
        cameras = self.printer.cameras if len(self.printer.cameras) > 1 else []
        if len(self._source_buttons) != len(cameras):
            for button in self._source_buttons:
                button.deleteLater()
            self._source_buttons = []
            for index, (label, _) in enumerate(cameras):
                button = PanelButton(label)
                button.clicked.connect(lambda _=False, i=index: self._select_source(i))
                self.sources.addWidget(button)
                self._source_buttons.append(button)
        for index, button in enumerate(self._source_buttons):
            button.set_look(flat=index != self.cam.source)


class SettingsSection(QWidget):
    FIELDS = (("name", "Name", "Optional"), ("host", "Host", "IP of the printer or its proxy"),
              ("mainboardID", "Mainboard ID", "Use Detect"), ("camera", "Camera", "HLS URL, optional"),
              ("camera2", "Camera 2", "Second stream URL, optional"))

    def __init__(self, store: PrinterStore):
        super().__init__()
        self.store = store
        self.drafts: list[PrinterConfig] = [c.copy() for c in store.configs]
        self._expanded: set[str] = set()
        self._note = ""
        layout = column(self, spacing=8)
        self.drafts_box = QWidget()
        self.drafts_layout = column(self.drafts_box, spacing=4)
        layout.addWidget(self.drafts_box)
        add = PanelButton("Add printer", ADD)
        add.clicked.connect(self._add)
        self.apply_button = PanelButton("Apply")
        self.apply_button.clicked.connect(self._apply)
        layout.addLayout(row(add, None, self.apply_button))
        layout.addWidget(separator())
        self.login = QCheckBox("Launch at login")
        self.login.setChecked(winutil.launch_at_login())
        self.login.toggled.connect(self._set_login)
        layout.addWidget(self.login)
        self.capture = QCheckBox()
        self.capture.setChecked(store.capture_uploads)
        self.capture.toggled.connect(self._set_capture)
        layout.addWidget(self.capture)
        self.note = make_label(size=-1, secondary=True, wrap=True)
        self.capture_state = make_label(size=-1, secondary=True, wrap=True)
        self.relay = make_label(size=-1, secondary=True, wrap=True)
        for label in (self.note, self.capture_state, self.relay):
            layout.addWidget(label)
        store.detected.connect(self._detected)
        self._rebuild()
        self.refresh()

    def sync(self) -> None:
        """Takes over the store's printers after they were applied."""
        self.drafts = [c.copy() for c in self.store.configs]
        self._rebuild()
        self.refresh()

    def refresh(self) -> None:
        store = self.store
        self.apply_button.setEnabled(self.drafts != store.configs)
        # Capture can only stand in for one printer: clients always connect to port 3030 on one local address.
        target = store.printers[0].display_name if len(store.printers) > 1 else "the printer"
        self.capture.setText(f"Keep a copy of files sent to {target}")
        self.note.setVisible(bool(self._note))
        self.note.setText(self._note)
        self.capture_state.setVisible(bool(store.capture_state))
        self.capture_state.setText(store.capture_state)
        self.relay.setText(f"Discovery relay listening on UDP {store.relay_port}" if store.relay_bound
                           else f"⚠ Discovery relay off: UDP {store.relay_port} is in use")

    def _set_note(self, text: str) -> None:
        self._note = text
        self.refresh()

    def _rebuild(self) -> None:
        while self.drafts_layout.count():
            self.drafts_layout.takeAt(0).widget().deleteLater()
        for draft in self.drafts:
            self.drafts_layout.addWidget(self._draft_widget(draft))

    def _title(self, draft: PrinterConfig) -> str:
        return draft.name or draft.host or "New printer"

    def _draft_widget(self, draft: PrinterConfig) -> QWidget:
        box = QWidget()
        layout = column(box, spacing=4)
        open_ = draft.id in self._expanded
        header = PanelButton(self._title(draft), CHEVRON_DOWN if open_ else CHEVRON_RIGHT, flat=True)
        header.clicked.connect(lambda: self._toggle(draft))
        layout.addWidget(header)
        if not open_:
            return box
        form = QFormLayout()
        form.setContentsMargins(8, 0, 0, 4)
        form.setVerticalSpacing(5)
        detect = PanelButton("Detect ID")
        detect.setEnabled(bool(draft.host.strip()))
        for key, label, hint in self.FIELDS:
            edit = QLineEdit(getattr(draft, key))
            edit.setPlaceholderText(hint)

            def edited(text, key=key):
                setattr(draft, key, text)
                header.setText(self._title(draft))
                detect.setEnabled(bool(draft.host.strip()))
                self.refresh()

            edit.textEdited.connect(edited)
            form.addRow(make_label(label, size=-1, secondary=True), edit)
        detect.clicked.connect(lambda: self._detect(draft))
        remove = PanelButton("Remove", tint=RED)
        remove.clicked.connect(lambda: self._remove(draft))
        buttons = row(detect, None, remove)
        buttons.setContentsMargins(8, 0, 0, 4)
        layout.addLayout(form)
        layout.addLayout(buttons)
        return box

    def _toggle(self, draft: PrinterConfig) -> None:
        self._expanded ^= {draft.id}
        self._rebuild()

    def _add(self) -> None:
        draft = PrinterConfig()
        self.drafts.append(draft)
        self._expanded.add(draft.id)
        self._rebuild()
        self.refresh()

    def _remove(self, draft: PrinterConfig) -> None:
        self.drafts = [d for d in self.drafts if d.id != draft.id]
        self._rebuild()
        self.refresh()

    def _apply(self) -> None:
        for draft in self.drafts:
            draft.host, draft.mainboardID = draft.host.strip(), draft.mainboardID.strip()
        self.drafts = [d for d in self.drafts if d.host]
        self._note = "Restart ChituManager to see new printers." if len(self.drafts) > 1 else ""
        # The store's list_changed signal brings the drafts back through sync().
        self.store.apply(self.drafts)

    def _detect(self, draft: PrinterConfig) -> None:
        self._set_note(f"Asking {draft.host.strip()}…")
        self.store.detect(draft.id, draft.host.strip())

    def _detected(self, token: str, found) -> None:
        draft = next((d for d in self.drafts if d.id == token), None)
        if draft is None:
            return
        if found is None:
            self._set_note(f"No discovery reply from {draft.host}")
            return
        draft.mainboardID = found[0]
        draft.name = draft.name or found[1]
        self._note = f"Found {found[1] or found[0]}"
        self._rebuild()
        self.refresh()

    def _set_login(self, on: bool) -> None:
        try:
            winutil.set_launch_at_login(on)
        except OSError as e:
            self._set_note(e.strerror or str(e))
            self.login.blockSignals(True)
            self.login.setChecked(winutil.launch_at_login())
            self.login.blockSignals(False)

    def _set_capture(self, on: bool) -> None:
        self._note = "Restart ChituManager so it finds the printer again."
        self.store.set_capture_uploads(on)


class Panel(QWidget):
    """Frameless window anchored above the tray icon. It closes when it loses focus, like a system flyout."""

    def __init__(self, store: PrinterStore, cam: CameraState, tray_geometry, open_model, open_camera,
                 pinned: bool = False):
        super().__init__()
        self.store, self.cam = store, cam
        self._tray_geometry, self._open_model, self._open_camera = tray_geometry, open_model, open_camera
        # A pinned panel is an ordinary window that stays open (used for screenshots and `--show`).
        self.pinned = pinned
        self.selected: str | None = None
        self.show_settings = False
        self.hidden_at = 0.0
        self._fit_queued = False
        self.setWindowTitle("Elegoo Printer")
        if not pinned:
            self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowStaysOnTopHint)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        column(self).addWidget(self.scroll)
        self.content: QWidget | None = None
        self.cards: dict[str, Card] = {}
        self.build()
        store.changed.connect(self.refresh)
        store.list_changed.connect(self._printers_changed)
        cam.changed.connect(self.refresh)
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _: self.build())
        winutil.round_corners(self)

    def build(self) -> None:
        """Creates the whole content. Runs again when the system switches between light and dark."""
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        self.empty = make_label("No printers yet. Add one in Settings.", secondary=True)
        layout.addWidget(self.empty)
        self.tabs_box = QWidget()
        self.tabs_layout = row(spacing=4)
        self.tabs_box.setLayout(self.tabs_layout)
        layout.addWidget(self.tabs_box)
        self.cards_box = QWidget()
        self.cards_layout = column(self.cards_box)
        layout.addWidget(self.cards_box)
        self.cards_separator = separator()
        layout.addWidget(self.cards_separator)
        self.settings_toggle = PanelButton("Settings", flat=True)
        self.settings_toggle.clicked.connect(self._toggle_settings)
        quit_button = PanelButton("Quit", flat=True)
        quit_button.clicked.connect(QApplication.quit)
        layout.addLayout(row(self.settings_toggle, None, quit_button))
        self.settings = SettingsSection(self.store)
        layout.addWidget(self.settings)
        layout.addStretch(1)
        content.installEventFilter(self)
        self.content = content
        self.scroll.setWidget(content)  # deletes the previous content
        self._build_cards()

    def _build_cards(self) -> None:
        for layout in (self.tabs_layout, self.cards_layout):
            while layout.count():
                item = layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
        self.cards, self.tabs = {}, {}
        for printer in self.store.printers:
            card = Card(printer, self.cam, self._show_model, self._open_camera)
            self.cards[printer.id] = card
            self.cards_layout.addWidget(card)
            tab = PanelButton()
            tab.clicked.connect(lambda _=False, p=printer: self.select(p.id))
            self.tabs[printer.id] = tab
            self.tabs_layout.addWidget(tab)
        self.tabs_layout.addStretch(1)
        self.refresh(force=True)

    def _printers_changed(self) -> None:
        self.settings.sync()
        self._build_cards()

    @property
    def current(self) -> Printer | None:
        return self.store.printer(self.selected) or (self.store.printers or [None])[0]

    def select(self, printer_id: str) -> None:
        self.selected = printer_id
        if self.cam.mode == INLINE and self.cam.printer_id != printer_id:
            # The other card's video is no longer on screen; free the printer's stream slot.
            self.cam.unload()
        self.refresh()

    def _toggle_settings(self) -> None:
        self.show_settings = not self.show_settings
        self.refresh()

    def _show_model(self, printer: Printer) -> None:
        self.store.focused_printer_id = printer.id
        self._open_model()

    def refresh(self, force: bool = False) -> None:
        if not (self.isVisible() or force):
            return
        store, current = self.store, self.current
        self.empty.setVisible(not store.printers)
        self.tabs_box.setVisible(len(store.printers) > 1)
        self.cards_box.setVisible(current is not None)
        self.cards_separator.setVisible(current is not None)
        for printer in store.printers:
            card, tab = self.cards[printer.id], self.tabs[printer.id]
            card.setVisible(printer is current)
            if printer is current:
                card.refresh()
            active = printer.online and printer.status.is_active
            tab.setText(f"{printer.display_name}  {printer.status.percent}%" if active else printer.display_name)
            tab.set_look(flat=printer is not current, dot=printer.color)
        self.settings_toggle.set_look(CHEVRON_DOWN if self.show_settings else CHEVRON_RIGHT, flat=True)
        self.settings.setVisible(self.show_settings)
        if self.show_settings:
            self.settings.refresh()

    # Size and position follow the content.

    def eventFilter(self, watched, event) -> bool:
        if watched is self.content and event.type() == QEvent.Type.LayoutRequest and not self._fit_queued:
            self._fit_queued = True
            QTimer.singleShot(0, self.fit)
        return False

    def fit(self) -> None:
        self._fit_queued = False
        layout = self.content.layout()
        layout.activate()
        height = layout.totalHeightForWidth(WIDTH) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
        geometry = self._tray_geometry()
        screen = QGuiApplication.screenAt(geometry.center()) or QGuiApplication.primaryScreen()
        available = screen.availableGeometry()
        height = min(height, available.height() - 24)
        if self.pinned:
            self.setFixedSize(WIDTH, height)
            return
        x = geometry.center().x() - WIDTH // 2 if geometry.isValid() and not geometry.isEmpty() else available.right()
        x = max(available.left() + 12, min(x, available.right() - WIDTH - 12))
        self.setFixedSize(WIDTH, height)
        self.move(x, available.bottom() - height - 12)

    def popup(self) -> None:
        self.refresh(force=True)
        self.fit()
        self.show()
        self.raise_()
        self.activateWindow()
        self.refresh()

    def toggle(self) -> None:
        if self.isVisible():
            self.hide()
        # A click on the tray icon first takes the focus away, which already closed the panel.
        elif time.monotonic() - self.hidden_at > 0.3:
            self.popup()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.WindowDeactivate and not self.pinned:
            self.hide()
        return super().event(event)

    def hideEvent(self, event) -> None:
        self.hidden_at = time.monotonic()
        if self.cam.mode == INLINE:
            # Free the printer's stream slot; the card starts the stream again when the panel reopens.
            self.cam.unload()
        super().hideEvent(event)
