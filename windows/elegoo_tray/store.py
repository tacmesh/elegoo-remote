"""Printer list, live printer state and the services the printers share."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QAbstractSocket, QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWebSockets import QWebSocket

from . import capture, relay, sdcp
from .sdcp import PrintStatus

log = logging.getLogger("store")

GRAY, GREEN, ORANGE, RED, BLUE = "#8e8e93", "#34c759", "#ff9f0a", "#ff3b30", "#0a84ff"


def settings_path() -> Path:
    base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    return base / "elegoo-bridge" / "settings.json"


@dataclass
class PrinterConfig:
    """One configured printer. `host` is whatever address reaches its SDCP port 3030: a proxy or the printer."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    name: str = ""
    host: str = ""
    mainboardID: str = ""
    # HLS playlist for the camera (mediamtx); empty hides the Camera button.
    camera: str = ""
    # Optional second stream, e.g. an external webcam.
    camera2: str = ""

    @classmethod
    def from_json(cls, j: dict) -> "PrinterConfig":
        """Tolerates settings with missing fields."""
        config = cls()
        for key in ("id", "name", "host", "mainboardID", "camera", "camera2"):
            if isinstance(j.get(key), str) and j[key]:
                setattr(config, key, j[key])
        return config

    def copy(self) -> "PrinterConfig":
        return replace(self)


