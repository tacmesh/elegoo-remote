"""Large view of the printing file: a rotatable mesh when the source model is on this PC, else the slicer picture.

The printer only holds sliced layers (an encrypted CTB), so the 3D view needs the original STL/OBJ.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtGui import QMatrix4x4, QPixmap, QQuaternion, QSurfaceFormat, QVector3D
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLVertexArrayObject
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from . import winutil
from .store import Printer, PrinterStore

SKIP_FOLDERS = {"appdata", "node_modules", "__pycache__", "venv", "site-packages", "$recycle.bin", "windows"}


def mesh_name(print_file: str) -> str | None:
    """Slicer output is named `<model>.stl_<settings>.ctb`; returns `<model>.stl`."""
    lower = print_file.lower()
    for ext in (".stl", ".obj"):
        at = lower.find(ext + "_")
        if at > 0:
            return print_file[:at] + ext
    return None


def find_mesh(name: str, seconds: float = 20.0) -> Path | None:
    """Newest file with exactly this name: asks Everything if its command line tool is installed, else walks the
    user's folders for a limited time."""
    found: list[Path] = []
    everything = shutil.which("es.exe")
    if everything:
        try:
            out = subprocess.run([everything, "-n", "200", name], capture_output=True, text=True, timeout=10,
                                 creationflags=subprocess.CREATE_NO_WINDOW).stdout
            found = [Path(line) for line in out.splitlines() if line.strip()]
        except (OSError, subprocess.SubprocessError):
            pass
    if not found:
        deadline = time.monotonic() + seconds
        for root, folders, files in os.walk(Path.home()):
            folders[:] = [f for f in folders if not f.startswith(".") and f.lower() not in SKIP_FOLDERS]
            found += [Path(root) / f for f in files if f.lower() == name.lower()]
            if time.monotonic() > deadline:
                break

    def modified(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return -1.0

    matches = [p for p in found if p.name.lower() == name.lower() and modified(p) >= 0]
    return max(matches, key=modified, default=None)


def load_mesh(path: Path) -> np.ndarray | None:
    """Triangles as a float32 array of shape (n, 3, 3), centred on the origin and scaled to a unit-size box."""
    try:
        triangles = _read_obj(path) if path.suffix.lower() == ".obj" else _read_stl(path)
    except (OSError, ValueError, IndexError):
        return None
    if triangles is None or len(triangles) == 0 or not np.isfinite(triangles).all():
        return None
    points = triangles.reshape(-1, 3)
    low, high = points.min(axis=0), points.max(axis=0)
    size = float((high - low).max()) or 1.0
    return ((triangles - (low + high) / 2) / size).astype(np.float32)


def _read_stl(path: Path) -> np.ndarray | None:
    data = path.read_bytes()
    count = int.from_bytes(data[80:84], "little") if len(data) >= 84 else 0
    # A binary file's size follows from its triangle count; anything else is treated as text.
    if count and len(data) == 84 + 50 * count:
        record = np.dtype([("normal", "<f4", 3), ("points", "<f4", (3, 3)), ("attribute", "<u2")])
        return np.frombuffer(data, dtype=record, count=count, offset=84)["points"].astype(np.float32)
    points = [line.split()[1:4] for line in data.decode(errors="replace").splitlines()
              if line.lstrip().startswith("vertex")]
    points = np.array(points, dtype=np.float32)
    return points[:len(points) // 3 * 3].reshape(-1, 3, 3)


def _read_obj(path: Path) -> np.ndarray | None:
    points, faces = [], []
    with open(path, errors="replace") as file:
        for line in file:
            if line.startswith("v "):
                points.append(line.split()[1:4])
            elif line.startswith("f "):
                # Negative indices count back from the last vertex read so far.
                corners = [int(c.split("/")[0]) for c in line.split()[1:]]
                corners = [c - 1 if c > 0 else len(points) + c for c in corners]
                faces += [(corners[0], corners[i], corners[i + 1]) for i in range(1, len(corners) - 1)]
    if not points or not faces:
        return None
    return np.array(points, dtype=np.float32)[np.array(faces, dtype=np.int64)]


VERTEX_SHADER = """#version 330 core
layout(location = 0) in vec3 position;
uniform mat4 mvp;
uniform mat4 mv;
out vec3 eye_position;
void main() {
    eye_position = (mv * vec4(position, 1.0)).xyz;
    gl_Position = mvp * vec4(position, 1.0);
}
"""

# The face normal comes from screen-space derivatives, so the mesh needs no normals and both sides are lit.
FRAGMENT_SHADER = """#version 330 core
in vec3 eye_position;
out vec4 color;
void main() {
    vec3 normal = normalize(cross(dFdx(eye_position), dFdy(eye_position)));
    vec3 view = normalize(-eye_position);
    if (dot(normal, view) < 0.0) normal = -normal;
    vec3 light = normalize(vec3(0.35, 0.55, 1.0));
    float diffuse = max(dot(normal, light), 0.0);
    float specular = pow(max(dot(reflect(-light, normal), view), 0.0), 28.0);
    color = vec4(vec3(0.20, 0.55, 0.95) * (0.22 + 0.78 * diffuse) + vec3(0.4) * specular * 0.6, 1.0);
}
"""


class MeshView(QOpenGLWidget):
    """Drag to rotate, right-drag to move, wheel to zoom."""

    def __init__(self, parent=None):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setDepthBufferSize(24)
        fmt.setSamples(4)
        self.setFormat(fmt)
        self._data = b""
        self._count = 0
        self._dirty = False
        self._program = None
        self._reset_camera()
        self._last = QPoint()

    def _reset_camera(self) -> None:
        self._rotation = QQuaternion()
        # Far enough that a model as deep as it is wide still fits the view.
        self._distance = 2.3
        self._pan = QVector3D()

    def set_mesh(self, triangles: np.ndarray) -> None:
        self._data = triangles.tobytes()
        self._count = triangles.shape[0] * 3
        self._dirty = True
        self._reset_camera()
        self.update()

    def initializeGL(self) -> None:
        # Also runs again after the widget moves to another window, so the mesh is uploaded again then.
        self._program = QOpenGLShaderProgram(self)
        self._program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERTEX_SHADER)
        self._program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, FRAGMENT_SHADER)
        self._program.link()
        self._vao = QOpenGLVertexArrayObject(self)
        self._vao.create()
        self._buffer = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        self._buffer.create()
        self._dirty = True

    def paintGL(self) -> None:
        gl = self.context().functions()
        gl.glClearColor(0.08, 0.08, 0.08, 1.0)
        gl.glClear(0x4000 | 0x0100)  # colour and depth
        if not self._count or self._program is None:
            return
        gl.glEnable(0x0B71)  # depth test
        self._program.bind()
        self._vao.bind()
        if self._dirty:
            self._dirty = False
            self._buffer.bind()
            self._buffer.allocate(self._data, len(self._data))
            self._program.enableAttributeArray(0)
            self._program.setAttributeBuffer(0, 0x1406, 0, 3, 12)  # three floats per vertex
            self._buffer.release()
        projection = QMatrix4x4()
        projection.perspective(40.0, self.width() / max(1, self.height()), 0.01, 50.0)
        # A three-quarter view that fits the whole model; mesh axes vary, so no direction is assumed to be up.
        view = QMatrix4x4()
        view.translate(self._pan)
        view.lookAt(QVector3D(0.6, 0.4, 0.85).normalized() * self._distance, QVector3D(), QVector3D(0, 1, 0))
        view.rotate(self._rotation)
        self._program.setUniformValue("mv", view)
        self._program.setUniformValue("mvp", projection * view)
        gl.glDrawArrays(0x0004, 0, self._count)  # triangles
        self._vao.release()
        self._program.release()

    def mousePressEvent(self, event) -> None:
        self._last = event.position().toPoint()

    def mouseMoveEvent(self, event) -> None:
        point = event.position().toPoint()
        delta, self._last = point - self._last, point
        if event.buttons() & Qt.MouseButton.LeftButton:
            # The second axis is the camera's "right" for the fixed eye direction used in paintGL.
            turn = (QQuaternion.fromAxisAndAngle(QVector3D(0, 1, 0), delta.x() * 0.5)
                    * QQuaternion.fromAxisAndAngle(QVector3D(0.85, 0, -0.6).normalized(), delta.y() * 0.5))
            self._rotation = (turn * self._rotation).normalized()
        elif event.buttons() & (Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton):
            scale = self._distance / max(1, self.height())
            self._pan += QVector3D(delta.x() * scale, -delta.y() * scale, 0)
        self.update()

    def wheelEvent(self, event) -> None:
        self._distance = min(12.0, max(0.2, self._distance * 0.999 ** event.angleDelta().y()))
        self.update()


