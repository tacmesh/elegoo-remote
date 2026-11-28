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

## Menu bar widget (macOS, SwiftBar)
`mac/printer.5s.py` is a SwiftBar plugin (refreshes every 5s): shows `🖨 42% · 3h10m` while printing, state when idle,
and a dropdown with file, layer, time left and UV LED temperature. Install SwiftBar (`brew install --cask swiftbar`),
copy the file into its plugin folder (this also provides the discovery relay above), `chmod +x`. Override with env `PRINTER_HOST` / `PRINTER_ID` if needed.
State names are from the SDCP spec and not all verified on this printer.
