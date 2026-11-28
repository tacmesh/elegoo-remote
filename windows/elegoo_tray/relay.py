"""Discovery relay. No Qt in this module.

ChituManager finds printers only by UDP broadcast (`M99999` on port 3000), which does not cross Tailscale.
This listens for the broadcast locally, forwards it by unicast to each printer host and returns the replies.
"""
from __future__ import annotations

import json
import socket
import threading

from .sdcp import split_host

PORT = 3000


def query(host: str, payload: bytes = b"M99999", port: int = PORT, timeout: float = 3.0) -> bytes | None:
    """Sends one discovery datagram to `host` and waits for the reply."""
    name, _ = split_host(host, 0)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(payload, (name, port))
        return s.recvfrom(65535)[0] or None
    except OSError:
        return None
    finally:
        s.close()


def discover(host: str, port: int = PORT) -> tuple[str, str] | None:
    """Asks a host for the printer's (MainboardID, Name)."""
    reply = query(host, port=port)
    try:
        data = json.loads(reply)["Data"]
        return str(data["MainboardID"]), str(data.get("Name") or "")
    except (TypeError, ValueError, KeyError):
        return None


class DiscoveryRelay:
    def __init__(self, port: int = PORT, query_port: int = PORT):
        self.port = port
        self.query_port = query_port
        self.bound = False
        self._lock = threading.Lock()
        self._hosts: list[str] = []
        self._advertise: dict[str, str] = {}
        self._socket: socket.socket | None = None

    def configure(self, hosts: list[str], advertise: dict[str, str]) -> None:
        """`hosts` are asked on every discovery broadcast. A reply from a host listed in `advertise` names that
        replacement address as the printer (used by upload capture)."""
        with self._lock:
            self._hosts = list(hosts)
            self._advertise = dict(advertise)

    def start(self) -> bool:
        """Returns False if the UDP port could not be bound."""
        if self._socket is not None:
            return self.bound
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", self.port))
        except OSError:
            s.close()
            return False
        self._socket = s
        self.bound = True
        threading.Thread(target=self._loop, name="discovery-relay", daemon=True).start()
        return True

    def _loop(self) -> None:
        s = self._socket
        while True:
            try:
                data, sender = s.recvfrom(4096)
            except ConnectionError:
                # Windows reports an ICMP "port unreachable" for an earlier reply as an error on the next read.
                continue
            except OSError:
                return
            if not data.startswith(b"M99999"):
                continue
            with self._lock:
                hosts, advertise = list(self._hosts), dict(self._advertise)
            # Ask every printer at once; each answer goes back as its own datagram, as on a real LAN.
            for host in hosts:
                threading.Thread(target=self._answer, args=(host, data, sender, advertise.get(host)),
                                 daemon=True).start()

    def _answer(self, host: str, payload: bytes, sender, shown: str | None) -> None:
        reply = query(host, payload, port=self.query_port)
        if reply is None:
            return
        if shown:
            name, _ = split_host(host, 0)
            reply = reply.replace(f'"{name}"'.encode(), f'"{shown}"'.encode())
        try:
            self._socket.sendto(reply, sender)
        except OSError:
            pass
