# elegoo-remote

Use an Elegoo resin printer from anywhere on your Tailscale network, with a menu bar app (macOS) or tray app (Windows)
that shows what it is doing.

An unofficial community project, not affiliated with or endorsed by ELEGOO.

<p>
  <img src="docs/images/demo.gif" width="320" alt="Panel while printing: pause with confirmation, resume, switching printers">
  <img src="docs/images/printer-info.png" width="320" alt="Printer info section">
</p>

## The problem

Elegoo's SDCP printers (Saturn 4 Ultra, Mars 5 Ultra and similar) only work on the local network:

- ChituManager and CHITUBOX find printers by **UDP broadcast**. There is no "add by IP", and broadcasts do not cross
  Tailscale or any other routed VPN.
- The printer's camera is **RTSP over UDP only**, which does not survive a TCP proxy.
- There is no way to check on a print without opening ChituManager or walking to the printer.

## What this toolkit does

| Part | Runs on | Job |
|---|---|---|
| **Proxy** (`proxy.py`, Docker) | A machine on the printer's LAN that is also on your tailnet | Exposes the printer on that machine's tailnet IP: control and uploads (TCP 3030), discovery (UDP 3000) |
| **Camera relay** (mediamtx, Docker) | Same machine | Pulls the printer's UDP video and re-serves it as HLS and RTSP over TCP |
| **Menu bar app** (`mac/ElegooMenuBar`) | Your Mac | Live status, controls, notifications, camera, and the local discovery relay that makes ChituManager see the printer |
| **Tray app** (`windows/`) | Your Windows PC | The same as the menu bar app; see [Windows tray app](#windows-tray-app) |
| **Mock printer** (`tools/mock_printer.py`) | Anywhere | A virtual printer for demos and testing, no hardware needed |

## Menu bar app features

<p>
  <img src="docs/images/confirm-stop.png" width="320" alt="Stop confirmation inside the panel">
  <img src="docs/images/settings.png" width="320" alt="Settings with the printer list">
</p>

- **Live status in the menu bar**: progress and time left of the print closest to finishing.
- **Several printers**, one tab each, with state, progress, layer, time left and UV LED temperature.
- **Pause, Resume and Stop**, with a confirmation inside the panel.
- **Notifications** when a print finishes, stops or reports an error.
- **Job preview**: the slicer thumbnail from the printer, plus layer height, resin volume and weight.
- **Rotatable 3D view** of the model being printed, when the source STL/OBJ is on your Mac.
- **Camera** inside the panel or in a full-screen window, with an optional second stream per printer (for example a webcam).
- **Printer info**: model, firmware, build volume, free storage, release film usage, self-check and more.
- **Works with ChituManager and CHITUBOX**: the app answers their discovery broadcast, so the printer shows up as if it
  were on your LAN.
- **Keeps a copy of files you send** to the printer (optional).
- **Launch at login**.

## Install

### 1. Server (on the printer's LAN)

You need a machine that is on the same LAN as the printer, runs Docker, and is on your tailnet.

```
git clone https://github.com/tacmesh/elegoo-remote
cd elegoo-remote
```

Tell it where the printer is and which address to listen on:

```
cp .env.example .env
```

| Setting in `.env` | Set it to |
|---|---|
| `PRINTER_IP` | The printer's LAN IP |
| `BIND_IP` | This machine's tailnet IP (`tailscale ip -4`) |
| `RTSP_PORT`, `HLS_PORT` | Optional: camera relay ports, if 8556 or 8890 are taken |

Then start it:

```
docker compose up -d --build
```

Both containers use host networking and listen only on the tailnet IP. Check from another tailnet device with
`nc -vz <tailnet IP> 3030`.

#### More than one printer

ChituManager always talks to port 3030, so every printer needs its own IP address. The first printer uses the server's
own tailnet IP as above. Each additional printer gets a small Tailscale container that joins your tailnet as a separate
device, with its own proxy:

```
cp printer.env.example printer2.env     # PRINTER_IP, TS_HOSTNAME, TS_AUTHKEY (from the Tailscale admin console)
docker compose -p printer2 -f docker-compose.sidecar.yml --env-file printer2.env up -d --build
```

Find the new device's address with `docker compose -p printer2 -f docker-compose.sidecar.yml exec tailscale tailscale ip -4`
and add it as another printer in the app. The server's own Tailscale setup is not touched.

For that printer's camera, add a path to `mediamtx.yml` next to `video` and restart the main stack; the stream is then
at `http://<server tailnet IP>:8890/video2/index.m3u8`:

```yaml
  video2:
    source: rtsp://<second printer LAN IP>:554/video
    rtspTransport: udp
    sourceOnDemand: yes
    sourceOnDemandCloseAfter: 15s
```

This multi-printer server setup has not been run on real hardware yet; the proxy part is tested against the mock printer.

### 2. Menu bar app (macOS 14 or later)

Needs the Xcode command line tools (`xcode-select --install`); full Xcode is not required.

```
mac/ElegooMenuBar/build.sh
cp -R "mac/ElegooMenuBar/build/Elegoo Printer.app" /Applications/
open "/Applications/Elegoo Printer.app"
```

The app is signed ad hoc on your own machine, so there is no Gatekeeper prompt for a local build.

1. Click the printer icon in the menu bar, open **Settings**, then **Add printer**.
2. **Host**: the server's tailnet IP. Press **Detect ID** to fill in the Mainboard ID and name.
3. **Camera** (optional): `http://<tailnet IP>:8890/video/index.m3u8`.
4. Press **Apply**. The printer's card appears within a few seconds.
5. Allow notifications and local network access when macOS asks.
6. Start ChituManager **after** the app. Restart it if it was already running.

### 3. Try it without a printer

```
python3 tools/mock_printer.py
```

Add a printer with host `127.0.0.1:3031` and Mainboard ID `mock000000000001`. The mock prints endless fake jobs and
responds to Pause, Resume and Stop. `--help` lists the options (name, speed, port, UDP discovery).

## How it works

- **Discovery**: ChituManager broadcasts `M99999` on UDP 3000. The app hears it, asks each configured printer host by
  unicast, and passes the answers back. The proxy rewrites the printer's LAN IP in the answer to its own tailnet IP.
- **Control and status**: SDCP V3 over a WebSocket at `ws://<host>:3030/websocket`. The app keeps one connection per
  printer and asks for status every 5 seconds.
- **Uploads**: a plain HTTP POST to port 3030, forwarded unchanged.
- **Keeping copies of uploads**: with this option on, the app tells ChituManager the printer is at `127.0.0.1`, forwards
  everything to the real host and saves uploaded files to `~/Library/Caches/net.tacmesh.elegoo-menubar/uploads`.
  A file is kept until a newer upload replaces it. With several printers this applies to the first one, and ChituManager
  only reaches that printer while the app is running. Turn it off in Settings to connect directly.
- **Camera**: mediamtx pulls `rtsp://<printer>:554/video` over UDP on demand and serves HLS on port 8890 and RTSP over
  TCP on port 8556.

## Status and known limits

Tested with one printer: Saturn 4 Ultra, firmware V1.5.3, SDCP V3.0.0.

| Works | Not yet confirmed |
|---|---|
| Status, progress, thumbnail, printer info | Camera end to end (see below) |
| Discovery relay with ChituManager on macOS | Stop command on a real print |
| Pause on a real print | Upload capture with a real upload (verified against a fake printer only) |
| Several printers (tested with the mock) | Notifications end to end |

- **Camera**: the printer allows two video clients and counts sessions that were not closed properly. If the counter is
  stuck (Printer info shows more streams in use than allowed), power-cycle the printer between prints.
- **3D view** shows the original model, without supports or print orientation. The sliced file is an encrypted CTB that
  nothing here decodes.
- **The second stream** must be something AVPlayer plays over HTTP (HLS or MP4), not RTSP.
- State names come from the SDCP specification; not all were observed on a real printer.

## Troubleshooting

- **Card says offline**: check Tailscale is connected and `nc -vz <tailnet IP> 3030` succeeds; on the server, look at
  `docker logs elegoo-proxy`.
- **Printer missing in ChituManager**: the app must be running first and Settings must show "Discovery relay listening
  on UDP 3000". Then restart ChituManager.
- **ChituManager shows the printer at 127.0.0.1**: expected while "Keep a copy of files sent to the printer" is on.
- **Camera shows nothing**: see the camera note above; `HANDOFF.md` has the full diagnosis.
- **No notifications**: allow "Elegoo Printer" in System Settings, Notifications.

## Windows tray app

`windows/` holds the same app for Windows 10 and 11 (Python with PySide6): a tray icon that shows the progress of the
print closest to finishing, and a panel with everything listed under [Menu bar app features](#menu-bar-app-features).
The camera also plays RTSP addresses, not only HLS.

<p>
  <img src="docs/images/windows-panel.png" width="320" alt="Windows panel with two printers">
  <img src="docs/images/windows-printer-info.png" width="320" alt="Windows panel with the printer info section open">
</p>

Run it from source (Python 3.10 or later):

```
cd windows
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pythonw printer_tray.py
```

Or build a copy that needs no Python: `powershell -ExecutionPolicy Bypass -File windows\build.ps1` makes
`windows\dist\Elegoo Printer\Elegoo Printer.exe`.

- Windows hides new tray icons: open the `^` overflow next to the clock and drag the ring icon onto the taskbar.
  The panel opens by itself on the first run, while no printer is set up.
- Setup is the same as on the Mac: **Settings**, **Add printer**, host, **Detect ID**, **Apply**.
- Allow the app through Windows Firewall when asked (the discovery relay listens on UDP 3000).
- Settings are in `%APPDATA%\elegoo-remote\settings.json`; the log and the copies of sent files are in
  `%LOCALAPPDATA%\elegoo-remote`.
- To try it without a printer, start `tools\mock_printer.py` and run
  `python printer_tray.py --show --printers "[{\"host\": \"127.0.0.1:3031\", \"mainboardID\": \"mock000000000001\"}]"`.

It connects to a real Saturn 4 Ultra through the proxy and shows its status; everything else was tested against the
mock printer. Not yet tried: controls and the camera on a real printer, and whether ChituManager on Windows finds the
printer through the discovery relay and accepts `127.0.0.1` as its address. If it does not, turn off "Keep a copy of
files sent to the printer".

## Development

- `HANDOFF.md`: working notes from the sessions that built this: protocol details (SDCP commands, what the printer
  reports), open problems, and what was and was not verified on each platform.
- The Mac app builds with `swift build --build-system native` and the command line tools alone. Its views avoid `@State`
  because those tools ship no SwiftUI macro plugin.
- The README pictures are rendered by the app itself from two mock printers:
  `ElegooMenuBar --screenshots docs/images -printers '<hex JSON>' -captureUploads NO`, and on Windows
  `python printer_tray.py --screenshots <folder> --printers "<JSON>"`.
- The Windows app's `sdcp.py`, `relay.py` and `capture.py` use no Qt and can be exercised on their own.

## License

[MIT](LICENSE).