class ModelPreview(QObject):
    """Finds the mesh the print was sliced from and loads it, off the main thread."""

    changed = Signal()
    _located = Signal(str, object)
    _loaded = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mesh: np.ndarray | None = None
        self.source: Path | None = None
        self.loading = False
        self.message = ""
        self.show_slicer_image = False
        self._located_for: str | None = None
        self._loading_path: Path | None = None
        self._located.connect(self._on_located)
        self._loaded.connect(self._on_loaded)

    def locate(self, print_file: str) -> None:
        """Looks the mesh up once per print file."""
        if print_file == self._located_for:
            return
        self._located_for = print_file
        self.mesh, self.source, self.message, self.loading = None, None, "", False
        self._loading_path = None
        name = mesh_name(print_file)
        if name is None:
            if print_file:
                self.message = "Can't tell the model file from the print's name. Choose it manually."
        else:
            self.loading = True
            threading.Thread(target=lambda: self._located.emit(print_file, find_mesh(name)), daemon=True).start()
        self.changed.emit()

    def _on_located(self, print_file: str, path) -> None:
        if print_file != self._located_for:
            return
        if path is None:
            self.loading = False
            self.message = f"{mesh_name(print_file)} was not found on this PC. Choose it manually."
            self.changed.emit()
        else:
            self.load(path)

    def load(self, path: Path) -> None:
        self.loading = True
        self.message = ""
        self._loading_path = path
        self.changed.emit()
        threading.Thread(target=lambda: self._loaded.emit(str(path), load_mesh(path)), daemon=True).start()

    def _on_loaded(self, path: str, mesh) -> None:
        if self._loading_path is None or str(self._loading_path) != path:
            return
        self.loading = False
        if mesh is None:
            self.message = f"Could not read {Path(path).name}."
        else:
            self.mesh, self.source, self.show_slicer_image = mesh, Path(path), False
        self.changed.emit()

    def toggle_slicer_image(self) -> None:
        self.show_slicer_image = not self.show_slicer_image
        self.changed.emit()


