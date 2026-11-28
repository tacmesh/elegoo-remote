import AppKit
import Combine
import SwiftUI
import UserNotifications

/// One configured printer. `host` is whatever address reaches its SDCP port 3030: a proxy or the printer itself.
struct PrinterConfig: Codable, Identifiable, Equatable {
    var id = UUID()
    var name = ""
    var host = ""
    var mainboardID = ""
    /// HLS playlist for the camera (mediamtx); empty hides the Camera button.
    var camera = ""
    /// Optional second stream, e.g. an external webcam. Anything AVPlayer plays over HTTP (HLS, MP4).
    var camera2 = ""

    init(name: String = "", host: String = "", mainboardID: String = "", camera: String = "", camera2: String = "") {
        self.name = name
        self.host = host
        self.mainboardID = mainboardID
        self.camera = camera
        self.camera2 = camera2
    }

    /// Tolerates settings saved by versions with fewer fields.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(UUID.self, forKey: .id) ?? UUID()
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? ""
        host = try c.decodeIfPresent(String.self, forKey: .host) ?? ""
        mainboardID = try c.decodeIfPresent(String.self, forKey: .mainboardID) ?? ""
        camera = try c.decodeIfPresent(String.self, forKey: .camera) ?? ""
        camera2 = try c.decodeIfPresent(String.self, forKey: .camera2) ?? ""
    }

    static let original = PrinterConfig(name: "", host: "100.64.0.10", mainboardID: "0123456789abcdef",
                                        camera: "http://100.64.0.10:8890/video/index.m3u8")
}

/// Live state of one printer.
@MainActor
final class Printer: ObservableObject, Identifiable {
    let config: PrinterConfig
    nonisolated var id: UUID { config.id }

    @Published var status = PrintStatus()
    @Published var online = false
    @Published var offlineReason = "Connecting…"
    @Published var reportedName = ""
    @Published var videoStreams: (connected: Int, max: Int)?
    /// Raw Cmd 1 attributes, shown in the info section.
    @Published var attributes: [String: Any] = [:]
    @Published var busy = false
    @Published var lastActionMessage: String?
    /// Slicer preview of the file being printed, and a one-line summary of the job.
    @Published var thumbnail: NSImage?
    @Published var jobSummary = ""
    /// Local copy of the file that is printing, if it was sent from this Mac while the app was running.
    @Published var capturedFile: URL?

    private var client: SDCPClient?
    private var previous: PrintStatus?
    private var loadedTaskID = ""

    init(config: PrinterConfig) {
        self.config = config
        connect()
    }

    var displayName: String {
        if !config.name.isEmpty { return config.name }
        return reportedName.isEmpty ? config.host : reportedName
    }

    /// Configured streams in order: the main camera, then the second one.
    var cameras: [(label: String, url: URL)] {
        [("Main", config.camera), ("Second", config.camera2)].compactMap { label, text in
            let trimmed = text.trimmingCharacters(in: .whitespaces)
            return trimmed.isEmpty ? nil : URL(string: trimmed).map { (label, $0) }
        }
    }

    func cameraURL(_ index: Int) -> URL? {
        cameras.indices.contains(index) ? cameras[index].url : cameras.first?.url
    }

    /// Label/value rows describing the printer, from its attributes and latest status.
    var info: [(label: String, value: String)] {
        var rows: [(String, String)] = []
        func text(_ key: String) -> String? {
            switch attributes[key] {
            case let s as String: return s.isEmpty ? nil : s
            case let n as NSNumber: return n.stringValue
            default: return nil
            }
        }
        func add(_ label: String, _ value: String?) {
            if let value, !value.isEmpty { rows.append((label, value)) }
        }
        add("Model", [text("BrandName"), text("MachineName")].compactMap { $0 }.joined(separator: " "))
        add("Name", text("Name"))
        add("Firmware", text("FirmwareVersion"))
        add("Protocol", text("ProtocolVersion").map { "SDCP \($0)" })
        add("Screen", text("Resolution").map { "\($0) px" })
        add("Build volume", text("XYZsize").map { "\($0) mm" })
        add("Address", text("MainboardIP").map { $0 == config.host ? $0 : "\($0) via \(config.host)" })
        add("Network", text("NetworkStatus"))
        add("Mainboard ID", text("MainboardID"))
        if let bytes = (attributes["RemainingMemory"] as? NSNumber)?.doubleValue {
            add("Free storage", String(format: "%.1f GB", bytes / 1_000_000_000))
        }
        if let usb = (attributes["UsbDiskStatus"] as? NSNumber)?.intValue {
            add("USB drive", usb == 1 ? "Connected" : "Not connected")
        }
        add("File types", (attributes["SupportFileType"] as? [String])?.joined(separator: ", "))
        if let cam = (attributes["CameraStatus"] as? NSNumber)?.intValue {
            add("Camera", cam == 1 ? "Connected" : "Not connected")
        }
        if let v = videoStreams { add("Video streams", "\(v.connected) of \(v.max) in use") }
        if let used = status.releaseFilm {
            let max = (attributes["ReleaseFilmMax"] as? NSNumber)?.intValue
            add("Release film", max.map { "\(used) of \($0) layers (\(Int(100 * Double(used) / Double(Swift.max($0, 1))))%)" }
                ?? "\(used) layers")
        }
        if let devices = attributes["DevicesStatus"] as? [String: Any], !devices.isEmpty {
            let failing = devices.filter { ($0.value as? NSNumber)?.intValue != 1 }.keys.sorted()
            add("Self-check", failing.isEmpty ? "All \(devices.count) parts OK" : "Problem: " + failing.joined(separator: ", "))
        }
        return rows
    }
    var cameraPageURL: URL? {
        config.camera.hasSuffix("/index.m3u8") ? URL(string: String(config.camera.dropLast("/index.m3u8".count))) : nil
    }

