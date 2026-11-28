# Handoff: elegoo-bridge (read this first)

For a fresh Claude Code session on the Mac (SwiftUI app) or Windows (tray app). Context from the holonet session that built this.

## Goal
Use an Elegoo Saturn 4 Ultra ("Martika", fw V1.5.3, SDCP V3.0.0, LAN <PRINTER_LAN_IP>, MainboardID `<MAINBOARD_ID>`)
from tailnet clients through the host `holonet` (LAN <HOST_LAN_IP>, tailnet <TAILNET_IP>). Clients can't reach the
printer's LAN IP over Tailscale. Do NOT change Tailscale settings/routing on holonet.

## What exists and works (verified on holonet)
- `proxy.py` + `docker-compose.yml` (service `elegoo-proxy`, host networking, bound to <TAILNET_IP>):
  TCP 3030 (upload + WebSocket `/websocket`) and TCP 554 (RTSP, see camera problem) transparent proxy; UDP 3000
  discovery proxy that rewrites `Data.MainboardIP` to the tailnet IP. Running on holonet, tested end to end from holonet.
- ChituManager (Mac) discovers printers by UDP **broadcast** only, no manual add. Broadcasts don't cross Tailscale, so the
  Mac needs a local relay that listens on UDP 3000 and relays `M99999` to holonet. **User confirmed this works on the
  Mac.** The relay now lives in the menu bar app; the original SwiftBar plugin (`mac/printer.5s.py`) was removed from
  the repo once the app replaced it (see the commit "Remove the SwiftBar plugin").
- `windows/`: tray app, since rewritten in PySide6 (see "Windows session" below).

## SDCP facts learned (V3, WebSocket ws://<host>:3030/websocket)
- Request: `{"Id":uuid,"Topic":"sdcp/request/<MainboardID>","Data":{"Cmd":N,"Data":{},"RequestID":uuid,"MainboardID":..,"TimeStamp":..,"From":0}}`.
  Replies come as `sdcp/response/...`; the printer also pushes `sdcp/status/...` frames (Status.PrintInfo) after a Cmd 0.
- Cmd 0 = status (PrintInfo.Status, CurrentLayer/TotalLayer, CurrentTicks/TotalTicks in ms, Filename, ErrorNumber, TempOfUVLED).
- Cmd 1 = attributes (includes `MainboardIP` = LAN IP, `NumberOfVideoStreamConnected`, `MaximumVideoStreamAllowed`=2).
- Cmd 386 = video stream enable/disable `{"Enable":1}`; reply `VideoUrl: rtsp://<PRINTER_LAN_IP>:554/video`. Ack 0 = ok, 1 = refused.
- Cmd 129 pause, 130 stop, 131 resume: from the SDCP spec as remembered, **untested** (nobody wanted to pause the live print).
- PrintInfo.Status names (Idle/Homing/Descending/Exposing/Lifting/Pausing/Paused/Stopping/Stopped/Complete/File checking)
  come from the spec; seen live: 3 Exposing, 4 Lifting, and 2 Descending looked right. Others unverified.
- IP appears in the WebSocket only in Cmd 1 `MainboardIP` and Cmd 386 `VideoUrl`. Not rewritten by the proxy.

## OPEN PROBLEM: camera
- The printer's RTSP (554, `/video`, H264, `track0`) is **UDP-only RTP**. It ignores `RTP/AVP/TCP;interleaved`, and its
  SETUP reply echoes a garbled `client_port`. A plain TCP proxy on 554 therefore cannot carry video (it only passes the
  control channel; DESCRIBE/SETUP/PLAY return 200 but no media).
- Added `mediamtx` (service `elegoo-mediamtx`, `mediamtx.yml`): pulls `rtsp://<PRINTER_LAN_IP>:554/video` over UDP, on demand,
  serves RTSP/TCP on `<TAILNET_IP>:8556` and an HLS page on `:8890` (8554/8555/8888/8889 are used by other services on holonet).
  mediamtx connects, then the source "times out": no RTP arrives.
