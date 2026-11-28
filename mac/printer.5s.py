#!/usr/bin/env python3
# <xbar.title>Elegoo printer</xbar.title>
# <xbar.desc>Saturn 4 Ultra status via holonet elegoo-bridge proxy</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
import base64, json, os, socket, struct, sys, time, uuid

HOST = os.environ.get("PRINTER_HOST", "100.64.0.10")
MID = os.environ.get("PRINTER_ID", "0123456789abcdef")
# SDCP V3 PrintInfo.Status (from the SDCP spec, not all verified on this printer)
STATES = {0: "Idle", 1: "Homing", 2: "Descending", 3: "Exposing", 4: "Lifting", 5: "Pausing",
          6: "Paused", 7: "Stopping", 8: "Stopped", 9: "Complete", 10: "File checking"}


def frames(buf):
    """Yield text payloads of unmasked server frames from buf."""
    i = 0
    while i + 2 <= len(buf):
        op, n = buf[i] & 0x0F, buf[i + 1] & 0x7F
        i += 2
        if n == 126:
            n = struct.unpack(">H", buf[i:i + 2])[0]; i += 2
        elif n == 127:
            n = struct.unpack(">Q", buf[i:i + 8])[0]; i += 8
        if i + n > len(buf):
            return
        if op == 1:
            yield buf[i:i + n].decode(errors="replace")
        i += n


def fetch():
    s = socket.create_connection((HOST, 3030), 4)
    s.settimeout(4)
    k = base64.b64encode(os.urandom(16)).decode()
    s.sendall(f"GET /websocket HTTP/1.1\r\nHost: {HOST}:3030\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              f"Sec-WebSocket-Key: {k}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
    hs = b""
    while b"\r\n\r\n" not in hs:
        hs += s.recv(4096)
    buf = hs.split(b"\r\n\r\n", 1)[1]
    d = json.dumps({"Id": uuid.uuid4().hex, "Topic": "sdcp/request/" + MID,
                    "Data": {"Cmd": 0, "Data": {}, "RequestID": uuid.uuid4().hex,
                             "MainboardID": MID, "TimeStamp": int(time.time()), "From": 0}}).encode()
    m = os.urandom(4)
    hdr = bytes([0x81, 0x80 | len(d)]) if len(d) < 126 else bytes([0x81, 0xFE]) + struct.pack(">H", len(d))
    s.sendall(hdr + m + bytes(b ^ m[j % 4] for j, b in enumerate(d)))
    end = time.time() + 4
    while time.time() < end:
        for t in frames(buf):
            j = json.loads(t)
            if "Status" in j:
                s.close()
                return j["Status"]
        buf += s.recv(65536)
    raise TimeoutError("no status")


def hms(ms):
    s = max(0, int(ms // 1000))
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


try:
    st = fetch()
    p = st.get("PrintInfo", {})
    state = STATES.get(p.get("Status"), f"state {p.get('Status')}")
    cur, tot = p.get("CurrentLayer", 0), p.get("TotalLayer", 0)
    active = p.get("Status") not in (0, 8, 9, None)
    pct = int(100 * cur / tot) if tot else 0
    left = hms(p.get("TotalTicks", 0) - p.get("CurrentTicks", 0))
    if active:
        print(f"🖨 {pct}% · {left} | font=Menlo size=12")
    else:
        print(f"🖨 {state} | font=Menlo size=12")
    print("---")
    print(f"State: {state}")
    if p.get("Filename"):
        print(f"File: {p['Filename']}")
    print(f"Layer: {cur}/{tot} ({pct}%)")
    if active:
        print(f"Time left: {left}")
    if p.get("ErrorNumber"):
        print(f"Error: {p['ErrorNumber']} | color=red")
    print(f"UV LED temp: {st.get('TempOfUVLED', 0):.1f}°C")
except Exception as e:
    print("🖨 offline | color=gray")
    print("---")
    print(f"{HOST}: {e}")