    var color: Color {
        guard online else { return .gray }
        if status.errorNumber != 0 { return .red }
        switch status.status {
        case 1, 2, 3, 4: return .green
        case 5, 6: return .orange
        case 7, 8: return .red
        case 9: return .blue
        default: return .gray
        }
    }

    private func connect() {
        let c = SDCPClient(host: config.host, mainboardID: config.mainboardID)
        c.onStatus = { [weak self] s in self?.update(s) }
        c.onAttributes = { [weak self] a in
            self?.reportedName = a["Name"] as? String ?? ""
            self?.attributes = a
            if let n = (a["NumberOfVideoStreamConnected"] as? NSNumber)?.intValue,
               let m = (a["MaximumVideoStreamAllowed"] as? NSNumber)?.intValue {
                self?.videoStreams = (n, m)
            }
        }
        c.onOffline = { [weak self] reason in
            guard let self else { return }
            if self.offlineReason != reason { NSLog("%@ offline: %@", self.config.host, reason) }
            self.online = false
            self.offlineReason = reason
        }
        client = c
        c.start()
    }

    func disconnect() {
        client?.stop()
        client = nil
    }

    private func update(_ new: PrintStatus) {
        if !online { NSLog("%@ online: %@ layer %d/%d", config.host, new.stateName, new.currentLayer, new.totalLayer) }
        online = true
        if let old = previous {
            let file = new.filename.isEmpty ? old.filename : new.filename
            if old.isActive && new.status == 9 {
                notify("Print finished", file)
            } else if old.isActive && (new.status == 0 || new.status == 8) {
                notify("Print stopped", file)
            } else if new.errorNumber != 0 && new.errorNumber != old.errorNumber {
                notify("Printer error", "Code \(new.errorNumber) · \(file)")
            }
        }
        if new.filename != previous?.filename {
            capturedFile = UploadCapture.captured(named: new.filename)
        }
        previous = new
        status = new
        if new.taskID != loadedTaskID { loadJob(new.taskID) }
    }

    func refreshCapturedFile() { capturedFile = UploadCapture.captured(named: status.filename) }

    func pause() { control(.pause, "Pause") }
    func resume() { control(.resume, "Resume") }

    func stopPrint() {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "Stop and cancel the print on \(displayName)?"
        alert.informativeText = "This cannot be undone."
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: "Stop print").hasDestructiveAction = true
        guard alert.runModal() == .alertSecondButtonReturn else { return }
        control(.stop, "Stop")
    }

    private func control(_ cmd: SDCPCommand, _ label: String) {
        guard let client else { return }
        busy = true
        client.send(cmd) { [weak self] result in
            guard let self else { return }
            self.busy = false
            switch result {
            case .success(let d) where (d["Ack"] as? NSNumber)?.intValue == 0:
                self.lastActionMessage = "\(label) sent"
            case .success(let d):
                self.lastActionMessage = "\(label) refused (Ack \(d["Ack"] ?? "?"))"
            case .failure(let e):
                self.lastActionMessage = "\(label) failed: \(e.localizedDescription)"
            }
            client.send(.status)
        }
    }

    func refreshAttributes() { client?.send(.attributes) }

    /// Fetches the task's details (Cmd 321) and its preview image from the same host.
    private func loadJob(_ taskID: String) {
        loadedTaskID = taskID
        thumbnail = nil
        jobSummary = ""
        guard !taskID.isEmpty, let client else { return }
        client.send(.taskDetails, data: ["Id": [taskID]]) { [weak self] result in
            guard let self, self.loadedTaskID == taskID, case .success(let d) = result,
                  let detail = (d["HistoryDetailList"] as? [[String: Any]])?.first else {
                // Let the next status frame retry.
                if self?.loadedTaskID == taskID { self?.loadedTaskID = "" }
                return
            }
            if let slice = detail["SliceInformation"] as? [String: Any] {
                var parts: [String] = []
                if let h = (slice["layer_height"] as? NSNumber)?.doubleValue, h > 0 {
                    parts.append(String(format: "%.2f mm layers", h))
                }
                if let v = (slice["volume"] as? NSNumber)?.doubleValue, v > 0 {
                    parts.append(String(format: "%.0f ml", v))
                }
                if let w = (slice["weight"] as? NSNumber)?.doubleValue, w > 0 {
                    parts.append(String(format: "%.0f g", w))
                }
                self.jobSummary = parts.joined(separator: " · ")
            }
            // The printer reports its LAN address; fetch the same path through the configured host instead.
            guard let reported = detail["Thumbnail"] as? String, var parts = URLComponents(string: reported) else { return }
            parts.host = self.config.host
            guard let url = parts.url else { return }
            Task {
                guard let (data, _) = try? await URLSession.shared.data(from: url),
                      let image = NSImage(data: data), self.loadedTaskID == taskID else { return }
                self.thumbnail = image
            }
        }
    }

    private func notify(_ title: String, _ body: String) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.subtitle = displayName
        content.body = body
        content.sound = .default
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }
}