class ModelWindow(QWidget):
    def __init__(self, store: PrinterStore):
        super().__init__()
        self.store = store
        self.preview = ModelPreview(self)
        self._shown_mesh = None
        self.setWindowTitle("Printing model")
        self.resize(720, 600)

        self.view = MeshView()
        self.picture = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(1, 1)
        self.stack = QStackedWidget()
        self.stack.setMinimumSize(520, 390)
        self.stack.setStyleSheet("background: #141414; color: #9a9a9a;")
        self.stack.addWidget(self.picture)
        self.stack.addWidget(self.view)

        self.title = QLabel()
        self.summary = QLabel()
        self.saved = QPushButton("Sliced file saved")
        self.saved.setFlat(True)
        self.saved.setCursor(Qt.CursorShape.PointingHandCursor)
        self.saved.setToolTip("Show the captured copy in Explorer")
        self.saved.clicked.connect(self._reveal)
        self.note = QLabel(wordWrap=True)
        self.toggle = QPushButton()
        self.toggle.clicked.connect(self.preview.toggle_slicer_image)
        choose = QPushButton("Choose model…")
        choose.clicked.connect(self._choose)

        first = QHBoxLayout()
        first.addWidget(self.title, 1)
        first.addWidget(self.saved)
        first.addWidget(self.summary)
        second = QHBoxLayout()
        second.addWidget(self.note, 1)
        second.addWidget(self.toggle)
        second.addWidget(choose)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.stack, 1)
        bar = QVBoxLayout()
        bar.setContentsMargins(10, 8, 10, 10)
        bar.addLayout(first)
        bar.addLayout(second)
        layout.addLayout(bar)

        store.changed.connect(self.refresh)
        store.list_changed.connect(self.refresh)
        self.preview.changed.connect(self.refresh)

    @property
    def printer(self) -> Printer | None:
        return self.store.printer(self.store.focused_printer_id) or (self.store.printers or [None])[0]

    def open(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.refresh()

    def refresh(self) -> None:
        if not self.isVisible():
            return
        printer, preview = self.printer, self.preview
        if printer is None:
            self.title.setText("No printer")
            return
        preview.locate(printer.status.filename)
        self.title.setText(f"{printer.display_name} · {printer.status.filename}")
        self.summary.setText(printer.job_summary)
        self.saved.setVisible(printer.captured_file is not None)

        show_mesh = preview.mesh is not None and not preview.show_slicer_image
        if show_mesh and preview.mesh is not self._shown_mesh:
            self._shown_mesh = preview.mesh
            self.view.set_mesh(preview.mesh)
        self.stack.setCurrentWidget(self.view if show_mesh else self.picture)
        if not show_mesh:
            # The slicer picture also fills in while the model is being looked for.
            if printer.thumbnail is not None:
                self._show_thumbnail(printer)
            else:
                self.picture.setText("Loading model…" if preview.loading else "No preview available")

        if preview.loading:
            self.note.setText("Looking for the model on this PC…")
        elif preview.message:
            self.note.setText(preview.message)
        elif show_mesh:
            self.note.setText(f"3D: {preview.source} · original model, without supports. "
                              "Drag to rotate, scroll to zoom.")
        else:
            self.note.setText("Slicer preview from the printer")
        self.toggle.setVisible(preview.mesh is not None and printer.thumbnail is not None)
        self.toggle.setText("Show 3D model" if preview.show_slicer_image else "Show slicer preview")

    def _show_thumbnail(self, printer: Printer) -> None:
        size = self.picture.size() * self.devicePixelRatioF()
        pixmap = QPixmap.fromImage(printer.thumbnail).scaled(
            size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(self.devicePixelRatioF())
        self.picture.setPixmap(pixmap)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.refresh()

    def _choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose the model that is printing", "", "Models (*.stl *.obj)")
        if path:
            self.preview.load(Path(path))

    def _reveal(self) -> None:
        printer = self.printer
        if printer is not None and printer.captured_file is not None:
            winutil.reveal(printer.captured_file)
