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
ChituManager discovers printers by UDP broadcast, which doesn't cross Tailscale. `mac/mac-discovery-relay.py`
(plain Python 3) listens on UDP 3000, relays `M99999` to the host proxy by unicast and returns the rewritten reply.
Run it before starting ChituManager, or install `mac/com.holonet.elegoo-relay.plist` as a LaunchAgent
(edit `YOURNAME`; copy script to `~/bin/`; `launchctl load ~/Library/LaunchAgents/...`). Allow incoming connections if macOS asks.
Status: the Mac relay is untested.

## Where the printer reports its own IP (not rewritten)
- WebSocket Cmd 1 attributes: `MainboardIP` = LAN IP.
- WebSocket Cmd 386 (video): `VideoUrl` = `rtsp://<LAN IP>:554/video`.
- Cmd 0 status: no IP.
Use RTSP over TCP: `ffplay -rtsp_transport tcp rtsp://<tailnet IP>/video`. The proxy forwards TCP only.
