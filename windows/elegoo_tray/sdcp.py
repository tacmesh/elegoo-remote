"""SDCP V3 messages and the status model. No Qt in this module."""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass

# Command codes. Pause/stop/resume come from the spec; see docs/NOTES.md for what was verified on a real printer.
STATUS, ATTRIBUTES, PAUSE, STOP, RESUME, TASK_DETAILS, VIDEO = 0, 1, 129, 130, 131, 321, 386

STATE_NAMES = {0: "Idle", 1: "Homing", 2: "Descending", 3: "Exposing", 4: "Lifting", 5: "Pausing",
               6: "Paused", 7: "Stopping", 8: "Stopped", 9: "Complete", 10: "File checking"}


def _number(value, default=0):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default


@dataclass(frozen=True)
class PrintStatus:
    status: int | None = None
    current_layer: int = 0
    total_layer: int = 0
    current_ticks: float = 0.0
    total_ticks: float = 0.0
    error_number: int = 0
    filename: str = ""
    task_id: str = ""
    uv_temp: float = 0.0
    # Number of times the release film has been used.
    release_film: int | None = None

    @classmethod
    def from_json(cls, status: dict) -> "PrintStatus":
        """Parses the `Status` object of an `sdcp/status` frame."""
        info = status.get("PrintInfo") if isinstance(status.get("PrintInfo"), dict) else {}
        code = info.get("Status")
        film = status.get("ReleaseFilm")
        return cls(
            status=int(code) if isinstance(code, (int, float)) and not isinstance(code, bool) else None,
            current_layer=int(_number(info.get("CurrentLayer"))),
            total_layer=int(_number(info.get("TotalLayer"))),
            current_ticks=float(_number(info.get("CurrentTicks"))),
            total_ticks=float(_number(info.get("TotalTicks"))),
            error_number=int(_number(info.get("ErrorNumber"))),
            filename=info.get("Filename") if isinstance(info.get("Filename"), str) else "",
            task_id=info.get("TaskId") if isinstance(info.get("TaskId"), str) else "",
            uv_temp=float(_number(status.get("TempOfUVLED"))),
            release_film=int(film) if isinstance(film, (int, float)) and not isinstance(film, bool) else None,
        )

    @property
    def state_name(self) -> str:
        if self.status is None:
            return "Unknown"
        return STATE_NAMES.get(self.status, f"State {self.status}")

    @property
    def is_active(self) -> bool:
        return self.status is not None and self.status not in (0, 8, 9)

    @property
    def is_paused(self) -> bool:
        return self.status == 6

    @property
    def fraction(self) -> float:
        return min(1.0, self.current_layer / self.total_layer) if self.total_layer > 0 else 0.0

    @property
    def percent(self) -> int:
        return int(self.fraction * 100)

    @property
    def remaining_ms(self) -> float:
        return self.total_ticks - self.current_ticks

    @property
    def remaining(self) -> str:
        seconds = max(0, int(self.remaining_ms / 1000))
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


def request(mainboard_id: str, cmd: int, data: dict | None = None) -> tuple[str, str]:
    """Returns (RequestID, JSON text) for one command."""
    request_id = uuid.uuid4().hex
    body = {"Id": uuid.uuid4().hex, "Topic": f"sdcp/request/{mainboard_id}",
            "Data": {"Cmd": cmd, "Data": data or {}, "RequestID": request_id, "MainboardID": mainboard_id,
                     "TimeStamp": int(time.time()), "From": 0}}
    return request_id, json.dumps(body)


def split_host(host: str, default_port: int) -> tuple[str, int]:
    """The configured host may carry its own port (the mock printer does); real printers use the default."""
    name, _, port = host.strip().partition(":")
    return name, int(port) if port.isdigit() else default_port


def websocket_url(host: str) -> str:
    name, port = split_host(host, 3030)
    return f"ws://{name}:{port}/websocket"