class Printer(QObject):
    """Live state of one printer."""

    changed = Signal()
    # title, body
    notification = Signal(str, str)

    def __init__(self, config: PrinterConfig, network: QNetworkAccessManager, parent=None):
        super().__init__(parent)
        self.config = config
        self.status = PrintStatus()
        self.online = False
        self.offline_reason = "Connecting…"
        self.reported_name = ""
        # (connected, allowed) video streams, from the attributes.
        self.video_streams: tuple[int, int] | None = None
        self.attributes: dict = {}
        self.busy = False
        self.last_action_message = ""
        # Slicer preview of the file being printed, and a one-line summary of the job.
        self.thumbnail: QImage | None = None
        self.job_summary = ""
        # Local copy of the file that is printing, if it was sent from this PC while the app was running.
        self.captured_file: Path | None = None
        self.show_info = False
        # "pause" or "stop" while the card asks for confirmation.
        self.pending_action: str | None = None

        self._network = network
        self._previous: PrintStatus | None = None
        self._loaded_task = ""
        self._pending: dict[str, object] = {}
        self._last_frame = time.monotonic()
        self._socket = QWebSocket(parent=self)
        self._socket.connected.connect(self._connected)
        self._socket.textMessageReceived.connect(self._handle)
        self._socket.binaryMessageReceived.connect(lambda data: self._handle(bytes(data).decode(errors="replace")))
        self._socket.errorOccurred.connect(self._socket_error)
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._connect()

    @property
    def id(self) -> str:
        return self.config.id

    @property
    def display_name(self) -> str:
        return self.config.name or self.reported_name or self.config.host

    @property
    def cameras(self) -> list[tuple[str, str]]:
        """Configured streams in order: the main camera, then the second one."""
        streams = [("Main", self.config.camera.strip()), ("Second", self.config.camera2.strip())]
        return [(label, url) for label, url in streams if url]

    def camera_url(self, index: int) -> str | None:
        cameras = self.cameras
        if not cameras:
            return None
        return cameras[index][1] if 0 <= index < len(cameras) else cameras[0][1]

    @property
    def camera_page_url(self) -> str | None:
        """mediamtx serves a player page next to the playlist."""
        suffix = "/index.m3u8"
        return self.config.camera[:-len(suffix)] if self.config.camera.endswith(suffix) else None

    @property
    def color(self) -> str:
        if not self.online:
            return GRAY
        if self.status.error_number:
            return RED
        return {1: GREEN, 2: GREEN, 3: GREEN, 4: GREEN, 5: ORANGE, 6: ORANGE, 7: RED, 8: RED,
                9: BLUE}.get(self.status.status, GRAY)

    @property
    def info(self) -> list[tuple[str, str]]:
        """Label/value rows describing the printer, from its attributes and latest status."""
        a = self.attributes
        rows: list[tuple[str, str]] = []

        def text(key: str) -> str:
            value = a.get(key)
            return str(value) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""

        def add(label: str, value: str) -> None:
            if value:
                rows.append((label, value))

        def flag(key: str) -> int | None:
            value = a.get(key)
            return int(value) if isinstance(value, (int, float)) else None

        add("Model", " ".join(t for t in (text("BrandName"), text("MachineName")) if t))
        add("Name", text("Name"))
        add("Firmware", text("FirmwareVersion"))
        add("Protocol", text("ProtocolVersion") and f"SDCP {text('ProtocolVersion')}")
        add("Screen", text("Resolution") and f"{text('Resolution')} px")
        add("Build volume", text("XYZsize") and f"{text('XYZsize')} mm")
        ip = text("MainboardIP")
        add("Address", ip if ip == self.config.host or not ip else f"{ip} via {self.config.host}")
        add("Network", text("NetworkStatus"))
        add("Mainboard ID", text("MainboardID"))
        if isinstance(a.get("RemainingMemory"), (int, float)):
            add("Free storage", f"{a['RemainingMemory'] / 1_000_000_000:.1f} GB")
        if flag("UsbDiskStatus") is not None:
            add("USB drive", "Connected" if flag("UsbDiskStatus") == 1 else "Not connected")
        if isinstance(a.get("SupportFileType"), list):
            add("File types", ", ".join(str(t) for t in a["SupportFileType"]))
        if flag("CameraStatus") is not None:
            add("Camera", "Connected" if flag("CameraStatus") == 1 else "Not connected")
        if self.video_streams:
            add("Video streams", f"{self.video_streams[0]} of {self.video_streams[1]} in use")
        used = self.status.release_film
        if used is not None:
            limit = flag("ReleaseFilmMax")
            add("Release film", f"{used} of {limit} layers ({int(100 * used / max(limit, 1))}%)" if limit is not None
                else f"{used} layers")
        devices = a.get("DevicesStatus")
        if isinstance(devices, dict) and devices:
            failing = sorted(k for k, v in devices.items() if v != 1)
            add("Self-check", f"Problem: {', '.join(failing)}" if failing else f"All {len(devices)} parts OK")
        return rows

    # Connection

    def _connect(self) -> None:
        self._fail_pending("reconnecting")
        self._socket.abort()
        self._last_frame = time.monotonic()
        self._socket.open(QUrl(sdcp.websocket_url(self.config.host)))

    def _connected(self) -> None:
        self.send(sdcp.STATUS)
        self.send(sdcp.ATTRIBUTES)

    def disconnect_printer(self) -> None:
        self._timer.stop()
        self._fail_pending("disconnected")
        self._socket.abort()
        self.deleteLater()

    def _tick(self) -> None:
        # The printer answers every Cmd 0, so silence means the link is dead.
        if time.monotonic() - self._last_frame > 12:
            self._set_offline(f"No reply from {self.config.host}")
            self._connect()
        elif self._socket.state() == QAbstractSocket.SocketState.ConnectedState:
            self.send(sdcp.STATUS)

    def _socket_error(self, _error) -> None:
        reason = self._socket.errorString()
        self._set_offline(reason)
        self._fail_pending(reason)
        # The timer reconnects on its next tick.
        self._last_frame = time.monotonic() - 3600

    def _set_offline(self, reason: str) -> None:
        if self.offline_reason != reason:
            log.info("%s offline: %s", self.config.host, reason)
        self.online = False
        self.offline_reason = reason
        self.changed.emit()

    def _handle(self, text: str) -> None:
        self._last_frame = time.monotonic()
        try:
            j = json.loads(text)
        except ValueError:
            return
        if not isinstance(j, dict):
            return
        if isinstance(j.get("Status"), dict):
            self._update(PrintStatus.from_json(j["Status"]))
        elif isinstance(j.get("Attributes"), dict):
            a = j["Attributes"]
            self.reported_name = a.get("Name") if isinstance(a.get("Name"), str) else ""
            self.attributes = a
            n, m = a.get("NumberOfVideoStreamConnected"), a.get("MaximumVideoStreamAllowed")
            if isinstance(n, int) and isinstance(m, int):
                self.video_streams = (n, m)
            self.changed.emit()
        elif isinstance(j.get("Data"), dict):
            done = self._pending.pop(j["Data"].get("RequestID"), None)
            if done is not None:
                done(j["Data"].get("Data") if isinstance(j["Data"].get("Data"), dict) else {}, None)

    def send(self, cmd: int, data: dict | None = None, callback=None) -> None:
        """Sends a command. `callback(reply, error)` gets the reply's inner `Data` object (e.g. `Ack`), or an error."""
        if self._socket.state() != QAbstractSocket.SocketState.ConnectedState:
            if callback is not None:
                callback(None, "Not connected")
            return
        request_id, text = sdcp.request(self.config.mainboardID, cmd, data)
        if callback is not None:
            self._pending[request_id] = callback
            QTimer.singleShot(6000, self, lambda: self._expire(request_id))
        self._socket.sendTextMessage(text)

    def _expire(self, request_id: str) -> None:
        done = self._pending.pop(request_id, None)
        if done is not None:
            done(None, "No reply")

    def _fail_pending(self, reason: str) -> None:
        waiting, self._pending = self._pending, {}
        for done in waiting.values():
            done(None, reason)

    # Status

    def _update(self, new: PrintStatus) -> None:
        if not self.online:
            log.info("%s online: %s layer %d/%d", self.config.host, new.state_name, new.current_layer, new.total_layer)
        self.online = True
        old = self._previous
        if old is not None:
            file = new.filename or old.filename
            if old.is_active and new.status == 9:
                self.notification.emit("Print finished", file)
            elif old.is_active and new.status in (0, 8):
                self.notification.emit("Print stopped", file)
            elif new.error_number and new.error_number != old.error_number:
                self.notification.emit("Printer error", f"Code {new.error_number} · {file}")
        if old is None or new.filename != old.filename:
            self.captured_file = capture.captured(new.filename)
        self._previous = new
        self.status = new
        if new.task_id != self._loaded_task:
            self._load_job(new.task_id)
        self.changed.emit()

    def refresh_captured_file(self) -> None:
        self.captured_file = capture.captured(self.status.filename)
        self.changed.emit()

    # Controls. Pause and Stop wait for a confirmation shown inside the printer's card.

    def ask(self, action: str | None) -> None:
        self.pending_action = action
        self.changed.emit()

    def confirm_pending(self) -> None:
        action, self.pending_action = self.pending_action, None
        if action == "pause":
            self._control(sdcp.PAUSE, "Pause")
        elif action == "stop":
            self._control(sdcp.STOP, "Stop")
        else:
            self.changed.emit()

    def resume(self) -> None:
        self._control(sdcp.RESUME, "Resume")

    def _control(self, cmd: int, label: str) -> None:
        def done(reply, error):
            self.busy = False
            if error is not None:
                self.last_action_message = f"{label} failed: {error}"
            elif reply.get("Ack") == 0:
                self.last_action_message = f"{label} sent"
            else:
                self.last_action_message = f"{label} refused (Ack {reply.get('Ack', '?')})"
            self.changed.emit()
            self.send(sdcp.STATUS)

        self.busy = True
        self.changed.emit()
        self.send(cmd, callback=done)

    def refresh_attributes(self) -> None:
        self.send(sdcp.ATTRIBUTES)

    def set_show_info(self, on: bool) -> None:
        self.show_info = on
        if on:
            self.refresh_attributes()
        self.changed.emit()

    # Job details

    def _load_job(self, task_id: str) -> None:
        """Fetches the task's details (Cmd 321) and its preview image from the same host."""
        self._loaded_task = task_id
        self.thumbnail = None
        self.job_summary = ""
        if not task_id:
            return

        def done(reply, error):
            if self._loaded_task != task_id:
                return
            details = (reply or {}).get("HistoryDetailList")
            detail = details[0] if isinstance(details, list) and details and isinstance(details[0], dict) else None
            if detail is None:
                # Let the next status frame retry.
                self._loaded_task = ""
                return
            slice_info = detail.get("SliceInformation") if isinstance(detail.get("SliceInformation"), dict) else {}
            parts = []
            for key, pattern in (("layer_height", "{:.2f} mm layers"), ("volume", "{:.0f} ml"), ("weight", "{:.0f} g")):
                value = slice_info.get(key)
                if isinstance(value, (int, float)) and value > 0:
                    parts.append(pattern.format(value))
            self.job_summary = " · ".join(parts)
            self.changed.emit()
            self._load_thumbnail(task_id, detail.get("Thumbnail"))

        self.send(sdcp.TASK_DETAILS, {"Id": [task_id]}, done)

    def _load_thumbnail(self, task_id: str, reported) -> None:
        if not isinstance(reported, str) or not reported:
            return
        # The printer reports its LAN address; fetch the same path through the configured host instead.
        url = QUrl(reported)
        name, port = sdcp.split_host(self.config.host, url.port(-1))
        url.setHost(name)
        url.setPort(port)
        if not url.isValid():
            return
        reply = self._network.get(QNetworkRequest(url))

        def finished():
            data = reply.readAll()
            ok = reply.error() == QNetworkReply.NetworkError.NoError
            reply.deleteLater()
            image = QImage.fromData(data) if ok else QImage()
            if not image.isNull() and self._loaded_task == task_id:
                self.thumbnail = image
                self.changed.emit()

        reply.finished.connect(finished)


