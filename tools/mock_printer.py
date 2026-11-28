#!/usr/bin/env python3
"""Virtual SDCP V3 resin printer for demos and tests. Standard library only.

Serves the WebSocket (`/websocket`) and the job thumbnail on one TCP port, and optionally answers UDP discovery.
It prints an endless series of fake jobs and honours pause (129), stop (130) and resume (131).

    python3 tools/mock_printer.py                  # 127.0.0.1:3031, about 15 minutes per job
    python3 tools/mock_printer.py --port 3030 --bind 0.0.0.0 --udp 3000   # stand in for a real printer

In the apps, add a printer with host `127.0.0.1:3031` and Mainboard ID `mock000000000001`.
"""
import argparse, asyncio, base64, hashlib, json, math, struct, time, uuid

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--bind", default="127.0.0.1")
ap.add_argument("--port", type=int, default=3031)
ap.add_argument("--udp", type=int, default=0, help="also answer M99999 discovery on this UDP port")
ap.add_argument("--id", default="mock000000000001")
ap.add_argument("--name", default="Demo Mars")
ap.add_argument("--machine", default="Mars 5 Ultra")
ap.add_argument("--job", type=int, default=0, help="index of the first fake job (file name and thumbnail colour)")
ap.add_argument("--layers", type=int, default=600)
ap.add_argument("--layer-seconds", type=float, default=1.5, help="real seconds per simulated layer")
ap.add_argument("--start", type=float, default=0.35, help="fraction of the first job already printed")
args = ap.parse_args()

LAYER_MS = 9000  # reported print time per layer, so the remaining time looks realistic
FILES = ["Benchy.stl_1_0.05_2.5.ctb", "Dragon_bust.stl_1_0.03_2.2.ctb", "Gear_set.stl_1_0.05_2.5.ctb"]


class Printer:
    """Status codes: 0 idle, 2 descending, 3 exposing, 4 lifting, 5 pausing, 6 paused, 7 stopping, 8 stopped, 9 complete."""

    def __init__(self):
        self.job = args.job
        self.new_job(int(args.layers * args.start))
        self.film = 12840

    def new_job(self, layer=0):
        self.file = FILES[self.job % len(FILES)]
        self.job += 1
        self.task = str(uuid.uuid4())
        self.layer = layer
        self.status = 3
        self.until = 0.0   # when the current transitional state ends
        self.phase = 0.0

    def tick(self, dt):
        now = time.time()
        s = self.status
        if s in (2, 3, 4):
            self.phase += dt
            f = self.phase / args.layer_seconds
            if f >= 1:
                self.phase = 0.0
                self.layer += 1
                self.film += 1
                if self.layer >= args.layers:
                    self.layer, self.status, self.until = args.layers, 9, now + 30
                    return
                f = 0
            # A resume holds "descending" until the plate is back down.
            if now >= self.until:
                self.status = 3 if f < 0.55 else 4 if f < 0.8 else 2
        elif s == 5 and now >= self.until:
            self.status = 6
        elif s == 7 and now >= self.until:
            self.status, self.until = 8, now + 20
        elif s == 8 and now >= self.until:
            self.status, self.until = 0, now + 20
        elif s in (9, 0) and now >= self.until:
            self.new_job()

    def command(self, cmd):
        """Returns the Ack: 0 accepted, 1 refused."""
        now = time.time()
        if cmd == 129 and self.status in (2, 3, 4):
            self.status, self.until = 5, now + 3
        elif cmd == 131 and self.status == 6:
            self.status, self.until = 2, now + 2
        elif cmd == 130 and self.status in (2, 3, 4, 5, 6):
            self.status, self.until = 7, now + 3
        else:
            return 1
        return 0

    def status_frame(self):
        return {"Status": {
            "CurrentStatus": [1 if self.status not in (0, 8, 9) else 0], "ReleaseFilm": self.film,
            "TempOfUVLED": 31.5 + 2 * math.sin(time.time() / 40), "TimeLapseStatus": 0,
            "PrintInfo": {"Status": self.status, "CurrentLayer": self.layer, "TotalLayer": args.layers,
                          "CurrentTicks": self.layer * LAYER_MS, "TotalTicks": args.layers * LAYER_MS,
                          "ErrorNumber": 0, "Filename": self.file if self.status != 0 else "",
                          "TaskId": self.task if self.status != 0 else ""}},
            "MainboardID": args.id, "TimeStamp": int(time.time()), "Topic": "sdcp/status/" + args.id}

    def attributes(self):
        return {"Name": args.name, "MachineName": args.machine, "BrandName": "ELEGOO", "ProtocolVersion": "V3.0.0",
                "FirmwareVersion": "V1.4.2 (mock)", "Resolution": "8520x4320", "XYZsize": "153.36x77.76x165",
                "MainboardIP": args.bind, "MainboardID": args.id, "NumberOfVideoStreamConnected": 0,
                "MaximumVideoStreamAllowed": 2, "NetworkStatus": "wlan", "UsbDiskStatus": 1,
                "Capabilities": ["FILE_TRANSFER", "PRINT_CONTROL"], "SupportFileType": ["CTB", "GOO"],
                "DevicesStatus": {"TempSensorStatusOfUVLED": 1, "LCDStatus": 1, "SgStatus": 1, "ZMotorStatus": 1,
                                  "RotateMotorStatus": 1, "RelaseFilmState": 1},
                "ReleaseFilmMax": 60000, "CameraStatus": 0, "RemainingMemory": 3_400_000_000}

    def task_detail(self):
        return {"Thumbnail": f"http://{args.bind}:{args.port}/thumb/{self.task}.bmp",
                "TaskName": "/media/mmcblk0p3/" + self.file, "TaskId": self.task, "TaskStatus": 0,
                "AlreadyPrintLayer": self.layer,
                "SliceInformation": {"layer_height": 0.05, "total_layer_numbers": args.layers,
                                     "volume": 24.0 + 9 * (self.job % 3), "weight": 26.4 + 10 * (self.job % 3)}}


