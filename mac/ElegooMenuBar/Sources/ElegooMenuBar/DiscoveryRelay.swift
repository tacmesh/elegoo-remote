import Foundation

/// ChituManager finds printers only by UDP broadcast (`M99999` on port 3000), which does not cross Tailscale.
/// This listens for the broadcast locally, forwards it by unicast to the proxy and returns the rewritten reply.
final class DiscoveryRelay {
    static let port: UInt16 = 3000

    private let lock = NSLock()
    private var hosts: [String] = []
    private var advertise: [String: String] = [:]
    private var started = false
    private(set) var bound = false

    /// `hosts` are asked on every discovery broadcast. A reply from a host listed in `advertise` names that
    /// replacement address as the printer (used by upload capture).
    func configure(hosts: [String], advertise: [String: String]) {
        lock.lock()
        self.hosts = hosts
        self.advertise = advertise
        lock.unlock()
    }

    /// Returns false if UDP 3000 could not be bound.
    @discardableResult
    func start() -> Bool {
        guard !started else { return bound }
        started = true
        let fd = socket(AF_INET, SOCK_DGRAM, 0)
        guard fd >= 0 else { return false }
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &one, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = Self.port.bigEndian
        addr.sin_addr.s_addr = INADDR_ANY
        let rc = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard rc == 0 else {
            close(fd)
            return false
        }
        bound = true
        let thread = Thread { [weak self] in self?.loop(fd) }
        thread.name = "discovery-relay"
        thread.start()
        return true
    }

    private func loop(_ fd: Int32) {
        var buf = [UInt8](repeating: 0, count: 4096)
        while true {
            var from = sockaddr_storage()
            var fromLen = socklen_t(MemoryLayout<sockaddr_storage>.size)
            let n = withUnsafeMutablePointer(to: &from) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    recvfrom(fd, &buf, buf.count, 0, $0, &fromLen)
                }
            }
            if n < 0 {
                if errno == EINTR { continue }
                return
            }
            let query = Array(buf[0..<n])
            guard query.starts(with: Array("M99999".utf8)) else { continue }
            lock.lock()
            let hosts = self.hosts, advertise = self.advertise
            lock.unlock()
            let sender = from
            // Ask every printer at once; each answer goes back as its own datagram, as on a real LAN.
            DispatchQueue.global().async {
                DispatchQueue.concurrentPerform(iterations: hosts.count) { i in
                    let host = hosts[i]
                    guard var reply = Self.query(host: host, payload: query) else { return }
                    if let shown = advertise[host], let text = String(bytes: reply, encoding: .utf8) {
                        reply = Array(text.replacingOccurrences(of: "\"\(host)\"", with: "\"\(shown)\"").utf8)
                    }
                    var to = sender
                    _ = withUnsafePointer(to: &to) {
                        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                            sendto(fd, reply, reply.count, 0, $0, fromLen)
                        }
                    }
                }
            }
        }
    }

    /// Sends one discovery datagram to `host`:3000 and waits up to 3 s for the reply.
    static func query(host: String, payload: [UInt8] = Array("M99999".utf8)) -> [UInt8]? {
        var dest = sockaddr_in()
        dest.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        dest.sin_family = sa_family_t(AF_INET)
        dest.sin_port = port.bigEndian
        guard inet_pton(AF_INET, host, &dest.sin_addr) == 1 else { return nil }
        let fd = socket(AF_INET, SOCK_DGRAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var tv = timeval(tv_sec: 3, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        let sent = withUnsafePointer(to: &dest) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                sendto(fd, payload, payload.count, 0, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard sent == payload.count else { return nil }
        var buf = [UInt8](repeating: 0, count: 65535)
        let n = recv(fd, &buf, buf.count, 0)
        return n > 0 ? Array(buf[0..<n]) : nil
    }

    /// Asks the proxy for the printer's MainboardID and name.
    static func discover(host: String) -> (id: String, name: String)? {
        guard let reply = query(host: host),
              let j = try? JSONSerialization.jsonObject(with: Data(reply)) as? [String: Any],
              let d = j["Data"] as? [String: Any], let id = d["MainboardID"] as? String else { return nil }
        return (id, d["Name"] as? String ?? "")
    }
}