class PrinterStore(QObject):
    """The configured printers plus the services they share: discovery relay and upload capture."""

    # Something about a printer or a service changed; views update in place.
    changed = Signal()
    # The set of printers changed; views rebuild.
    list_changed = Signal()
    # title, printer name, body
    notification = Signal(str, str, str)
    # token, (MainboardID, name) or None
    detected = Signal(str, object)

    _capture_state = Signal(str)
    _captured = Signal(str)

    def __init__(self, configs: list[PrinterConfig] | None = None, path: Path | None = None,
                 relay_port: int = relay.PORT, capture_port: int = 3030, upstream_port: int = 3030):
        """`configs` replaces the saved printer list and is not written back (used for demos and tests)."""
        super().__init__()
        self.printers: list[Printer] = []
        self.relay_bound = False
        self.relay_port = relay_port
        self.capture_state = ""
        # Printer shown in the large model window.
        self.focused_printer_id: str | None = None
        # Route ChituManager/CHITUBOX through this app so files sent to the first printer are kept locally.
        self.capture_uploads = True

        self._path = path or settings_path()
        self._persist = configs is None
        self._network = QNetworkAccessManager(self)
        self._relay = relay.DiscoveryRelay(port=relay_port)
        self._capture = capture.UploadCapture(listen_port=capture_port, upstream_port=upstream_port)
        # The capture callbacks arrive on worker threads; the signals bring them to the main thread.
        self._capture.on_state = self._capture_state.emit
        self._capture.on_captured = lambda path: self._captured.emit(str(path))
        self._capture_state.connect(self._set_capture_state)
        self._captured.connect(self._on_captured)

        saved = self._load()
        self.capture_uploads = bool(saved.get("captureUploads", True))
        if configs is None:
            configs = [PrinterConfig.from_json(p) for p in saved.get("printers", []) if isinstance(p, dict)]
        self.apply(configs, save=False)
        self.relay_bound = self._relay.start()

    @property
    def configs(self) -> list[PrinterConfig]:
        return [p.config for p in self.printers]

    def printer(self, printer_id: str | None) -> Printer | None:
        return next((p for p in self.printers if p.id == printer_id), None)

    @property
    def capture_printer(self) -> Printer | None:
        """The printer whose uploads are captured: the first in the list."""
        return self.printers[0] if self.capture_uploads and self.printers else None

    @property
    def title(self) -> str:
        """One line for the tray tooltip: the active print closest to finishing."""
        online = [p for p in self.printers if p.online]
        if not online:
            return "offline" if self.printers else "no printer"
        active = sorted((p for p in online if p.status.is_active), key=lambda p: p.status.remaining_ms)
        if not active:
            return online[0].status.state_name if len(online) == 1 else f"{len(online)} idle"
        first = active[0].status
        more = f"  +{len(active) - 1}" if len(active) > 1 else ""
        return f"{first.percent}% · {first.remaining}{more}"

    @property
    def leading(self) -> Printer | None:
        """The printer the tray icon represents: the active print closest to finishing, else any online one."""
        online = [p for p in self.printers if p.online]
        active = sorted((p for p in online if p.status.is_active), key=lambda p: p.status.remaining_ms)
        return (active or online or [None])[0]

    def apply(self, configs: list[PrinterConfig], save: bool = True) -> None:
        """Replaces the printer list. Printers whose settings did not change keep their connection."""
        following: list[Printer] = []
        for config in configs:
            if not config.host:
                continue
            existing = next((p for p in self.printers if p.config == config), None)
            if existing is None:
                existing = Printer(config.copy(), self._network, self)
                existing.changed.connect(self.changed)
                existing.notification.connect(
                    lambda title, body, p=existing: self.notification.emit(title, p.display_name, body))
            following.append(existing)
        for old in self.printers:
            if old not in following:
                old.disconnect_printer()
        self.printers = following
        if save:
            self._save()
        self._apply_services()
        self.list_changed.emit()

    def set_capture_uploads(self, on: bool) -> None:
        self.capture_uploads = on
        self._save()
        self._apply_services()
        self.changed.emit()

    def _apply_services(self) -> None:
        hosts: list[str] = []
        for host in (p.config.host for p in self.printers):
            # Loopback hosts are skipped: asking our own relay would make it ask itself again.
            if host not in hosts and not host.startswith("127."):
                hosts.append(host)
        target = self.capture_printer
        if target is not None:
            self._capture.start(target.config.host)
            self._relay.configure(hosts, {target.config.host: "127.0.0.1"})
        else:
            self._relay.configure(hosts, {})
            self.capture_state = "" if self.capture_uploads else "Upload capture is off"

    def _set_capture_state(self, text: str) -> None:
        self.capture_state = text
        self.changed.emit()

    def _on_captured(self, path: str) -> None:
        name = Path(path).name
        self.capture_state = f"Saved {name}"
        # Keep the new file and whatever is printing; older captures have served their purpose.
        capture.prune({p.status.filename for p in self.printers} | {name})
        for p in self.printers:
            p.refresh_captured_file()
        self.changed.emit()

    def detect(self, token: str, host: str) -> None:
        """Asks a host's discovery port for the printer's MainboardID and name; answers with `detected`."""
        threading.Thread(target=lambda: self.detected.emit(token, relay.discover(host)), daemon=True).start()

    # Settings file

    def _load(self) -> dict:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        if not self._persist:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"printers": [asdict(c) for c in self.configs],
                               "captureUploads": self.capture_uploads}, indent=2)
            self._path.write_text(text, encoding="utf-8")
        except OSError as e:
            log.warning("could not save settings: %s", e)
