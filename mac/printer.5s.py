#!/usr/bin/env python3
# <xbar.title>Elegoo printer</xbar.title>
# <xbar.desc>Saturn 4 Ultra status via holonet elegoo-bridge proxy</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
import base64, json, os, socket, struct, sys, time, uuid

HOST = os.environ.get("PRINTER_HOST", "TAILNET_IP")  # the proxy's tailnet address
MID = os.environ.get("PRINTER_ID", "MAINBOARD_ID")  # from the discovery reply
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


CAMERA_URL = os.environ.get("CAMERA_URL", f"http://{HOST}:8890/video")  # mediamtx HLS page
CTL = {"pause": (129, "Pause print?", False), "resume": (131, "Resume print?", False),
       "stop": (130, "Stop and cancel the current print? This cannot be undone.", True)}


def control(name):
    """Send an SDCP pause/resume/stop command. Stop asks for confirmation first."""
    cmd, question, confirm = CTL[name]
    if confirm:
        r = os.popen("osascript -e " + json.dumps(
            f'display dialog {json.dumps(question)} buttons {{"Cancel", "Stop print"}} default button "Cancel" '
            'with icon caution')).read()
        if "Stop print" not in r:
            return
    try:
        resp = request(cmd, {}, want="Data")
        ok = resp.get("Ack") == 0
    except Exception as e:
        ok, resp = False, str(e)
    notify("Printer", f"{name.capitalize()} {'sent' if ok else 'failed: ' + str(resp)}")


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
if len(sys.argv) > 2 and sys.argv[1] == "ctl" and sys.argv[2] in CTL:
    control(sys.argv[2])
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
    me = os.path.abspath(sys.argv[0])
    color = {3: "#34C759", 4: "#34C759", 2: "#34C759", 1: "#34C759", 6: "#FF9F0A", 5: "#FF9F0A",
             8: "#FF3B30", 7: "#FF3B30", 9: "#0A84FF"}.get(p.get("Status"), "#8E8E93")
    if p.get("ErrorNumber"):
        color = "#FF3B30"
    if active:
        print(f"{pct}% · {left} | sfimage=printer.fill sfcolor={color}")
    else:
        print(f"{state} | sfimage=printer.fill sfcolor={color}")
    print("---")
    print(f"{state} | size=15 color={color}")
    if p.get("Filename"):
        print(f"{p['Filename'][:48]} | size=11 color=gray")
    filled = round(20 * pct / 100)
    print(f"{'█' * filled}{'░' * (20 - filled)}  {pct}% | font=Menlo size=12 color={color}")
    print(f"Layer {cur} / {tot} | sfimage=square.stack.3d.up")
    if active:
        print(f"{left} remaining | sfimage=clock")
    if p.get("ErrorNumber"):
        print(f"Error code {p['ErrorNumber']} | sfimage=exclamationmark.triangle color=red")
    print(f"UV LED {st.get('TempOfUVLED', 0):.1f}°C | sfimage=thermometer.medium")
    print("---")
    btn = f"bash={me} terminal=false refresh=true"
    if p.get("Status") == 6:
        print(f"Resume | sfimage=play.fill {btn} param1=ctl param2=resume")
    elif active:
        print(f"Pause | sfimage=pause.fill {btn} param1=ctl param2=pause")
    if p.get("Status") not in (0, 8, 9, None):
        print(f"Stop print… | sfimage=stop.fill sfcolor=red {btn} param1=ctl param2=stop")
    print("---")
    print(f"Camera | sfimage=video.fill href={CAMERA_URL}")
except Exception as e:
    print("offline | sfimage=printer.fill sfcolor=gray")
    print("---")
    print(f"{HOST}: {e}")
