"""Entry point: tray icon, panel and windows."""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .camera import CameraState, CameraWindow
from .model import ModelWindow
from .store import GRAY, PrinterConfig, PrinterStore
from .ui import Panel


def tray_icon(fraction: float, color: str) -> QIcon:
    """A ring that fills with the print's progress; a dot when nothing is printing."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    box = QRectF(8, 8, 48, 48)
    painter.setPen(QPen(QColor(128, 128, 128, 150), 9))
    painter.drawEllipse(box)
    if fraction > 0:
        pen = QPen(QColor(color), 9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(box, 90 * 16, -int(360 * 16 * fraction))
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(22, 22, 20, 20))
    painter.end()
    return QIcon(pixmap)


def configure_logging() -> None:
    # Started with pythonw there is no console, so the log goes to a file.
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "elegoo-bridge"
    folder.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(folder / "app.log", maxBytes=500_000, backupCount=1, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", handlers=handlers)


def parse_arguments() -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="printer_tray", description="Tray app for Elegoo SDCP resin printers.")
    ap.add_argument("--show", action="store_true", help="open the panel as an ordinary window at start")
    # The rest is for demos and tests; nothing given here is saved.
    ap.add_argument("--printers", metavar="JSON", help='printer list replacing the saved one, e.g. '
                    '\'[{"host": "127.0.0.1:3031", "mainboardID": "mock000000000001"}]\'')
    ap.add_argument("--relay-port", type=int, default=3000, help="UDP port of the discovery relay")
    ap.add_argument("--capture-port", type=int, default=3030, help="local TCP port of upload capture")
    ap.add_argument("--upstream-port", type=int, default=3030, help="printer port that upload capture forwards to")
    ap.add_argument("--screenshots", metavar="FOLDER", help="save pictures of the panel and quit")
    return ap.parse_args()


def main() -> int:
    args = parse_arguments()
    configure_logging()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Elegoo Printer")
    app.setQuitOnLastWindowClosed(False)

    # Two instances would fight over the discovery and capture ports.
    lock = QLockFile(str(Path(os.environ.get("TEMP", ".")) / "elegoo-printer-tray.lock"))
    if not args.screenshots and not lock.tryLock(100):
        logging.info("already running")
        return 0

    configs = None
    if args.printers:
        configs = [PrinterConfig.from_json(p) for p in json.loads(args.printers)]
    store = PrinterStore(configs, relay_port=args.relay_port, capture_port=args.capture_port,
                         upstream_port=args.upstream_port)
    cam = CameraState()
    tray = QSystemTrayIcon(tray_icon(0, GRAY))
    model_window = ModelWindow(store)
    camera_window = CameraWindow(store, cam)
    panel = Panel(store, cam, tray.geometry, model_window.open, camera_window.open,
                  pinned=args.show or bool(args.screenshots))

    def update_tray() -> None:
        leading = store.leading
        active = leading is not None and leading.status.is_active
        tray.setIcon(tray_icon(max(leading.status.fraction, 0.02) if active else 0, leading.color if leading else GRAY))
        tray.setToolTip(f"Elegoo Printer: {store.title}")

    def activated(reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            panel.popup() if panel.pinned else panel.toggle()

    menu = QMenu()
    menu.addAction("Open", panel.popup)
    menu.addAction("Quit", app.quit)
    tray.setContextMenu(menu)
    tray.activated.connect(activated)
    store.changed.connect(update_tray)
    store.list_changed.connect(update_tray)
    store.notification.connect(lambda title, name, body: tray.showMessage(
        title, f"{name}\n{body}" if body else name, QSystemTrayIcon.MessageIcon.Information, 10000))
    update_tray()
    tray.show()

    if args.screenshots:
        take_screenshots(app, panel, model_window, Path(args.screenshots))
    elif args.show or not store.printers:
        # A first run opens the panel, because Windows hides new tray icons in the overflow menu.
        QTimer.singleShot(300, panel.popup)
    return app.exec()


def take_screenshots(app: QApplication, panel: Panel, model_window: ModelWindow, folder: Path) -> None:
    """Pictures of the panel in a few states, for the README and for checking the layout."""
    folder.mkdir(parents=True, exist_ok=True)
    steps = []

    def shot(name: str, widget=None):
        def run():
            app.processEvents()
            (widget or panel).grab().save(str(folder / f"{name}.png"))
        return run

    def info(on: bool):
        return lambda: panel.current and panel.current.set_show_info(on)

    def settings(on: bool):
        def run():
            panel.show_settings = on
            if on and panel.settings.drafts:
                panel.settings._expanded = {panel.settings.drafts[0].id}
                panel.settings._rebuild()
            panel.refresh()
        return run

    steps += [shot("panel"), info(True), shot("printer-info"), info(False),
              lambda: panel.current and panel.current.ask("stop"), shot("confirm-stop"),
              lambda: panel.current and panel.current.ask(None),
              settings(True), shot("settings"), settings(False),
              lambda: panel.current and panel._show_model(panel.current), shot("model", model_window), app.quit]
    panel.popup()

    def advance():
        steps.pop(0)()
        if steps:
            QTimer.singleShot(700, advance)

    # Give the printers time to connect and send the job details.
    QTimer.singleShot(4000, advance)


if __name__ == "__main__":
    sys.exit(main())
