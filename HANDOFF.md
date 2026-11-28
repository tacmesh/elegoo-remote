# Handoff: elegoo-bridge (read this first)

For a fresh Claude Code session on the Mac (SwiftUI app) or Windows (tray app). Context from the holonet session that built this.

## Goal
Use an Elegoo Saturn 4 Ultra ("Martika", fw V1.5.3, SDCP V3.0.0, LAN 192.168.1.50, MainboardID `0123456789abcdef`)
from tailnet clients through the host `holonet` (LAN 192.168.1.2, tailnet 100.64.0.10). Clients can't reach the
printer's LAN IP over Tailscale. Do NOT change Tailscale settings/routing on holonet.

## What exists and works (verified on holonet)
- `proxy.py` + `docker-compose.yml` (service `elegoo-proxy`, host networking, bound to 100.64.0.10):
  TCP 3030 (upload + WebSocket `/websocket`) and TCP 554 (RTSP, see camera problem) transparent proxy; UDP 3000
  discovery proxy that rewrites `Data.MainboardIP` to the tailnet IP. Running on holonet, tested end to end from holonet.
- ChituManager (Mac) discovers printers by UDP **broadcast** only, no manual add. Broadcasts don't cross Tailscale, so the
  Mac needs a local relay: `mac/printer.5s.py` (SwiftBar plugin) starts `printer.5s.py relay` detached; it listens on
  UDP 3000 and relays `M99999` to holonet. **User confirmed this works on the Mac**, and the widget shows up.
- `mac/printer.5s.py`: SwiftBar widget (status, progress bar, notifications on finish/stop/error, pause/resume/stop menu).
  Display verified against the live printer; control buttons and notifications NOT tested end to end.
- `windows/printer_tray.py`: pystray tray app, same features. Protocol code verified from Linux against the live printer;
  the GUI part has never been run on Windows.

## SDCP facts learned (V3, WebSocket ws://<host>:3030/websocket)
- Request: `{"Id":uuid,"Topic":"sdcp/request/<MainboardID>","Data":{"Cmd":N,"Data":{},"RequestID":uuid,"MainboardID":..,"TimeStamp":..,"From":0}}`.
  Replies come as `sdcp/response/...`; the printer also pushes `sdcp/status/...` frames (Status.PrintInfo) after a Cmd 0.
- Cmd 0 = status (PrintInfo.Status, CurrentLayer/TotalLayer, CurrentTicks/TotalTicks in ms, Filename, ErrorNumber, TempOfUVLED).
- Cmd 1 = attributes (includes `MainboardIP` = LAN IP, `NumberOfVideoStreamConnected`, `MaximumVideoStreamAllowed`=2).
- Cmd 386 = video stream enable/disable `{"Enable":1}`; reply `VideoUrl: rtsp://192.168.1.50:554/video`. Ack 0 = ok, 1 = refused.
- Cmd 129 pause, 130 stop, 131 resume: from the SDCP spec as remembered, **untested** (nobody wanted to pause the live print).
- PrintInfo.Status names (Idle/Homing/Descending/Exposing/Lifting/Pausing/Paused/Stopping/Stopped/Complete/File checking)
  come from the spec; seen live: 3 Exposing, 4 Lifting, and 2 Descending looked right. Others unverified.
- IP appears in the WebSocket only in Cmd 1 `MainboardIP` and Cmd 386 `VideoUrl`. Not rewritten by the proxy.

## OPEN PROBLEM: camera
- The printer's RTSP (554, `/video`, H264, `track0`) is **UDP-only RTP**. It ignores `RTP/AVP/TCP;interleaved`, and its
  SETUP reply echoes a garbled `client_port`. A plain TCP proxy on 554 therefore cannot carry video (it only passes the
  control channel; DESCRIBE/SETUP/PLAY return 200 but no media).
- Added `mediamtx` (service `elegoo-mediamtx`, `mediamtx.yml`): pulls `rtsp://192.168.1.50:554/video` over UDP, on demand,
  serves RTSP/TCP on `100.64.0.10:8556` and an HLS page on `:8890` (8554/8555/8888/8889 are used by other services on holonet).
  mediamtx connects, then the source "times out": no RTP arrives.
- Likely cause: the printer's stream counter is stuck at `NumberOfVideoStreamConnected: 5` (max 2), probably from leaked
  RTSP sessions during debugging (none were TEARDOWN'd; there was also a chitui container using the camera, now removed).
  Even a direct client on the LAN received 0 RTP packets while the count was exceeded.
- Next steps: after the current print finishes, **power-cycle the printer** (don't during a print!), confirm the count is 0
  via Cmd 1, then test: `ffplay -rtsp_transport tcp rtsp://100.64.0.10:8556/video` and `http://100.64.0.10:8890/video`.
  Always TEARDOWN test RTSP sessions. If mediamtx still gets no media, check whether the printer needs Cmd 386 Enable:1 first
  and whether UDP from the printer to holonet is blocked (no root on holonet for tcpdump during the session).
- The widgets' "Camera" item opens the HLS page in the browser. The README/old text about VLC is obsolete.

## TODO for the Mac session
- Build a native SwiftUI menu bar app (MenuBarExtra) replacing SwiftBar: same status/controls/notifications, built-in
  video (AVPlayer for HLS from `:8890`, or VLCKit/MobileVLCKit for RTSP), and embed the UDP-3000 discovery relay
  (Network.framework or BSD sockets; must bind UDP 3000 with SO_REUSEADDR/SO_REUSEPORT) so ChituManager still sees the printer.
- Verify pause/resume/stop command codes on a test print.
- Hardcoded: host 100.64.0.10, MainboardID above. Make configurable.

## TODO for the Windows session
- Run `windows/printer_tray.py` and fix whatever breaks (pystray menu callbacks signature, MessageBoxW flags, notifications).
- Check ChituManager on Windows also needs the relay (script binds UDP 3000; skips silently if the port is taken).

## Holonet housekeeping
- Repo clone on holonet: `/home/adamfromthef/holonet-stack/elegoo-proxy`; update = `git pull && docker compose up -d --build`.
- Repo is private under the `tacmesh` org. Commits made from holonet by account `tacmeshnet`.
- The holonet printer job running during the session was an 8 hour print; avoid restarting the printer or sending control commands mid-print.
