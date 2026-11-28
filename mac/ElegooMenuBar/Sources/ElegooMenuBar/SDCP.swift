import Foundation

/// SDCP V3 command codes. Pause/stop/resume come from the spec and are unverified on the Saturn 4 Ultra.
enum SDCPCommand: Int {
    case status = 0
    case attributes = 1
    case pause = 129
    case stop = 130
    case resume = 131
    case taskDetails = 321
    case video = 386
}

struct PrintStatus: Equatable {
    var status: Int?
    var currentLayer = 0
    var totalLayer = 0
    var currentTicks = 0.0
    var totalTicks = 0.0
    var errorNumber = 0
    var filename = ""
    var taskID = ""
    var uvTemp = 0.0
    /// Number of times the release film has been used.
    var releaseFilm: Int?

    static let names = [0: "Idle", 1: "Homing", 2: "Descending", 3: "Exposing", 4: "Lifting", 5: "Pausing",
                        6: "Paused", 7: "Stopping", 8: "Stopped", 9: "Complete", 10: "File checking"]

    init() {}

    /// Parses the `Status` object of an `sdcp/status` frame.
    init(json: [String: Any]) {
        let p = json["PrintInfo"] as? [String: Any] ?? [:]
        status = (p["Status"] as? NSNumber)?.intValue
        currentLayer = (p["CurrentLayer"] as? NSNumber)?.intValue ?? 0
        totalLayer = (p["TotalLayer"] as? NSNumber)?.intValue ?? 0
        currentTicks = (p["CurrentTicks"] as? NSNumber)?.doubleValue ?? 0
        totalTicks = (p["TotalTicks"] as? NSNumber)?.doubleValue ?? 0
        errorNumber = (p["ErrorNumber"] as? NSNumber)?.intValue ?? 0
        filename = p["Filename"] as? String ?? ""
        taskID = p["TaskId"] as? String ?? ""
        uvTemp = (json["TempOfUVLED"] as? NSNumber)?.doubleValue ?? 0
        releaseFilm = (json["ReleaseFilm"] as? NSNumber)?.intValue
    }

    var stateName: String {
        guard let status else { return "Unknown" }
        return Self.names[status] ?? "State \(status)"
    }
    var isActive: Bool { status != nil && ![0, 8, 9].contains(status!) }
    var isPaused: Bool { status == 6 }
    var fraction: Double { totalLayer > 0 ? min(1, Double(currentLayer) / Double(totalLayer)) : 0 }
    var percent: Int { Int(fraction * 100) }
    var remaining: String {
        let s = max(0, Int((totalTicks - currentTicks) / 1000))
        return String(format: "%dh%02dm", s / 3600, s % 3600 / 60)
    }
}

/// One persistent WebSocket to the printer (through the proxy). Polls Cmd 0 and reports frames on the main queue.
final class SDCPClient: NSObject, URLSessionWebSocketDelegate {
    var onStatus: ((PrintStatus) -> Void)?
    var onAttributes: (([String: Any]) -> Void)?
    var onOffline: ((String) -> Void)?

    private let host: String
    private let mainboardID: String
    private var session: URLSession!
    private var task: URLSessionWebSocketTask?
    private var timer: Timer?
    private var lastFrame = Date.distantPast
    private var pending: [String: (Result<[String: Any], Error>) -> Void] = [:]
    private var stopped = false

    init(host: String, mainboardID: String) {
        self.host = host
        self.mainboardID = mainboardID
        super.init()
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 8
        session = URLSession(configuration: cfg, delegate: self, delegateQueue: .main)
    }

    func start() {
        connect()
        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.tick() }
    }

    func stop() {
        stopped = true
        timer?.invalidate()
        task?.cancel(with: .goingAway, reason: nil)
        session.invalidateAndCancel()
    }

    private func connect() {
        // The host may carry its own port (e.g. the mock printer); real printers always use 3030.
        guard !stopped, let url = URL(string: "ws://\(host.contains(":") ? host : host + ":3030")/websocket") else {
            onOffline?("Invalid host")
            return
        }
        task?.cancel(with: .goingAway, reason: nil)
        failPending("reconnecting")
        let t = session.webSocketTask(with: url)
        task = t
        lastFrame = Date()
        t.resume()
        receive(on: t)
        send(.status)
        send(.attributes)
    }

    private func tick() {
        // The printer answers every Cmd 0, so silence means the link is dead.
        if Date().timeIntervalSince(lastFrame) > 12 {
            onOffline?("No reply from \(host)")
            connect()
        } else {
            send(.status)
        }
    }

    private func receive(on t: URLSessionWebSocketTask) {
        t.receive { [weak self] result in
            DispatchQueue.main.async {
                guard let self, t === self.task, !self.stopped else { return }
                switch result {
                case .failure(let error):
                    self.onOffline?(error.localizedDescription)
                    self.failPending(error.localizedDescription)
                    // The timer reconnects once the silence threshold passes.
                    self.lastFrame = .distantPast
                case .success(let message):
                    self.lastFrame = Date()
                    switch message {
                    case .string(let s): self.handle(Data(s.utf8))
                    case .data(let d): self.handle(d)
                    @unknown default: break
                    }
                    self.receive(on: t)
                }
            }
        }
    }

    private func handle(_ data: Data) {
        guard let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        if let s = j["Status"] as? [String: Any] {
            onStatus?(PrintStatus(json: s))
        } else if let a = j["Attributes"] as? [String: Any] {
            onAttributes?(a)
        } else if let d = j["Data"] as? [String: Any], let id = d["RequestID"] as? String,
                  let done = pending.removeValue(forKey: id) {
            done(.success(d["Data"] as? [String: Any] ?? [:]))
        }
    }

    /// Sends a command. `completion` gets the reply's inner `Data` object (e.g. `Ack`) on the main queue.
    func send(_ cmd: SDCPCommand, data: [String: Any] = [:],
              completion: ((Result<[String: Any], Error>) -> Void)? = nil) {
        let requestID = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let body: [String: Any] = [
            "Id": UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased(),
            "Topic": "sdcp/request/\(mainboardID)",
            "Data": ["Cmd": cmd.rawValue, "Data": data, "RequestID": requestID, "MainboardID": mainboardID,
                     "TimeStamp": Int(Date().timeIntervalSince1970), "From": 0] as [String: Any],
        ]
        guard let task, let json = try? JSONSerialization.data(withJSONObject: body),
              let text = String(data: json, encoding: .utf8) else {
            completion?(.failure(SDCPError("Not connected")))
            return
        }
        if let completion {
            pending[requestID] = completion
            DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self] in
                self?.pending.removeValue(forKey: requestID)?(.failure(SDCPError("No reply")))
            }
        }
        task.send(.string(text)) { [weak self] error in
            guard let error else { return }
            DispatchQueue.main.async {
                self?.pending.removeValue(forKey: requestID)?(.failure(error))
            }
        }
    }

    private func failPending(_ reason: String) {
        let waiting = pending
        pending.removeAll()
        waiting.values.forEach { $0(.failure(SDCPError(reason))) }
    }
}

struct SDCPError: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}
