import Foundation
import Network

/// Keeps a copy of every file sent to the printer from this Mac.
///
/// The discovery relay advertises 127.0.0.1 as the printer's address, so ChituManager/CHITUBOX connect here. Every
/// byte is forwarded unchanged to the real proxy; `POST /uploadFile/upload` bodies are also parsed and written to disk.
final class UploadCapture {
    static let directory = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        .appendingPathComponent("net.tacmesh.elegoo-menubar/uploads", isDirectory: true)

    /// Called on the main queue with the finished file.
    var onCaptured: ((URL) -> Void)?
    /// Called on the main queue when the listener starts or fails.
    var onState: ((String) -> Void)?

    private let queue = DispatchQueue(label: "upload-capture")
    private var listener: NWListener?
    private var upstreamHost = ""
    // Hidden defaults, only for testing against a fake printer: `-capturePort N -upstreamPort N`.
    private let listenPort = UInt16(clamping: UserDefaults.standard.integer(forKey: "capturePort")).nonZero ?? 3030
    private let upstreamPort = UInt16(clamping: UserDefaults.standard.integer(forKey: "upstreamPort")).nonZero ?? 3030
    private var partials: [String: Partial] = [:]

    private struct Partial {
        let url: URL
        let handle: FileHandle
        var name: String
        var written: UInt64 = 0
    }

    func setHost(_ host: String) { queue.async { self.upstreamHost = host } }

