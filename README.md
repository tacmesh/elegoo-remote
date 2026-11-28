# elegoo-bridge

Proxy so tailnet clients can use an Elegoo Saturn 4 Ultra (SDCP V3, fw V1.5.3) through the
Docker host's Tailscale IP, when the printer's LAN IP isn't reachable over Tailscale.

## Server (runs on the host on the printer's LAN)
- TCP 3030 (HTTP upload + WebSocket `/websocket`) and TCP 554 (RTSP video): transparent, no timeouts, keepalives on.
- UDP 3000 discovery: forwards `M99999` to the printer and rewrites `Data.MainboardIP` to the host's tailnet IP.
- Host networking, bound only to `BIND_IP`. Configure via env in `docker-compose.yml`
  (`PRINTER_IP`, `BIND_IP`, `PUBLIC_IP`, `TCP_PORTS`, `UDP_PORT`).

```
docker compose up -d --build
```

## Mac client (ChituManager has no manual-add)
ChituManager discovers printers by UDP broadcast, which doesn't cross Tailscale. The SwiftBar plugin below
also runs a discovery relay: on each refresh it starts `printer.5s.py relay` (detached) if it isn't running; the relay
listens on UDP 3000, forwards `M99999` to the host proxy by unicast and returns the rewritten reply.
Allow incoming connections if macOS asks. Start SwiftBar before ChituManager. The relay keeps running if SwiftBar quits
(`pkill -f "printer.5s.py relay"` to stop it). Status: the Mac side is untested.

## Where the printer reports its own IP (not rewritten)
- WebSocket Cmd 1 attributes: `MainboardIP` = LAN IP.
- WebSocket Cmd 386 (video): `VideoUrl` = `rtsp://<LAN IP>:554/video`.
- Cmd 0 status: no IP.
Use RTSP over TCP: `ffplay -rtsp_transport tcp rtsp://<tailnet IP>/video`. The proxy forwards TCP only.

## Menu bar app (macOS, native)
`mac/ElegooMenuBar` is a SwiftUI menu bar app that replaces the SwiftBar plugin: live status and progress, Pause/Resume/Stop,
finish/stop/error notifications, a camera window (HLS from mediamtx on `:8890`) and the built-in UDP 3000 discovery relay
for ChituManager. It keeps one WebSocket open instead of reconnecting every 5 s.

```
mac/ElegooMenuBar/build.sh
open "mac/ElegooMenuBar/build/Elegoo Printer.app"   # or copy it to /Applications first
```

Extras: the panel shows the printer's slicer thumbnail (Cmd 321); clicking it opens a rotatable 3D view of the source
STL/OBJ, found on the Mac by name. With "Keep a copy of files sent to the printer" on (default), the relay advertises
`127.0.0.1` and the app forwards TCP 3030 to the proxy while saving uploads to
`~/Library/Caches/net.tacmesh.elegoo-menubar/uploads` (kept until a newer upload replaces them). ChituManager then only
reaches the printer while the app runs; turn the option off to advertise the proxy IP directly.

Needs macOS 14+ and only the Xcode command line tools. Settings in the panel holds the printer list: name, host,
Mainboard ID ("Detect ID" asks the host's discovery port), camera URL and an optional second stream URL per printer.
Each printer gets its own card with status, controls and a "Printer info" section; "Launch at login" is there too.
With several printers, upload capture applies to the first one. Remove the SwiftBar plugin and run
`pkill -f "printer.5s.py relay"` when switching, otherwise you get every notification twice.
The views avoid `@State` because the command line tools ship no SwiftUI macro plugin.
Status: status display and discovery relay verified against the live printer; control buttons, notifications and the
camera window are untested (see HANDOFF.md).

## Menu bar widget (macOS, SwiftBar, superseded by the app above)
`mac/printer.5s.py` is a SwiftBar plugin that refreshes every 5s. It shows `🖨 42% · 3h10m` while printing, the state
when idle and `🖨 offline` if unreachable. The dropdown has file, layer, time left, UV LED temp and "Camera" (opens the mediamtx HLS page in the browser).
It sends a notification when a print finishes, stops or errors. It also runs the discovery relay (see above).

### Install
1. Install SwiftBar: `brew install --cask swiftbar` (or from swiftbar.app). 
2. Launch SwiftBar and choose a plugin folder when asked (e.g. `~/SwiftBar`).
3. Copy the plugin there and make it executable:
   ```
   cp mac/printer.5s.py ~/SwiftBar/ && chmod +x ~/SwiftBar/printer.5s.py
   ```
4. Click the SwiftBar menu bar item, then Refresh All. The printer item should appear.
5. Allow notifications for SwiftBar (System Settings, Notifications) and incoming connections for Python if asked.
6. Optional: SwiftBar Preferences, enable "Launch at login".
7. Start SwiftBar before ChituManager so the relay holds UDP 3000 first.

### Configuration
Environment variables (SwiftBar: right-click the plugin, then Set Environment Variables): `PRINTER_HOST`
(default `100.64.0.10`), `PRINTER_ID` (default `0123456789abcdef`), `RELAY_PORT` (default `3000`).

### Updating
Copy the new `printer.5s.py` over the old one. Then `pkill -f "printer.5s.py relay"` so the new relay code is picked up,
and refresh SwiftBar.

### Troubleshooting
- `🖨 offline`: check Tailscale is up and `nc -vz 100.64.0.10 3030` connects; check `docker logs elegoo-proxy` on the host.
- Printer missing in ChituManager: run `pgrep -fl "printer.5s.py relay"`; if empty, refresh SwiftBar. Quit and restart ChituManager
  after the relay is running.
- No notifications: allow SwiftBar in System Settings, Notifications.
- Camera shows nothing: see HANDOFF.md (printer video stream count / UDP-only RTSP).
- State names come from the SDCP spec and aren't all verified on this printer.

## Windows tray app
`windows/printer_tray.py` (pystray + Pillow): progress-ring tray icon, status menu, Pause/Resume/Stop, Camera link,
notifications and the same discovery relay. `pip install -r windows/requirements.txt`, then `pythonw windows/printer_tray.py`.
Untested on Windows. See HANDOFF.md.
