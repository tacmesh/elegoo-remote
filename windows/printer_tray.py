#!/usr/bin/env python3
"""Windows system-tray monitor for the Elegoo Saturn 4 Ultra via the holonet proxy.

Shows progress in the tray icon, a menu with status, Pause/Resume/Stop, a camera link,
finish/stop/error notifications, and runs the UDP-3000 discovery relay for ChituManager.
Install: pip install -r requirements.txt ; run: pythonw printer_tray.py   (UNTESTED on Windows)
"""
import base64, ctypes, json, os, socket, struct, sys, threading, time, uuid, webbrowser

HOST = os.environ.get("PRINTER_HOST", "TAILNET_IP")  # the proxy's tailnet address
MID = os.environ.get("PRINTER_ID", "MAINBOARD_ID")  # from the discovery reply
CAMERA_URL = os.environ.get("CAMERA_URL", f"http://{HOST}:8890/video")
RELAY_PORT = int(os.environ.get("RELAY_PORT", "3000"))
# SDCP V3 PrintInfo.Status (from the spec; not all verified on this printer)
STATES = {0: "Idle", 1: "Homing", 2: "Descending", 3: "Exposing", 4: "Lifting", 5: "Pausing",
          6: "Paused", 7: "Stopping", 8: "Stopped", 9: "Complete", 10: "File checking"}
CMD = {"pause": 129, "stop": 130, "resume": 131}


def frames(buf):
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
    """Send an SDCP command over the WebSocket; return the first frame containing key `want`
    (or, for want == 'Data', the command's own response data)."""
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


def hms(ms):
    s = max(0, int(ms // 1000))
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def relay():
    """Answer ChituManager's UDP broadcast discovery by relaying to the holonet proxy."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0", RELAY_PORT))
    except OSError:
        return  # port taken (ChituManager or another relay); skip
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


def main():
    import pystray
    from PIL import Image, ImageDraw

    state = {"st": None, "err": None, "last": None}

    def icon_image(pct, color):
        im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.ellipse((4, 4, 60, 60), outline=(120, 120, 120, 255), width=8)
        if pct:
            d.arc((4, 4, 60, 60), -90, -90 + 360 * pct / 100, fill=color, width=8)
        else:
            d.ellipse((22, 22, 42, 42), fill=color)
        return im

    def info():
        st, e = state["st"], state["err"]
        if e or not st:
            return ["Offline" + (f": {e}" if e else "")]
        p = st.get("PrintInfo", {})
        cur, tot = p.get("CurrentLayer", 0), p.get("TotalLayer", 0)
        pct = int(100 * cur / tot) if tot else 0
        lines = [STATES.get(p.get("Status"), f"state {p.get('Status')}"), p.get("Filename", "")[:48],
                 f"Layer {cur}/{tot} ({pct}%)"]
        if p.get("Status") not in (0, 8, 9, None):
            lines.append(f"{hms(p.get('TotalTicks', 0) - p.get('CurrentTicks', 0))} remaining")
        lines.append(f"UV LED {st.get('TempOfUVLED', 0):.1f} C")
        return [l for l in lines if l]

    def status_code():
        st = state["st"]
        return st.get("PrintInfo", {}).get("Status") if st else None

    def control(name):
        if name == "stop" and ctypes.windll.user32.MessageBoxW(
                0, "Stop and cancel the current print? This cannot be undone.", "Stop print",
                0x00000004 | 0x00000030 | 0x00000100) != 6:  # MB_YESNO | MB_ICONWARNING | DEFBUTTON2
            return
        try:
            ok = request(CMD[name], {}, want="Data").get("Ack") == 0
        except Exception as ex:
            ok = False
        icon.notify(f"{name.capitalize()} {'sent' if ok else 'failed'}", "Printer")

    def menu():
        items = [pystray.MenuItem(l, None, enabled=False) for l in info()]
        items.append(pystray.Menu.SEPARATOR)
        sc = status_code()
        if sc == 6:
            items.append(pystray.MenuItem("Resume", lambda: control("resume")))
        elif sc not in (None, 0, 8, 9):
            items.append(pystray.MenuItem("Pause", lambda: control("pause")))
        if sc not in (None, 0, 8, 9):
            items.append(pystray.MenuItem("Stop print...", lambda: control("stop")))
        items += [pystray.Menu.SEPARATOR, pystray.MenuItem("Camera", lambda: webbrowser.open(CAMERA_URL)),
                  pystray.MenuItem("Quit", lambda: icon.stop())]
        return pystray.Menu(*items)

    icon = pystray.Icon("elegoo", icon_image(0, (128, 128, 128, 255)), "Printer", menu=menu())

    def poll():
        while True:
            try:
                st = request(0, want="Status")
                state["st"], state["err"] = st, None
                p = st.get("PrintInfo", {})
                code, cur, tot = p.get("Status"), p.get("CurrentLayer", 0), p.get("TotalLayer", 0)
                pct = int(100 * cur / tot) if tot else 0
                active = code not in (0, 8, 9, None)
                color = {6: (255, 159, 10, 255), 5: (255, 159, 10, 255), 8: (255, 59, 48, 255),
                         7: (255, 59, 48, 255), 9: (10, 132, 255, 255)}.get(code, (52, 199, 89, 255) if active else (128, 128, 128, 255))
                if p.get("ErrorNumber"):
                    color = (255, 59, 48, 255)
                icon.icon = icon_image(pct if active else 0, color)
                icon.title = f"Printer: {STATES.get(code, code)}" + (f" {pct}% - {hms(p.get('TotalTicks', 0) - p.get('CurrentTicks', 0))}" if active else "")
                last, name = state["last"], p.get("Filename", "")
                if last:
                    was = last["code"] not in (0, 8, 9, None)
                    if was and code == 9:
                        icon.notify(name, "Print finished")
                    elif was and code in (0, 8):
                        icon.notify(name, "Print stopped")
                    elif p.get("ErrorNumber") and p.get("ErrorNumber") != last["err"]:
                        icon.notify(f"code {p['ErrorNumber']} - {name}", "Printer error")
                state["last"] = {"code": code, "err": p.get("ErrorNumber", 0)}
            except Exception as ex:
                state["st"], state["err"] = None, str(ex)
                icon.icon = icon_image(0, (128, 128, 128, 255))
                icon.title = "Printer: offline"
            icon.menu = menu()
            icon.update_menu()
            time.sleep(5)

    threading.Thread(target=relay, daemon=True).start()
    threading.Thread(target=poll, daemon=True).start()
    icon.run()


if __name__ == "__main__":
    main()