    func start(host: String) {
        queue.async {
            self.upstreamHost = host
            guard self.listener == nil else { return }
            do {
                try FileManager.default.createDirectory(at: Self.directory, withIntermediateDirectories: true)
                let params = NWParameters.tcp
                params.allowLocalEndpointReuse = true
                params.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: self.listenPort)!)
                let l = try NWListener(using: params)
                l.newConnectionHandler = { [weak self] c in self?.accept(c) }
                l.stateUpdateHandler = { [weak self] state in
                    switch state {
                    case .ready: self?.report("Capturing uploads on 127.0.0.1:\(self?.listenPort ?? 0)")
                    case .failed(let e):
                        self?.report("Upload capture failed: \(e.localizedDescription)")
                        self?.listener = nil
                    default: break
                    }
                }
                l.start(queue: self.queue)
                self.listener = l
            } catch {
                self.report("Upload capture failed: \(error.localizedDescription)")
            }
        }
    }

    var isListening: Bool { queue.sync { listener?.state == .ready } }

    private func report(_ text: String) {
        NSLog("%@", text)
        DispatchQueue.main.async { self.onState?(text) }
    }

    // MARK: Transparent forwarding

    private func accept(_ client: NWConnection) {
        guard let port = NWEndpoint.Port(rawValue: upstreamPort) else { return }
        let server = NWConnection(host: NWEndpoint.Host(upstreamHost), port: port, using: .tcp)
        let sniffer = HTTPSniffer { [weak self] request in self?.handleUpload(request) }
        let close = {
            client.cancel()
            server.cancel()
        }
        client.start(queue: queue)
        server.start(queue: queue)
        pump(from: client, to: server, tap: { sniffer.feed($0) }, close: close)
        pump(from: server, to: client, tap: nil, close: close)
    }

    /// Copies one direction. The next read starts only after the write completes, which gives back-pressure.
    private func pump(from: NWConnection, to: NWConnection, tap: ((Data) -> Void)?, close: @escaping () -> Void) {
        from.receive(minimumIncompleteLength: 1, maximumLength: 256 * 1024) { [weak self] data, _, done, error in
            if let data, !data.isEmpty {
                tap?(data)
                to.send(content: data, completion: .contentProcessed { sendError in
                    if sendError != nil || done || error != nil {
                        close()
                    } else {
                        self?.pump(from: from, to: to, tap: tap, close: close)
                    }
                })
            } else {
                // End of stream or error: finish the other side too.
                close()
            }
        }
    }

    // MARK: Upload reassembly

    /// One upload POST carries one chunk as multipart form data: Uuid, Offset, TotalSize and the File part.
    private func handleUpload(_ request: HTTPSniffer.Request) {
        guard let parts = Multipart.parse(body: request.body, contentType: request.header("content-type") ?? ""),
              let file = parts.first(where: { $0.filename != nil }) else {
            NSLog("upload capture: unrecognised upload body (%d bytes)", request.body.count)
            return
        }
        func field(_ name: String) -> String? {
            parts.first { $0.name.caseInsensitiveCompare(name) == .orderedSame && $0.filename == nil }
                .flatMap { String(data: $0.data, encoding: .utf8) }?
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let name = (file.filename! as NSString).lastPathComponent
        let key = field("Uuid") ?? name
        let offset = field("Offset").flatMap { UInt64($0) }
        let total = field("TotalSize").flatMap { UInt64($0) }

        var partial: Partial
        if let existing = partials[key], offset != 0 {
            partial = existing
        } else {
            try? partials[key]?.handle.close()
            let url = Self.directory.appendingPathComponent(".\(UUID().uuidString).part")
            FileManager.default.createFile(atPath: url.path, contents: nil)
            guard let handle = try? FileHandle(forWritingTo: url) else { return }
            partial = Partial(url: url, handle: handle, name: name)
        }
        do {
            try partial.handle.seek(toOffset: offset ?? partial.written)
            try partial.handle.write(contentsOf: file.data)
        } catch {
            NSLog("upload capture: write failed: %@", error.localizedDescription)
            return
        }
        partial.written = max(partial.written, (offset ?? partial.written) + UInt64(file.data.count))
        partials[key] = partial

        // Without a TotalSize the upload is a single request.
        if partial.written >= (total ?? partial.written) {
            partials[key] = nil
            try? partial.handle.close()
            let final = Self.directory.appendingPathComponent(partial.name)
            try? FileManager.default.removeItem(at: final)
            do {
                try FileManager.default.moveItem(at: partial.url, to: final)
                NSLog("upload capture: saved %@ (%llu bytes)", partial.name, partial.written)
                DispatchQueue.main.async { self.onCaptured?(final) }
            } catch {
                NSLog("upload capture: could not save %@: %@", partial.name, error.localizedDescription)
            }
        }
    }

    /// Deletes captured files except the ones named, plus abandoned partial uploads older than a day.
    static func prune(keeping names: Set<String>) {
        let files = (try? FileManager.default.contentsOfDirectory(
            at: directory, includingPropertiesForKeys: [.contentModificationDateKey])) ?? []
        for url in files {
            if url.pathExtension == "part" {
                let age = (try? url.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate
                if let age, age.timeIntervalSinceNow > -86400 { continue }
            } else if names.contains(url.lastPathComponent) {
                continue
            }
            try? FileManager.default.removeItem(at: url)
        }
    }

    static func captured(named name: String) -> URL? {
        guard !name.isEmpty else { return nil }
        let url = directory.appendingPathComponent(name)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }
}

private extension UInt16 {
    var nonZero: UInt16? { self == 0 ? nil : self }
}

/// Follows the client's side of an HTTP/1.1 connection and hands over the bodies of upload POSTs.
/// Anything it does not understand (WebSocket upgrade, chunked bodies) switches it off; forwarding is unaffected.
final class HTTPSniffer {
    struct Request {
        let headers: [String: String]
        let body: Data
        func header(_ name: String) -> String? { headers[name] }
    }

    private enum State { case header, body(headers: [String: String], length: Int, keep: Bool), off }
    private static let maxBody = 256 * 1024 * 1024
    private var state = State.header
    private var buffer = Data()
    private var skipped = 0
    private let onUpload: (Request) -> Void

    init(onUpload: @escaping (Request) -> Void) { self.onUpload = onUpload }

    func feed(_ data: Data) {
        if case .off = state { return }
        buffer.append(data)
        while step() {}
    }

    /// Returns true if it made progress and may have more to do.
    private func step() -> Bool {
        switch state {
        case .off:
            return false
        case .header:
            guard let end = buffer.range(of: Data("\r\n\r\n".utf8)) else {
                if buffer.count > 64 * 1024 { stop() }
                return false
            }
            let lines = (String(data: buffer[buffer.startIndex..<end.lowerBound], encoding: .utf8) ?? "")
                .components(separatedBy: "\r\n")
            buffer = Data(buffer[end.upperBound...])
            var headers: [String: String] = [:]
            for line in lines.dropFirst() {
                guard let colon = line.firstIndex(of: ":") else { continue }
                headers[line[..<colon].lowercased()] = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            }
            let requestLine = lines.first ?? ""
            if headers["upgrade"] != nil || headers["transfer-encoding"] != nil {
                stop()
                return false
            }
            let length = Int(headers["content-length"] ?? "0") ?? 0
            let isUpload = requestLine.hasPrefix("POST ") && requestLine.lowercased().contains("upload")
            state = .body(headers: headers, length: length, keep: isUpload && length <= Self.maxBody)
            skipped = 0
            return true
        case .body(let headers, let length, let keep):
            if keep {
                guard buffer.count >= length else { return false }
                let body = Data(buffer.prefix(length))
                buffer = Data(buffer.dropFirst(length))
                state = .header
                onUpload(Request(headers: headers, body: body))
            } else {
                let n = min(buffer.count, length - skipped)
                buffer = Data(buffer.dropFirst(n))
                skipped += n
                guard skipped == length else { return false }
                state = .header
            }
            return true
        }
    }

    private func stop() {
        state = .off
        buffer = Data()
    }
}

enum Multipart {
    struct Part {
        let name: String
        let filename: String?
        let data: Data
    }

    static func parse(body: Data, contentType: String) -> [Part]? {
        guard let b = contentType.range(of: "boundary=", options: .caseInsensitive) else { return nil }
        var boundary = String(contentType[b.upperBound...])
        if let semi = boundary.firstIndex(of: ";") { boundary = String(boundary[..<semi]) }
        boundary = boundary.trimmingCharacters(in: CharacterSet(charactersIn: "\" "))
        let delimiter = Data("--\(boundary)".utf8)
        let headerEnd = Data("\r\n\r\n".utf8)
        var parts: [Part] = []
        var search = body.startIndex..<body.endIndex
        guard var current = body.range(of: delimiter, in: search) else { return nil }
        while true {
            search = current.upperBound..<body.endIndex
            guard let next = body.range(of: delimiter, in: search) else { break }
            // Section: CRLF, headers, blank line, data, CRLF.
            let section = current.upperBound..<next.lowerBound
            if let split = body.range(of: headerEnd, in: section) {
                let head = String(data: body[section.lowerBound..<split.lowerBound], encoding: .utf8) ?? ""
                let dataEnd = max(split.upperBound, next.lowerBound - 2)
                if let name = attribute("name", in: head) {
                    parts.append(Part(name: name, filename: attribute("filename", in: head),
                                      data: Data(body[split.upperBound..<dataEnd])))
                }
            }
            current = next
        }
        return parts.isEmpty ? nil : parts
    }

    private static func attribute(_ key: String, in head: String) -> String? {
        // Match `key="value"` but not `filename=` when looking for `name=`.
        var from = head.startIndex
        while let r = head.range(of: "\(key)=\"", options: .caseInsensitive, range: from..<head.endIndex) {
            let standalone = r.lowerBound == head.startIndex || !head[head.index(before: r.lowerBound)].isLetter
            if standalone, let close = head[r.upperBound...].firstIndex(of: "\"") {
                return String(head[r.upperBound..<close])
            }
            from = r.upperBound
        }
        return nil
    }
}