- Likely cause: the printer's stream counter is stuck at `NumberOfVideoStreamConnected: 5` (max 2), probably from leaked
  RTSP sessions during debugging (none were TEARDOWN'd; there was also a chitui container using the camera, now removed).
  Even a direct client on the LAN received 0 RTP packets while the count was exceeded.
- Next steps: after the current print finishes, **power-cycle the printer** (don't during a print!), confirm the count is 0
  via Cmd 1, then test: `ffplay -rtsp_transport tcp rtsp://<TAILNET_IP>:8556/video` and `http://<TAILNET_IP>:8890/video`.
  Always TEARDOWN test RTSP sessions. If mediamtx still gets no media, check whether the printer needs Cmd 386 Enable:1 first
  and whether UDP from the printer to holonet is blocked (no root on holonet for tcpdump during the session).
- The widgets' "Camera" item opens the HLS page in the browser. The README/old text about VLC is obsolete.

## Mac session (2026-11-28): native app built
- `mac/ElegooMenuBar` (SwiftPM, `build.sh` makes an ad-hoc signed `Elegoo Printer.app`): MenuBarExtra panel, persistent
  WebSocket with Cmd 0 every 5 s, pause/resume/stop, notifications, AVPlayer camera window
  (`http://<host>:8890/video/index.m3u8`), embedded UDP 3000 relay, host/MainboardID settings with "Detect ID", launch at login.
- Verified live: connects and shows status; the Swift relay answers an `M99999` broadcast with the rewritten IP.
- NOT verified: pause/resume/stop (an 8 h print was running again), notifications, launch at login, camera window
  (`index.m3u8` gave no response and `NumberOfVideoStreamConnected` was still 5 of 2; the printer has not been power-cycled).
- Added later the same day: job thumbnail + summary via Cmd 321 (`HistoryDetailList[0].Thumbnail`, fetched through the
  proxy on 3030); "Printing model" window with a SceneKit view of the source STL found by Spotlight; inline camera in the
  panel with a full-screen window; upload capture (`UploadCapture.swift`: loopback listener on 3030, relay advertises
  127.0.0.1, multipart chunks reassembled by Uuid/Offset/TotalSize). Capture verified byte-exact against a fake printer
  (`-host 127.0.0.1 -upstreamPort N -capturePort N`); NOT yet verified with a real ChituManager/CHITUBOX upload, and
  the upload field names are from the SDCP spec as remembered. ChituManager does accept 127.0.0.1 (user confirmed it lists
  the printer at that address); CHITUBOX gets its printer list from ChituManager (localhost IPC), not its own scan.
- Tailnet node `pve` advertises `<PRINTER_LAN>/24` and the Mac accepts routes. A TCP connect to `<PRINTER_LAN_IP>:3030`
  succeeds from the Mac, but no data flows (WebSocket handshake and UDP 3000 discovery both time out), so the proxy is
  still required. ChituManager opens such direct connections too (from Cmd 1 `MainboardIP`); they are dead ends.
- Multi-printer: settings hold a list (`printers` in UserDefaults, JSON: name, host, mainboardID, camera, camera2); one
  card per printer, the relay answers discovery for every host, capture stands in for the first printer only (clients
  always use port 3030 on one local address). Each extra printer needs its own reachable host, i.e. its own proxy
  instance on another IP, since `proxy.py` serves one printer. Tested only with the same printer entered twice.
- Also added: optional second stream URL per printer (anything AVPlayer plays over HTTP) with a Main/Second switch, and a
  "Printer info" section built from Cmd 1 attributes.
- After the current print: (1) send a file and check it lands in the uploads cache, (2) power-cycle and test the camera,
  (3) verify pause/resume/stop on a test print.
- The printer's files are encrypted CTB (magic `0x12FD0107`), served at `http://<host>:3030/media/mmcblk0p3/<name>` with
  Range support. Nothing decodes the captured file yet; a sliced 3D view (with supports) needs a CTB decoder.
- Build notes: with only the command line tools, `swift build` needs `--build-system native`, and `@State` fails to compile
  (missing SwiftUIMacros plugin), so view state lives in small ObservableObjects.
- Still open: power-cycle the printer between prints and run the camera test above; verify Cmd 129/130/131 on a test print;
  the app does not send Cmd 386 before playing, add that if mediamtx still gets no media.

## Windows session (2026-11-28): tray app rewritten in PySide6
- `windows/elegoo_tray/` replaces the old pystray script; `windows/printer_tray.py` is now only the launcher. All 11
  features of the list below are in. Modules: `sdcp.py` (messages, status model), `relay.py`, `capture.py` (these three
  have no Qt and can be tested alone), `store.py` (QWebSocket per printer, settings file), `ui.py` (panel, cards,
  settings), `camera.py` (QMediaPlayer, external window), `model.py` (STL/OBJ loader, OpenGL view), `winutil.py`
  (rounded corners, Run key), `app.py` (tray icon, arguments). `build.ps1` makes a PyInstaller folder (about 170 MB).
- Verified on Windows 11 against `tools/mock_printer.py`, from source and as the built exe: status, thumbnail, job
  summary, printer info, tabs for two printers, pause/resume/stop with the in-panel confirmation (including a refused
  command), the "Print stopped" notification being raised, Detect ID, applying settings, panel placement above the
  tray icon and closing on focus loss, the Run key for launch at login.
- Verified with stand-ins: upload capture byte-exact against a fake HTTP printer (three chunks, keep-alive connection);
  the relay against a fake UDP printer (address rewritten, one datagram per host); HLS playback in the panel and in
  the camera window with a public test stream; the 3D view with a generated STL, text STL and OBJ.
- With the real printer (through the holonet proxy): connects and shows status. A print was running, so no controls
  were sent. The camera gave no video: `index.m3u8` answered 404 after 10 s and the stream counter still read 5 of 2
  (see "OPEN PROBLEM: camera"; the printer has not been power-cycled yet).
- NOT verified: controls and camera on the real printer; ChituManager on Windows (broadcast-only discovery? accepts 127.0.0.1?);
  how the Windows notification looks; RTSP playback (QtMultimedia's FFmpeg backend should play it, no stream to test).
- Differences from the Mac app: the 3D view finds the model with Everything's `es.exe` if it is on PATH, else by walking
  the user's home folder for up to 20 s (no Windows Search query); toggling upload capture off leaves the loopback
  listener running, as on the Mac.
- Test options: `--show`, `--printers JSON`, `--relay-port`, `--capture-port`, `--upstream-port`, `--screenshots DIR`.
- Traps met: a UDP socket on Windows raises ConnectionResetError on the next read after a reply could not be delivered
  (handled in the relay loop); `QWidget.grab()` does not capture the video surface, so count frames on the video sink
  instead when testing.

## Reference: features of the Windows app (Mac file to read for each)
1. **Printer list** (`PrinterModel.swift`: `PrinterConfig`, `PrinterStore`): name, host, mainboardID, camera, camera2;
   add/remove/apply in a settings section; "Detect ID" sends `M99999` to `<host>:3000` and reads `Data.MainboardID`/`Name`.
   Store as JSON under `%APPDATA%`. The list starts empty; the camera URL is `http://<host>:8890/video/index.m3u8`.
2. **Connection** (`SDCP.swift`): one persistent WebSocket per printer to `ws://<host>:3030/websocket`, Cmd 0 every 5 s,
   Cmd 1 on connect; reconnect after 12 s of silence. Match replies to requests by `Data.RequestID`. Status frames carry
   `Status`, attribute frames `Attributes`, command replies `Data.Data` (with `Ack`).
3. **Card per printer** (`App.swift` `PrinterCard`): state dot and name, thumbnail, filename, job summary, progress bar,
   percent, time left (`TotalTicks - CurrentTicks`, ms), layer, UV temp, error code; Pause (129) / Resume (131) /
   Stop (130, behind a confirm dialog). Tray tooltip/icon: the active print closest to finishing, "+N" for more.
4. **Notifications** on active→Complete (9), active→Idle/Stopped (0/8), and a new non-zero `ErrorNumber`; include the
   printer name. Active = status not in {0, 8, 9}.
5. **Thumbnail and job summary** (`Printer.loadJob`): on a new `PrintInfo.TaskId` send Cmd 321 `{"Id":[taskId]}`; reply has
   `HistoryDetailList[0].Thumbnail` (URL with the LAN IP: swap the host for the configured one; it is a 400x300 32-bit
   top-down BMP) and `SliceInformation` (`layer_height`, `volume` ml, `weight` g).
6. **Printer info section** (`Printer.info`): rows from Cmd 1 attributes: BrandName+MachineName, Name, FirmwareVersion,
   ProtocolVersion, Resolution, XYZsize, MainboardIP, NetworkStatus, MainboardID, RemainingMemory (bytes),
   UsbDiskStatus, SupportFileType, CameraStatus, NumberOfVideoStreamConnected/MaximumVideoStreamAllowed,
   `Status.ReleaseFilm` of `ReleaseFilmMax`, DevicesStatus (all values 1 = OK).
7. **Camera** (`App.swift` `CameraState`, `CameraView`): Camera button plays the HLS URL inline in the popup; "Full screen"
   moves the same player to a separate window; Main/Second switch when `camera2` is set; stop the stream when the popup
   or window closes (the printer allows only 2 streams). On Windows libVLC (python-vlc) could also play RTSP directly,
   which the Mac player cannot.
8. **3D model view** (`ModelPreview.swift`): print files are named `<model>.stl_<settings>.ctb`; find `<model>.stl` on the
   PC (Windows Search / Everything / a few user folders, newest wins), show it rotatable, fall back to the enlarged
   thumbnail, offer "Choose model…". STL axes vary: centre the mesh and start from a three-quarter camera, do not assume Z-up.
9. **Discovery relay** (`DiscoveryRelay.swift`): bind UDP 3000 with SO_REUSEADDR; on `M99999` ask every printer host in
   parallel (3 s timeout) and send each reply back to the asker as its own datagram. Skip loopback hosts.
10. **Upload capture** (`UploadCapture.swift`): listen on `127.0.0.1:3030`, forward bytes both ways to the first printer's
    host, and in relay replies for that host replace `"<host>"` with `"127.0.0.1"`. Sniff the client side: for
    `POST …upload…` requests parse the multipart body (fields `Uuid`, `Offset`, `TotalSize`, file part with `filename`),
    write chunks at their offset, finish when written == TotalSize, keep the new file plus whatever is printing. Stop
    sniffing on `Upgrade` or `Transfer-Encoding` headers. Toggle in settings; needs a ChituManager restart to take effect.
11. **Launch at login**: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.

### Known state and traps (same for Windows)
- Unverified everywhere: Cmd 129/130/131, the upload field names with a real upload, notifications end to end, camera
  (stream counter stuck at 5 of 2 until the printer is power-cycled; see "OPEN PROBLEM: camera").
- Do not send control commands or power-cycle during a print. Cmd 0, 1 and 321 are read-only and safe.
- The printer's LAN IP is not usable from tailnet clients even where a subnet route makes TCP connect succeed.
- Does ChituManager on Windows accept `127.0.0.1` as the printer address, and does it also discover by broadcast only?
  Unknown; check first. Windows Firewall will prompt for UDP 3000 and TCP 3030.
- Test capture without touching the printer: point the app at a fake HTTP server (see the Mac test flags
  `-printers`, `-upstreamPort`, `-capturePort` in `UploadCapture.swift` / `PrinterModel.swift`) and compare MD5s.
- Not built on the Mac either: decoding the captured encrypted CTB (magic `0x12FD0107`) for a sliced 3D view.

## Multi-printer on the server (prepared, not deployed)
- `docker-compose.sidecar.yml` + `printer.env.example`: one Tailscale sidecar container (kernel mode, own tailnet device)
  plus a proxy sharing its network per additional printer; run with `-p <name> --env-file <name>.env`.
- `proxy.py` accepts `BIND_IP=auto`: it waits for a 100.64.0.0/10 source address and binds to it. Tested on the Mac
  against the mock printer (status and rewritten discovery through the proxy). The sidecar compose file itself is untested.
- Camera for extra printers stays on the host-network mediamtx (one more path in `mediamtx.yml`): RTP over UDP from the
  printer would not find its way back into a bridged container.
- On the Mac side, upload capture still covers only the first printer in the app's list.

## Holonet housekeeping
- Addresses are no longer in the repo: `docker-compose.yml` reads `PRINTER_IP` and `BIND_IP` from a git-ignored `.env`
  (see `.env.example`), and passes them to mediamtx as `MTX_*` overrides. **Create `.env` on holonet before the next
  `git pull && docker compose up -d --build`**, or compose stops with "set PRINTER_IP in .env". The MTX_* override
  names are from the mediamtx docs and have not been run yet.
- Update the clone on holonet with `git pull && docker compose up -d --build`.
- The holonet printer job running during the session was an 8 hour print; avoid restarting the printer or sending control commands mid-print.
