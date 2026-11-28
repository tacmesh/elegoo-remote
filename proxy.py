import asyncio, json, logging, os, socket

import ipaddress, time

PRINTER = os.environ["PRINTER_IP"]   # the printer's LAN address


def tailnet_ip():
    """This machine's Tailscale address, found by asking the kernel which source it would use to reach Tailscale."""
    while True:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("100.100.100.100", 53))
                ip = s.getsockname()[0]
            if ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10"):
                return ip
        except OSError:
            pass
        print("waiting for Tailscale to come up", flush=True)
        time.sleep(2)


# BIND_IP=auto is for a container that shares a Tailscale sidecar's network (docker-compose.sidecar.yml).
BIND = os.environ["BIND_IP"]         # this host's tailnet address, or "auto"
if BIND == "auto":
    BIND = tailnet_ip()
PUBLIC = os.environ.get("PUBLIC_IP", BIND)
TCP_PORTS = [int(p) for p in os.environ.get("TCP_PORTS", "3030").split(",") if p]
UDP_PORT = int(os.environ.get("UDP_PORT", "3000"))
log = logging.getLogger("elegoo-proxy")


async def pipe(r, w):
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except (ConnectionError, asyncio.CancelledError, OSError):
        pass
    finally:
        try:
            w.close()
        except Exception:
            pass


def keepalive(w):
    s = w.get_extra_info("socket")
    if s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for opt, v in (("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 4)):
            if hasattr(socket, opt):
                s.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), v)


def tcp_handler(port):
    async def handle(cr, cw):
        peer = cw.get_extra_info("peername")
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_connection(PRINTER, port), 10)
        except Exception as e:
            log.warning("tcp %s: upstream connect failed: %s", port, e)
            cw.close()
            return
        keepalive(cw); keepalive(uw)
        log.info("tcp %s: %s connected", port, peer)
        await asyncio.gather(pipe(cr, uw), pipe(ur, cw))
        log.info("tcp %s: %s closed", port, peer)
    return handle


class Discovery(asyncio.DatagramProtocol):
    """Forward each client datagram via its own upstream socket; rewrite MainboardIP."""

    def connection_made(self, t):
        self.t = t

    def datagram_received(self, data, addr):
        asyncio.ensure_future(self.relay(data, addr))

    async def relay(self, data, addr):
        loop = asyncio.get_running_loop()
        up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        up.setblocking(False)
        try:
            await loop.sock_connect(up, (PRINTER, UDP_PORT))
            await loop.sock_sendall(up, data)
            reply = await asyncio.wait_for(loop.sock_recv(up, 65535), 3)
        except Exception as e:
            log.info("udp: no reply for %s: %s", addr, e)
            return
        finally:
            up.close()
        try:
            j = json.loads(reply)
            if isinstance(j.get("Data"), dict) and "MainboardIP" in j["Data"]:
                j["Data"]["MainboardIP"] = PUBLIC
                reply = json.dumps(j, separators=(",", ":")).encode()
        except ValueError:
            pass
        self.t.sendto(reply, addr)
        log.info("udp: answered %s", addr)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    loop = asyncio.get_running_loop()
    servers = [await asyncio.start_server(tcp_handler(p), BIND, p) for p in TCP_PORTS]
    await loop.create_datagram_endpoint(Discovery, local_addr=(BIND, UDP_PORT))
    log.info("proxying %s tcp %s + udp %s on %s", PRINTER, TCP_PORTS, UDP_PORT, BIND)
    await asyncio.gather(*(s.serve_forever() for s in servers))

asyncio.run(main())