/// The configured printers plus the services they share: discovery relay and upload capture.
@MainActor
final class PrinterStore: ObservableObject {
    @Published private(set) var printers: [Printer] = []
    @Published var relayBound = false
    @Published var captureState = ""
    /// Printer shown in the large model window.
    @Published var focusedPrinterID: UUID?

    /// Route ChituManager/CHITUBOX through this app so files sent to the first printer are kept locally.
    @AppStorage("captureUploads") var captureUploads = true

    private let relay = DiscoveryRelay()
    private let capture = UploadCapture()
    private var forwarding: [UUID: AnyCancellable] = [:]

    init() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        capture.onState = { [weak self] text in self?.captureState = text }
        capture.onCaptured = { [weak self] url in
            guard let self else { return }
            self.captureState = "Saved \(url.lastPathComponent)"
            // Keep the new file and whatever is printing; older captures have served their purpose.
            UploadCapture.prune(keeping: Set(self.printers.map(\.status.filename) + [url.lastPathComponent]))
            self.printers.forEach { $0.refreshCapturedFile() }
        }
        apply(Self.loadConfigs(), save: false)
        relayBound = relay.start()
    }

    var configs: [PrinterConfig] { printers.map(\.config) }

    func printer(_ id: UUID?) -> Printer? { printers.first { $0.id == id } }

    /// The printer whose uploads are captured: the first in the list.
    var capturePrinter: Printer? { captureUploads ? printers.first : nil }

    var menuTitle: String {
        guard printers.contains(where: \.online) else { return printers.isEmpty ? "no printer" : "offline" }
        let active = printers.filter { $0.online && $0.status.isActive }
            .sorted { $0.status.totalTicks - $0.status.currentTicks < $1.status.totalTicks - $1.status.currentTicks }
        guard let next = active.first else {
            let online = printers.filter(\.online)
            return online.count == 1 ? online[0].status.stateName : "\(online.count) idle"
        }
        let more = active.count > 1 ? "  +\(active.count - 1)" : ""
        return "\(next.status.percent)% · \(next.status.remaining)\(more)"
    }

    /// Replaces the printer list. Printers whose settings did not change keep their connection.
    func apply(_ newConfigs: [PrinterConfig], save: Bool = true) {
        var next: [Printer] = []
        for config in newConfigs where !config.host.isEmpty {
            if let existing = printers.first(where: { $0.config == config }) {
                next.append(existing)
            } else {
                let printer = Printer(config: config)
                forwarding[config.id] = printer.objectWillChange.sink { [weak self] _ in self?.objectWillChange.send() }
                next.append(printer)
            }
        }
        for old in printers where !next.contains(where: { $0 === old }) {
            old.disconnect()
            if !next.contains(where: { $0.id == old.id }) { forwarding[old.id] = nil }
        }
        printers = next
        if save, let data = try? JSONEncoder().encode(newConfigs) {
            UserDefaults.standard.set(data, forKey: "printers")
        }
        applyServices()
    }

    func setCaptureUploads(_ on: Bool) {
        captureUploads = on
        applyServices()
    }

    private func applyServices() {
        var hosts: [String] = []
        // Loopback hosts are skipped: asking our own relay would make it ask itself again.
        for host in printers.map(\.config.host) where !hosts.contains(host) && !host.hasPrefix("127.") {
            hosts.append(host)
        }
        if let target = capturePrinter {
            capture.start(host: target.config.host)
            relay.configure(hosts: hosts, advertise: [target.config.host: "127.0.0.1"])
        } else {
            relay.configure(hosts: hosts, advertise: [:])
            captureState = captureUploads ? "" : "Upload capture is off"
        }
    }

    /// Asks a host's discovery port for the printer's MainboardID and name.
    func detect(host: String) async -> (id: String, name: String)? {
        await Task.detached { DiscoveryRelay.discover(host: host) }.value
    }

    private static func loadConfigs() -> [PrinterConfig] {
        let defaults = UserDefaults.standard
        if let data = defaults.data(forKey: "printers"),
           let saved = try? JSONDecoder().decode([PrinterConfig].self, from: data) {
            return saved
        }
        // First run, or settings from the single-printer version.
        var first = PrinterConfig.original
        if let host = defaults.string(forKey: "host"), !host.isEmpty {
            first.host = host
            first.camera = "http://\(host):8890/video/index.m3u8"
        }
        if let id = defaults.string(forKey: "mainboardID"), !id.isEmpty { first.mainboardID = id }
        return [first]
    }
}
