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


def request(cmd, data=None, want=None):
    """Send an SDCP command over the WebSocket; return first JSON frame containing key `want`."""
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
                    "Data": {"Cmd": cmd, "Data": data or {}, "RequestID": uuid.uuid4().hex,
                             "MainboardID": MID, "TimeStamp": int(time.time()), "From": 0}}).encode()
    m = os.urandom(4)
    hdr = bytes([0x81, 0x80 | len(d)]) if len(d) < 126 else bytes([0x81, 0xFE]) + struct.pack(">H", len(d))
    s.sendall(hdr + m + bytes(b ^ m[j % 4] for j, b in enumerate(d)))
    end = time.time() + 4
    while time.time() < end:
        for t in frames(buf):
            j = json.loads(t)
            if want in j or (want == "Data" and j.get("Data", {}).get("Cmd") == cmd):
                s.close()
                return j[want] if want in j else j["Data"]["Data"]
        buf += s.recv(65536)
    raise TimeoutError("no reply")


def fetch():
    return request(0, want="Status")


def camera():
    """Enable the printer's video stream and open it in VLC (RTSP over TCP)."""
    r = request(386, {"Enable": 1}, want="Data")
    url = f"rtsp://{HOST}:554/video"
    vlc = "/Applications/VLC.app/Contents/MacOS/VLC"
    os.execv(vlc, [vlc, "--rtsp-tcp", url]) if os.path.exists(vlc) else os.system(f"open '{url}'")


def notify(title, msg):
    os.system("osascript -e " + json.dumps(f'display notification {json.dumps(msg)} with title {json.dumps(title)} sound name "Glass"'))


STATE_FILE = os.path.expanduser("~/Library/Caches/elegoo-printer-last.json")


def check_transition(p):
    """Notify when a print goes from active to complete/stopped, or a new error appears."""
    try:
        last = json.load(open(STATE_FILE))
    except Exception:
        last = None
    cur = {"status": p.get("Status"), "err": p.get("ErrorNumber", 0), "file": p.get("Filename", "")}
    if last:
        was_active = last["status"] not in (0, 8, 9, None)
        name = cur["file"] or last["file"]
        if was_active and cur["status"] == 9:
            notify("Print finished", name)
        elif was_active and cur["status"] in (0, 8):
            notify("Print stopped", name)
        elif cur["err"] and cur["err"] != last["err"]:
            notify("Printer error", f"code {cur['err']} - {name}")
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    json.dump(cur, open(STATE_FILE, "w"))


def hms(ms):
    s = max(0, int(ms // 1000))
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


RELAY_PORT = int(os.environ.get("RELAY_PORT", "3000"))
PID_FILE = os.path.expanduser("~/Library/Caches/elegoo-relay.pid")


def relay():
    """Answer ChituManager's UDP broadcast discovery by relaying to the holonet proxy."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("0.0.0.0", RELAY_PORT))
    os.makedirs(os.path.dirname(PID_FILE), exist_ok=True)
    open(PID_FILE, "w").write(str(os.getpid()))
    while True:
        data, addr = s.recvfrom(4096)
        if not data.startswith(b"M99999"):
            continue
        q = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        q.settimeout(3)
        try:
            q.sendto(data, (HOST, 3000))
            s.sendto(q.recvfrom(65535)[0], addr)
        except OSError:
            pass
        finally:
            q.close()


def ensure_relay():
    """Start the relay detached if it is not already running."""
    try:
        os.kill(int(open(PID_FILE).read()), 0)
        return
    except (OSError, ValueError):
        pass
    import subprocess
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "relay"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if len(sys.argv) > 1 and sys.argv[1] == "relay":
    relay()
    sys.exit()
if len(sys.argv) > 1 and sys.argv[1] == "camera":
    camera()
    sys.exit()
ensure_relay()

try:
    st = fetch()
    p = st.get("PrintInfo", {})
    check_transition(p)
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
    print("---")
    print(f"Open camera (VLC) | bash={os.path.abspath(sys.argv[0])} param1=camera terminal=false")
except Exception as e:
    print("🖨 offline | color=gray")
    print("---")
    print(f"{HOST}: {e}")
