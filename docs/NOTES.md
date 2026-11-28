# Technical notes

What was learned about the printer while building this, and what has and has not been verified. Observations are from
one Saturn 4 Ultra (firmware V1.5.3, SDCP V3.0.0); other models may differ.

## SDCP V3 over the WebSocket

The printer serves `ws://<printer>:3030/websocket`. A request looks like this:

```json
{"Id": "<uuid>", "Topic": "sdcp/request/<MainboardID>",
 "Data": {"Cmd": 0, "Data": {}, "RequestID": "<uuid>", "MainboardID": "<MainboardID>", "TimeStamp": 1700000000, "From": 0}}
```

The reply arrives on `sdcp/response/<MainboardID>` with the same `RequestID`; its inner `Data` holds the result, with
`Ack` 0 for accepted and 1 for refused. Status arrives separately, as frames with a top-level `Status` object, and
attributes as frames with a top-level `Attributes` object.

| Cmd | Meaning | Notes |
|---|---|---|
| 0 | Status | `PrintInfo`: `Status`, `CurrentLayer`, `TotalLayer`, `CurrentTicks` and `TotalTicks` (ms), `Filename`, `TaskId`, `ErrorNumber`. Also `TempOfUVLED`, `ReleaseFilm`. |
| 1 | Attributes | Name, model, firmware, `MainboardIP` (the LAN address), `NumberOfVideoStreamConnected`, `MaximumVideoStreamAllowed` (2), `RemainingMemory`, `DevicesStatus` and more. |
| 129 | Pause | |
| 130 | Stop | |
| 131 | Resume | |
| 321 | Task details | Send `{"Id": ["<TaskId>"]}`. `HistoryDetailList[0]` has `Thumbnail` (a URL on the LAN address; a 400x300 32-bit top-down BMP) and `SliceInformation` (`layer_height`, `volume` in ml, `weight` in g). |
| 386 | Video on/off | Send `{"Enable": 1}`. The reply has `VideoUrl: rtsp://<printer>:554/video`. |

`PrintInfo.Status` values: 0 Idle, 1 Homing, 2 Descending, 3 Exposing, 4 Lifting, 5 Pausing, 6 Paused, 7 Stopping,
8 Stopped, 9 Complete, 10 File checking. The names are from the SDCP specification; 2, 3 and 4 were seen on the
printer and looked right.

Commands 0, 1 and 321 only read. Do not send 129, 130 or 131 to a printer that is printing something you care about.

The printer's own address appears in the WebSocket only in `MainboardIP` (Cmd 1) and `VideoUrl` (Cmd 386). The proxy
does not rewrite either, so clients must not use them to connect: ChituManager does try `MainboardIP` and those
connections go nowhere.

## Discovery

A client broadcasts the text `M99999` to UDP port 3000. The printer answers the sender with JSON whose `Data` has
`MainboardID`, `Name`, `MainboardIP` and version fields. ChituManager finds printers only this way; it has no "add by
address". CHITUBOX takes its printer list from ChituManager on the same machine and does not scan by itself.

ChituManager on macOS accepts `127.0.0.1` as a printer's address, which is what upload capture relies on.

## Uploads and files

- An upload is a series of HTTP `POST` requests to port 3030, one chunk each, as multipart form data with the fields
  `Uuid`, `Offset`, `TotalSize` and the file part. The field names are from the specification and have been checked
  against a stand-in printer only, not against a real ChituManager upload.
- Print files are encrypted CTB (magic `0x12FD0107`). The printer serves them at
  `http://<printer>:3030/media/mmcblk0p3/<name>` with Range support. Nothing here decodes them, so the 3D view shows
  the original model rather than the sliced one with supports.
- Slicers name the file `<model>.stl_<settings>.ctb`, which is how the apps find the source model.

## Why a proxy is needed even with a subnet route

With a Tailscale subnet router advertising the printer's LAN, a TCP connection to `<printer LAN IP>:3030` succeeds from
a remote client, but no data flows: the WebSocket handshake and UDP discovery both time out. The proxy on the printer's
LAN is required either way.

## Camera

- The printer's RTSP server (port 554, path `/video`, H.264) sends RTP over **UDP only**. It ignores a request for
  interleaved TCP, and its `SETUP` reply echoes a garbled `client_port`. A plain TCP proxy on 554 passes the control
  channel (`DESCRIBE`, `SETUP` and `PLAY` all return 200) but no video.
- mediamtx therefore pulls the stream over UDP on the printer's LAN, on demand, and serves it as HLS and as RTSP over
  TCP.
- The printer allows two video clients and counts them in `NumberOfVideoStreamConnected`. Sessions that are not closed
  with `TEARDOWN` stay counted. Once the count is above the limit the printer sends no video to anyone, including a
  client directly on the LAN; mediamtx then connects and its source times out, and the HLS playlist answers 404.
  Only a power cycle clears the counter. This is the state the test printer has been in, so **the camera path has not
  been seen working end to end yet**.
- When testing RTSP by hand, always close the session properly.
- Not yet tried: whether the printer needs Cmd 386 `Enable: 1` before it streams. The apps do not send it.
- For additional printers the camera stays on the host-network mediamtx: RTP over UDP from the printer would not find
  its way back into a bridged container.

## What has been verified

| | Real printer | Mock or stand-in only | Not yet |
|---|---|---|---|
| **Proxy** | Status, control channel, discovery with the rewritten address | `BIND_IP=auto`; the multi-printer sidecar compose file has not been run | Camera relay end to end |
| **Mac app** | Status, thumbnail, printer info, pause, discovery relay with ChituManager | Several printers, upload capture (byte-exact) | Stop, notifications end to end, camera, capture of a real upload |
| **Windows app** | Connects and shows status | Controls, notification raised, Detect ID, several printers, upload capture (byte-exact), discovery relay, HLS playback (public test stream), 3D view, the built exe | Controls and camera on a real printer, ChituManager on Windows (does it discover by broadcast only, does it accept `127.0.0.1`), RTSP playback |

## Testing without a printer

- `tools/mock_printer.py` is a virtual printer with status, attributes, a thumbnail, and pause/stop/resume.
- Both apps take a printer list and port overrides on the command line, so upload capture can be pointed at a fake
  HTTP server and the result compared by checksum: `-printers`, `-upstreamPort` and `-capturePort` on the Mac,
  `--printers`, `--upstream-port`, `--capture-port` and `--relay-port` on Windows.
- On Windows, `QWidget.grab()` does not capture the video surface; count frames on the video sink instead.

## Platform traps

- **macOS**: with only the command line tools, `swift build` needs `--build-system native`, and `@State` does not
  compile (no SwiftUI macro plugin), so view state lives in small `ObservableObject`s. SwiftUI's `VideoPlayer` aborts
  at run time in such builds; the app uses `AVPlayerView`.
- **Windows**: a UDP socket raises `ConnectionResetError` on the next read after a reply could not be delivered, so
  the relay loop has to carry on after it. The 3D view finds the model with Everything's `es.exe` if it is on `PATH`,
  otherwise by walking the user's home folder for up to 20 seconds.
- **Both**: turning upload capture off leaves the loopback listener running until the app quits, so a ChituManager
  that still has `127.0.0.1` keeps working until it is restarted.
