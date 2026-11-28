"""Camera playback: one player shared by the panel and the external window."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .store import Printer, PrinterStore

OFF, INLINE, WINDOW = "off", "inline", "window"


class CameraState(QObject):
    """The printer allows only two video clients, so one stream plays at a time and is dropped when not shown."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.player = QMediaPlayer(self)
        self.mode = OFF
        # Which printer's camera is showing, and which of its streams.
        self.printer_id: str | None = None
        self.source = 0
        self.failure = ""
        self._url = ""
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.setInterval(12000)
        self._watchdog.timeout.connect(self._check)
        self.player.errorOccurred.connect(self._error)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.changed.emit()

    def show(self, printer_id: str) -> None:
        """Starts showing a printer's main camera in its card; switching printers replaces the current stream."""
        self.unload()
        self.printer_id, self.source = printer_id, 0
        self.set_mode(INLINE)

    def start(self, url: str | None, output: QVideoWidget, force: bool = False) -> None:
        """Starts playback into `output`, or keeps the current stream if it is already loaded from the same URL."""
        self.player.setVideoOutput(output)
        if not url or not QUrl(url).isValid():
            self.failure = "Invalid camera address"
            self.changed.emit()
            return
        if not force and url == self._url:
            # Views call this on every refresh; a failed stream is only retried on request.
            return
        self.failure = ""
        self._url = url
        self.player.setSource(QUrl(url))
        self.player.play()
        self._watchdog.start()
        self.changed.emit()

    def unload(self) -> None:
        self._watchdog.stop()
        self._url = ""
        self.player.stop()
        self.player.setSource(QUrl())
        self.failure = ""
        self.changed.emit()

    def _error(self, _error, text: str) -> None:
        if self._url:
            self.failure = text or "Playback failed"
            self.changed.emit()

    def _check(self) -> None:
        # A missing or empty stream often produces no error at all; it just never starts.
        waiting = (QMediaPlayer.MediaStatus.NoMedia, QMediaPlayer.MediaStatus.LoadingMedia,
                   QMediaPlayer.MediaStatus.StalledMedia, QMediaPlayer.MediaStatus.InvalidMedia)
        if self._url and not self.failure and self.player.mediaStatus() in waiting:
            self.failure = "No video from the proxy yet"
            self.changed.emit()


def stream_status(cam: CameraState, printer: Printer) -> tuple[str, bool]:
    """Text under the video and whether it is a warning."""
    if cam.failure:
        return cam.failure, True
    if printer.video_streams:
        connected, allowed = printer.video_streams
        return f"Printer video streams: {connected} of {allowed}", connected > allowed
    return "", False


class CameraWindow(QWidget):
    """External camera window. Opens in full screen; Esc drops back to a normal window."""

    def __init__(self, store: PrinterStore, cam: CameraState):
        super().__init__()
        self.store, self.cam = store, cam
        self.setWindowTitle("Printer camera")
        self.resize(960, 600)
        self.video = QVideoWidget()
        self.video.setMinimumSize(480, 270)
        self.name = QLabel()
        self.name.setStyleSheet("font-weight: bold;")
        self.status = QLabel()
        self.sources = QHBoxLayout()
        self.sources.setSpacing(2)
        self._source_buttons: list[QPushButton] = []
        reload = QPushButton("Reload")
        reload.clicked.connect(lambda: self._play(force=True))
        to_panel = QPushButton("Show in panel")
        to_panel.clicked.connect(self._to_panel)
        self.browser = QPushButton("Open in browser")
        self.browser.clicked.connect(self._open_page)

        bar = QHBoxLayout()
        bar.setContentsMargins(8, 8, 8, 8)
        bar.addWidget(self.name)
        bar.addLayout(self.sources)
        bar.addWidget(self.status, 1)
        bar.addWidget(reload)
        bar.addWidget(to_panel)
        bar.addWidget(self.browser)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.video, 1)
        layout.addLayout(bar)

        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.showNormal)
        QShortcut(QKeySequence(Qt.Key.Key_F11), self, self._toggle_full_screen)
        cam.changed.connect(self.refresh)
        store.changed.connect(self.refresh)

    @property
    def printer(self) -> Printer | None:
        return self.store.printer(self.cam.printer_id)

    def open(self) -> None:
        self.cam.set_mode(WINDOW)
        if not self.isVisible():
            self.showFullScreen()
        self.raise_()
        self.activateWindow()
        self._play()

    def _play(self, force: bool = False) -> None:
        printer = self.printer
        if printer is not None:
            printer.refresh_attributes()
            self.cam.start(printer.camera_url(self.cam.source), self.video, force)

    def _toggle_full_screen(self) -> None:
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def refresh(self) -> None:
        printer = self.printer
        if not self.isVisible() or printer is None:
            return
        self.name.setText(printer.display_name)
        text, warning = stream_status(self.cam, printer)
        self.status.setText(text)
        self.status.setStyleSheet("color: #ff3b30;" if warning else "")
        self.browser.setVisible(self.cam.source == 0 and printer.camera_page_url is not None)
        cameras = printer.cameras
        if len(self._source_buttons) != (len(cameras) if len(cameras) > 1 else 0):
            for button in self._source_buttons:
                button.deleteLater()
            self._source_buttons = []
            for index, (label, _) in enumerate(cameras if len(cameras) > 1 else []):
                button = QPushButton(label, checkable=True)
                button.clicked.connect(lambda _=False, i=index: self._select(i))
                self.sources.addWidget(button)
                self._source_buttons.append(button)
        for index, button in enumerate(self._source_buttons):
            button.setChecked(index == self.cam.source)

    def _select(self, index: int) -> None:
        self.cam.source = index
        self._play(force=True)

    def _to_panel(self) -> None:
        # The panel starts the stream again the next time it shows this printer's card.
        self.cam.unload()
        self.cam.set_mode(INLINE)
        self.hide()

    def _open_page(self) -> None:
        printer = self.printer
        if printer is not None and printer.camera_page_url:
            QDesktopServices.openUrl(QUrl(printer.camera_page_url))

    def closeEvent(self, event) -> None:
        # Free the printer's stream slot.
        if self.cam.mode == WINDOW:
            self.cam.mode = OFF
            self.cam.unload()
        super().closeEvent(event)
