"""Keeps a copy of every file sent to the printer from this PC. No Qt in this module.

The discovery relay advertises 127.0.0.1 as the printer's address, so ChituManager/CHITUBOX connect here. Every byte
is forwarded unchanged to the real host; upload POST bodies are also parsed and written to disk.
"""
from __future__ import annotations

import logging
import os
import re
import socket
import threading
import time
import uuid
from pathlib import Path

from .sdcp import split_host

log = logging.getLogger("capture")

DIRECTORY = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "elegoo-bridge" / "uploads"


def safe_name(name: str) -> str:
    """File name of an upload or print job, without any path and without characters Windows rejects."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r'[<>:"|?*\x00-\x1f]', "_", base).strip(" .")


def captured(name: str) -> Path | None:
    """Local copy of the print file with this name, if one was captured."""
    name = safe_name(name)
    path = DIRECTORY / name
    return path if name and path.is_file() else None


def prune(keeping: set[str]) -> None:
    """Deletes captured files except the ones named, plus abandoned partial uploads older than a day."""
    keep = {safe_name(n) for n in keeping}
    try:
        files = list(DIRECTORY.iterdir())
    except OSError:
        return
    for path in files:
        try:
            if path.suffix == ".part":
                if time.time() - path.stat().st_mtime < 86400:
                    continue
            elif path.name in keep:
                continue
            path.unlink()
        except OSError:
            pass


class UploadCapture:
    """`on_captured(path)` and `on_state(text)` are called from worker threads."""

    def __init__(self, listen_port: int = 3030, upstream_port: int = 3030):
        self.listen_port = listen_port
        self.upstream_port = upstream_port
        self.on_captured = lambda path: None
        self.on_state = lambda text: None
        self._lock = threading.Lock()
        self._listener: socket.socket | None = None
        self._upstream_host = ""
        self._partials: dict[str, _Partial] = {}

    def start(self, host: str) -> None:
        """Starts listening, or just points the running listener at another host."""
        with self._lock:
            self._upstream_host = host
            if self._listener is not None:
                return
            try:
                DIRECTORY.mkdir(parents=True, exist_ok=True)
                listener = socket.create_server(("127.0.0.1", self.listen_port))
            except OSError as e:
                self._report(f"Upload capture failed: {e.strerror or e}")
                return
            self._listener = listener
        self._report(f"Capturing uploads on 127.0.0.1:{self.listen_port}")
        threading.Thread(target=self._accept, args=(listener,), name="upload-capture", daemon=True).start()

    def _report(self, text: str) -> None:
        log.info(text)
        self.on_state(text)

    # Transparent forwarding

    def _accept(self, listener: socket.socket) -> None:
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        with self._lock:
            host = self._upstream_host
        name, port = split_host(host, self.upstream_port)
        try:
            server = socket.create_connection((name, port), 8)
            server.settimeout(None)
        except OSError:
            client.close()
            return
        sniffer = HTTPSniffer(self._handle_upload)
        threading.Thread(target=_pump, args=(server, client, None), daemon=True).start()
        _pump(client, server, sniffer.feed)

    # Upload reassembly

    def _handle_upload(self, headers: dict[str, str], body: bytes) -> None:
        """One upload POST carries one chunk as multipart form data: Uuid, Offset, TotalSize and the File part."""
        parts = parse_multipart(body, headers.get("content-type", ""))
        file = next((p for p in parts or [] if p[1] is not None), None)
        if file is None:
            log.warning("unrecognised upload body (%d bytes)", len(body))
            return

        def field(wanted: str) -> str | None:
            for name, filename, data in parts:
                if filename is None and name.lower() == wanted.lower():
                    return data.decode(errors="replace").strip()
            return None

        def number(wanted: str) -> int | None:
            text = field(wanted)
            return int(text) if text and text.isdigit() else None

        name = safe_name(file[1])
        if not name:
            return
        key = field("Uuid") or name
        offset, total = number("Offset"), number("TotalSize")
        with self._lock:
            partial = self._partials.get(key)
            if partial is None or offset == 0:
                if partial is not None:
                    partial.handle.close()
                path = DIRECTORY / f".{uuid.uuid4().hex}.part"
                try:
                    partial = _Partial(path, open(path, "wb"), name)
                except OSError as e:
                    log.warning("could not create %s: %s", path, e)
                    return
            at = partial.written if offset is None else offset
            try:
                partial.handle.seek(at)
                partial.handle.write(file[2])
            except OSError as e:
                log.warning("write failed: %s", e)
                return
            partial.written = max(partial.written, at + len(file[2]))
            self._partials[key] = partial
            # Without a TotalSize the upload is a single request.
            if partial.written < (total if total is not None else partial.written):
                return
            del self._partials[key]
            partial.handle.close()
            final = DIRECTORY / partial.name
            try:
                os.replace(partial.path, final)
            except OSError as e:
                log.warning("could not save %s: %s", partial.name, e)
                return
        log.info("saved %s (%d bytes)", partial.name, partial.written)
        self.on_captured(final)


class _Partial:
    def __init__(self, path: Path, handle, name: str):
        self.path, self.handle, self.name, self.written = path, handle, name, 0


def _pump(source: socket.socket, target: socket.socket, tap) -> None:
    """Copies one direction until either side ends, then closes both."""
    try:
        while True:
            data = source.recv(256 * 1024)
            if not data:
                break
            if tap is not None:
                try:
                    tap(data)
                except Exception:
                    # Capture is best effort; forwarding must go on.
                    log.exception("sniffer failed")
                    tap = None
            target.sendall(data)
    except OSError:
        pass
    finally:
        for s in (source, target):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


class HTTPSniffer:
    """Follows the client's side of an HTTP/1.1 connection and hands over the bodies of upload POSTs.
    Anything it does not understand (WebSocket upgrade, chunked bodies) switches it off; forwarding is unaffected."""

    MAX_BODY = 256 * 1024 * 1024

    def __init__(self, on_upload):
        self._on_upload = on_upload
        self._buffer = bytearray()
        self._off = False
        # None while reading a header; otherwise (headers, length, keep) of the body being read.
        self._body: tuple[dict[str, str], int, bool] | None = None
        self._skipped = 0

    def feed(self, data: bytes) -> None:
        if self._off:
            return
        self._buffer += data
        while self._step():
            pass

    def _step(self) -> bool:
        """Returns True if it made progress and may have more to do."""
        buf = self._buffer
        if self._body is None:
            end = buf.find(b"\r\n\r\n")
            if end < 0:
                if len(buf) > 64 * 1024:
                    self._stop()
                return False
            lines = bytes(buf[:end]).decode(errors="replace").split("\r\n")
            del buf[:end + 4]
            headers = {}
            for line in lines[1:]:
                key, colon, value = line.partition(":")
                if colon:
                    headers[key.strip().lower()] = value.strip()
            if "upgrade" in headers or "transfer-encoding" in headers:
                self._stop()
                return False
            length = headers.get("content-length", "0")
            length = int(length) if length.isdigit() else 0
            is_upload = lines[0].startswith("POST ") and "upload" in lines[0].lower()
            self._body = (headers, length, is_upload and length <= self.MAX_BODY)
            self._skipped = 0
            return True
        headers, length, keep = self._body
        if keep:
            if len(buf) < length:
                return False
            body = bytes(buf[:length])
            del buf[:length]
            self._body = None
            self._on_upload(headers, body)
        else:
            n = min(len(buf), length - self._skipped)
            del buf[:n]
            self._skipped += n
            if self._skipped < length:
                return False
            self._body = None
        return True

    def _stop(self) -> None:
        self._off = True
        self._buffer = bytearray()


def parse_multipart(body: bytes, content_type: str) -> list[tuple[str, str | None, bytes]] | None:
    """Returns (name, filename or None, data) for each part."""
    match = re.search(r"boundary=([^;]+)", content_type, re.IGNORECASE)
    if not match:
        return None
    delimiter = b"--" + match.group(1).strip('" ').encode()
    parts = []
    current = body.find(delimiter)
    while current >= 0:
        start = current + len(delimiter)
        following = body.find(delimiter, start)
        if following < 0:
            break
        # Section: CRLF, headers, blank line, data, CRLF.
        split = body.find(b"\r\n\r\n", start, following)
        if split >= 0:
            head = body[start:split].decode(errors="replace")
            name = _attribute("name", head)
            if name is not None:
                parts.append((name, _attribute("filename", head), body[split + 4:max(split + 4, following - 2)]))
        current = following
    return parts or None


def _attribute(key: str, head: str) -> str | None:
    # `name="..."` must not match inside `filename="..."`.
    match = re.search(rf'(?<![A-Za-z]){key}="([^"]*)"', head, re.IGNORECASE)
    return match.group(1) if match else None
