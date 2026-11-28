#!/usr/bin/env python3
"""Run on the Mac (python3, no deps). Answers ChituManager's UDP-3000 broadcast
discovery by asking holonet's proxy over Tailscale and relaying the reply."""
import socket, sys
HOLONET = sys.argv[1] if len(sys.argv) > 1 else "100.64.0.10"

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
if hasattr(socket, "SO_REUSEPORT"):
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
s.bind(("0.0.0.0", 3000))
print("listening on udp/3000, relaying to", HOLONET, flush=True)
while True:
    data, addr = s.recvfrom(4096)
    if not data.startswith(b"M99999"):
        continue
    q = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); q.settimeout(3)
    try:
        q.sendto(data, (HOLONET, 3000))
        reply, _ = q.recvfrom(65535)
        s.sendto(reply, addr)
        print("answered", addr, flush=True)
    except OSError as e:
        print("no reply from holonet:", e, flush=True)
    finally:
        q.close()