def thumbnail(seed):
    """400x300 32-bit top-down BMP of a shaded ball on a dark background; the colour varies per job."""
    w, h, r = 400, 300, 105
    hue = [(255, 150, 40), (70, 200, 120), (190, 110, 255)][seed % 3]
    rows = bytearray()
    for y in range(h):
        for x in range(w):
            dx, dy = (x - w / 2) / r, (y - h / 2 - 5) / r
            d = dx * dx + dy * dy
            if d < 1:
                z = math.sqrt(1 - d)
                light = max(0.0, -0.45 * dx - 0.55 * dy + 0.7 * z) ** 1.3
                c = [min(255, int(v * (0.18 + 0.95 * light))) for v in hue]
            else:
                c = [18, 18, 20]
            rows += bytes((c[2], c[1], c[0], 255))
    header = b"BM" + struct.pack("<IHHI", 54 + len(rows), 0, 0, 54)
    return header + struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, len(rows), 2835, 2835, 0, 0) + bytes(rows)


printer = Printer()
thumbs = {}


def ws_frame(text):
    data = text.encode()
    n = len(data)
    head = bytes([0x81, n]) if n < 126 else bytes([0x81, 126]) + struct.pack(">H", n) if n < 65536 \
        else bytes([0x81, 127]) + struct.pack(">Q", n)
    return head + data


async def ws_read(reader):
    """Returns (opcode, payload) of one client frame."""
    b = await reader.readexactly(2)
    op, n = b[0] & 0x0F, b[1] & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if b[1] & 0x80 else b"\0\0\0\0"
    data = await reader.readexactly(n)
    return op, bytes(c ^ mask[i % 4] for i, c in enumerate(data))


async def handle(reader, writer):
    try:
        head = (await reader.readuntil(b"\r\n\r\n")).decode(errors="replace")
        path = head.split(" ", 2)[1] if head.count(" ") >= 2 else "/"
        headers = {k.strip().lower(): v.strip() for k, v in
                   (line.split(":", 1) for line in head.split("\r\n")[1:] if ":" in line)}
        if "upgrade" not in headers:
            if path.startswith("/thumb/"):
                body = thumbs.setdefault(printer.job, thumbnail(printer.job))
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: image/bmp\r\nContent-Length: %d\r\n"
                             b"Connection: close\r\n\r\n" % len(body) + body)
            else:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        accept = base64.b64encode(hashlib.sha1(
            (headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        while True:
            op, payload = await ws_read(reader)
            if op == 8:
                return
            if op == 9:
                writer.write(bytes([0x8A, len(payload)]) + payload)
                continue
            if op != 1:
                continue
            req = json.loads(payload).get("Data", {})
            cmd = req.get("Cmd")
            reply = {"Ack": 0}
            if cmd in (129, 130, 131):
                reply = {"Ack": printer.command(cmd)}
                print(time.strftime("%H:%M:%S"), {129: "pause", 130: "stop", 131: "resume"}[cmd],
                      "accepted" if reply["Ack"] == 0 else "refused", flush=True)
            elif cmd == 321:
                reply = {"Ack": 0, "HistoryDetailList": [printer.task_detail()]}
            writer.write(ws_frame(json.dumps({
                "Id": uuid.uuid4().hex, "Topic": "sdcp/response/" + args.id,
                "Data": {"Cmd": cmd, "Data": reply, "RequestID": req.get("RequestID"),
                         "MainboardID": args.id, "TimeStamp": int(time.time())}})))
            if cmd == 1:
                writer.write(ws_frame(json.dumps({"Attributes": printer.attributes(), "MainboardID": args.id,
                                                  "Topic": "sdcp/attributes/" + args.id})))
            else:
                writer.write(ws_frame(json.dumps(printer.status_frame())))
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError, KeyError, ValueError):
        pass
    finally:
        writer.close()


class Discovery(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data.startswith(b"M99999"):
            a = printer.attributes()
            self.transport.sendto(json.dumps({"Id": uuid.uuid4().hex, "Data": {
                k: a[k] for k in ("Name", "MachineName", "BrandName", "MainboardIP", "MainboardID",
                                  "ProtocolVersion", "FirmwareVersion")}}).encode(), addr)


async def main():
    server = await asyncio.start_server(handle, args.bind, args.port)
    if args.udp:
        await asyncio.get_running_loop().create_datagram_endpoint(Discovery, local_addr=(args.bind, args.udp))
    print(f"mock printer '{args.name}' ({args.id}) on {args.bind}:{args.port}", flush=True)
    async with server:
        last = time.time()
        while True:
            await asyncio.sleep(0.1)
            now = time.time()
            printer.tick(now - last)
            last = now

try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
