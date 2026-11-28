import AVKit
import ServiceManagement
import SwiftUI

struct ElegooMenuBarApp: App {
    @StateObject private var store = PrinterStore()
    @StateObject private var cam = CameraState()
    @StateObject private var preview = ModelPreview()

    var body: some Scene {
        MenuBarExtra {
            StatusPanel().environmentObject(store).environmentObject(cam)
        } label: {
            Image(systemName: "printer.fill")
            Text(store.menuTitle)
        }
        .menuBarExtraStyle(.window)

        Window("Printer camera", id: "camera") {
            CameraView().environmentObject(store).environmentObject(cam)
        }
        .defaultSize(width: 640, height: 400)

        Window("Printing model", id: "model") {
            ModelWindow().environmentObject(store).environmentObject(preview)
        }
        .defaultSize(width: 720, height: 600)
    }
}

struct StatusPanel: View {
    @EnvironmentObject var store: PrinterStore
    @StateObject private var ui: PanelState

    /// The panel state can be supplied from outside so the screenshot mode can drive it.
    @MainActor init(ui: PanelState? = nil) {
        _ui = StateObject(wrappedValue: ui ?? PanelState())
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if store.printers.isEmpty {
                Text("No printers yet. Add one in Settings.").font(.callout).foregroundStyle(.secondary)
            }
            if store.printers.count > 1 {
                tabs
            }
            if let printer = store.printer(ui.selected) ?? store.printers.first {
                // The id makes each tab a fresh card, so per-card state does not leak between printers.
                PrinterCard(printer: printer).id(printer.id)
                Divider()
            }
            footer
            if ui.showSettings {
                SettingsSection()
            }
        }
        .padding(14)
        .frame(width: 320)
    }

    /// One tab per printer: state dot, name, and progress while it prints.
    private var tabs: some View {
        let current = (store.printer(ui.selected) ?? store.printers.first)?.id
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 4) {
                ForEach(store.printers) { printer in
                    Button { ui.selected = printer.id } label: {
                        HStack(spacing: 5) {
                            Circle().fill(printer.color).frame(width: 7, height: 7)
                            Text(printer.displayName).lineLimit(1)
                            if printer.online && printer.status.isActive {
                                Text("\(printer.status.percent)%").monospacedDigit().foregroundStyle(.secondary)
                            }
                        }
                    }
                    .buttonStyle(PanelButtonStyle(flat: printer.id != current))
                }
            }
        }
        .font(.callout)
    }

    private var footer: some View {
        HStack {
            Button { ui.showSettings.toggle() } label: {
                Label("Settings", systemImage: ui.showSettings ? "chevron.down" : "chevron.right")
            }
            Spacer()
            Button("Quit") { NSApp.terminate(nil) }
        }
        .buttonStyle(PanelButtonStyle(flat: true))
        .font(.callout)
    }
}

/// Status, progress and controls for one printer.
struct PrinterCard: View {
    @ObservedObject var printer: Printer
    @EnvironmentObject var store: PrinterStore
    @EnvironmentObject var cam: CameraState
    @Environment(\.openWindow) private var openWindow

    private var status: PrintStatus { printer.status }
    private var showsCamera: Bool { cam.printerID == printer.id && cam.mode != .off }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                Circle().fill(printer.color).frame(width: 9, height: 9)
                Text(printer.displayName).font(.headline).lineLimit(1)
                Spacer()
                Text(printer.online ? status.stateName : "Offline").font(.subheadline).foregroundStyle(.secondary)
            }
            if printer.online {
                progress
                if let pending = printer.pendingAction {
                    confirmation(pending)
                } else {
                    controls
                }
                if showsCamera && cam.mode == .inline {
                    inlineCamera
                }
            } else {
                Text(printer.offlineReason)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let message = printer.lastActionMessage {
                Text(message).font(.caption).foregroundStyle(.secondary)
            }
            if printer.online && !printer.info.isEmpty {
                Divider()
                // Same look as the Settings toggle in the footer.
                Button { printer.showInfo.toggle() } label: {
                    Label("Printer info", systemImage: printer.showInfo ? "chevron.down" : "chevron.right")
                }
                .buttonStyle(PanelButtonStyle(flat: true))
                .font(.callout)
                if printer.showInfo {
                    Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 10, verticalSpacing: 3) {
                        ForEach(printer.info, id: \.label) { row in
                            GridRow {
                                Text(row.label).foregroundStyle(.secondary)
                                Text(row.value).textSelection(.enabled)
                            }
                        }
                    }
                    .font(.caption)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .onAppear { printer.refreshAttributes() }
                }
            }
        }
    }

    private var progress: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !status.filename.isEmpty {
                HStack(alignment: .top, spacing: 10) {
                    if let thumbnail = printer.thumbnail {
                        Button {
                            store.focusedPrinterID = printer.id
                            openWindow(id: "model")
                            NSApp.activate(ignoringOtherApps: true)
                        } label: {
                            Image(nsImage: thumbnail)
                                .resizable()
                                .aspectRatio(contentMode: .fit)
                                .frame(width: 96)
                                .clipShape(RoundedRectangle(cornerRadius: 6))
                                .overlay(alignment: .bottomTrailing) {
                                    Image(systemName: "arrow.up.left.and.arrow.down.right")
                                        .font(.system(size: 9, weight: .bold))
                                        .padding(3)
                                        .background(.black.opacity(0.55), in: .rect(cornerRadius: 4))
                                        .foregroundStyle(.white)
                                        .padding(3)
                                }
                        }
                        .buttonStyle(.plain)
                        .help("Open the large, rotatable view")
                    }
                    VStack(alignment: .leading, spacing: 3) {
                        Text(status.filename)
                            .font(.caption)
                            .lineLimit(printer.thumbnail == nil ? 1 : 3)
                            .truncationMode(.middle)
                        if !printer.jobSummary.isEmpty {
                            Text(printer.jobSummary).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                }
            }
            // Drawn by hand: the system bar loses its tint whenever the panel is not the key window.
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(.primary.opacity(0.12))
                    Capsule().fill(printer.color)
                        .frame(width: max(6, geo.size.width * status.fraction))
                        .animation(.easeOut(duration: 0.3), value: status.fraction)
                }
            }
            .frame(height: 6)
            HStack {
                Text("\(status.percent)%").monospacedDigit().bold()
                Spacer()
                if status.isActive {
                    Label("\(status.remaining) left", systemImage: "clock")
                }
            }
            .font(.callout)
            HStack {
                Label("Layer \(status.currentLayer) / \(status.totalLayer)", systemImage: "square.stack.3d.up")
                Spacer()
                Label(String(format: "UV %.1f °C", status.uvTemp), systemImage: "thermometer.medium")
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            if status.errorNumber != 0 {
                Label("Error code \(status.errorNumber)", systemImage: "exclamationmark.triangle.fill")
                    .font(.callout)
                    .foregroundStyle(.red)
            }
        }
    }

    /// Replaces the control row until the user confirms or cancels.
    private func confirmation(_ action: Printer.PendingAction) -> some View {
        let stop = action == .stop
        return VStack(alignment: .leading, spacing: 6) {
            Text(stop ? "Stop and cancel this print?" : "Pause this print?").font(.callout).bold()
            Text(stop ? "This cannot be undone."
                      : "The printer finishes the current layer and lifts the plate. You can resume afterwards.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("Cancel") { printer.pendingAction = nil }
                    .buttonStyle(PanelButtonStyle())
                Spacer()
                Button { printer.confirmPending() } label: {
                    Label(stop ? "Stop print" : "Pause print", systemImage: stop ? "stop.fill" : "pause.fill")
                }
                .buttonStyle(PanelButtonStyle(tint: stop ? .red : .orange))
            }
        }
        .padding(8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background((stop ? Color.red : Color.orange).opacity(0.10), in: .rect(cornerRadius: 8))
    }

    private var controls: some View {
        HStack {
            if status.isPaused {
                Button { printer.resume() } label: { Label("Resume", systemImage: "play.fill") }
                    .buttonStyle(PanelButtonStyle(tint: .green))
            } else if status.status == 5 {
                // The printer finishes the layer and lifts before it reports Paused; Resume appears then.
                Button {} label: { Label("Pausing…", systemImage: "hourglass") }
                    .buttonStyle(PanelButtonStyle(tint: .orange))
                    .disabled(true)
            } else if status.isActive && status.status != 7 {
                Button { printer.pendingAction = .pause } label: { Label("Pause", systemImage: "pause.fill") }
                    .buttonStyle(PanelButtonStyle(tint: .orange))
            }
            if status.isActive && status.status != 7 {
                Button { printer.pendingAction = .stop } label: {
                    Label("Stop", systemImage: "stop.fill")
                }
                .buttonStyle(PanelButtonStyle(tint: .red))
            }
            Spacer()
            if !printer.cameras.isEmpty {
                Button {
                    if showsCamera && cam.mode == .window {
                        // Already playing in the external window: bring it forward.
                        openWindow(id: "camera")
                        NSApp.activate(ignoringOtherApps: true)
                    } else if showsCamera {
                        cam.mode = .off
                    } else {
                        // One stream at a time: switching printers replaces the current one.
                        cam.unload()
                        cam.printerID = printer.id
                        cam.source = 0
                        cam.mode = .inline
                    }
                } label: {
                    Label("Camera", systemImage: showsCamera ? "video.slash.fill" : "video.fill")
                }
            }
        }
        .buttonStyle(PanelButtonStyle())
        .disabled(printer.busy)
    }

    private var inlineCamera: some View {
        VStack(alignment: .leading, spacing: 6) {
            PlayerView(player: cam.player, controls: .none)
                .frame(height: 164)
                .clipShape(RoundedRectangle(cornerRadius: 6))
                .onAppear {
                    printer.refreshAttributes()
                    cam.start(printer.cameraURL(cam.source))
                }
                .onDisappear {
                    // Free the printer's stream slot when the panel closes or the camera is switched off.
                    if cam.mode != .window { cam.unload() }
                }
            HStack {
                CameraSourcePicker(printer: printer)
                CameraStatusText(printer: printer)
                Spacer()
                Button {
                    cam.mode = .window
                    openWindow(id: "camera")
                    NSApp.activate(ignoringOtherApps: true)
                } label: {
                    Label("Full screen", systemImage: "arrow.up.left.and.arrow.down.right")
                }
                .buttonStyle(PanelButtonStyle())
            }
            .font(.caption)
        }
    }
}

struct SettingsSection: View {
    @EnvironmentObject var store: PrinterStore
    @StateObject private var form = SettingsForm()

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach($form.drafts) { $draft in
                DisclosureGroup(draft.name.isEmpty ? (draft.host.isEmpty ? "New printer" : draft.host) : draft.name) {
                    VStack(alignment: .leading, spacing: 6) {
                        LabeledContent("Name") { TextField("Optional", text: $draft.name) }
                        LabeledContent("Host") { TextField("IP of the printer or its proxy", text: $draft.host) }
                        LabeledContent("Mainboard ID") { TextField("Use Detect", text: $draft.mainboardID) }
                        LabeledContent("Camera") { TextField("HLS URL, optional", text: $draft.camera) }
                        LabeledContent("Camera 2") { TextField("Second stream URL, optional", text: $draft.camera2) }
                        HStack {
                            Button("Detect ID") { detect(draft.id) }
                                .disabled(draft.host.isEmpty)
                            Spacer()
                            Button("Remove") {
                                form.drafts.removeAll { $0.id == draft.id }
                            }
                            .buttonStyle(PanelButtonStyle(tint: .red))
                        }
                    }
                    .padding(.top, 4)
                }
            }
            HStack {
                Button { form.drafts.append(PrinterConfig()) } label: { Label("Add printer", systemImage: "plus") }
                Spacer()
                Button("Apply") {
                    for i in form.drafts.indices {
                        form.drafts[i].host = form.drafts[i].host.trimmingCharacters(in: .whitespaces)
                        form.drafts[i].mainboardID = form.drafts[i].mainboardID.trimmingCharacters(in: .whitespaces)
                    }
                    form.drafts.removeAll { $0.host.isEmpty }
                    store.apply(form.drafts)
                    form.note = store.printers.count > 1 ? "Restart ChituManager to see new printers." : nil
                }
                .disabled(form.drafts == store.configs)
            }
            Divider()
            Toggle("Launch at login", isOn: $form.launchAtLogin)
                .onChange(of: form.launchAtLogin) { _, on in
                    do {
                        if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
                    } catch {
                        form.note = error.localizedDescription
                        form.launchAtLogin = SMAppService.mainApp.status == .enabled
                    }
                }
            Toggle(captureLabel, isOn: Binding(
                get: { store.captureUploads },
                set: { on in
                    store.setCaptureUploads(on)
                    form.note = "Restart ChituManager so it finds the printer again."
                }))
            if let note = form.note {
                Text(note).font(.caption).foregroundStyle(.secondary)
            }
            if !store.captureState.isEmpty {
                Label(store.captureState, systemImage: "tray.and.arrow.down")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Label(store.relayBound ? "Discovery relay listening on UDP 3000"
                                   : "Discovery relay off: UDP 3000 is in use",
                  systemImage: store.relayBound ? "dot.radiowaves.left.and.right" : "exclamationmark.triangle")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .textFieldStyle(.roundedBorder)
        .buttonStyle(PanelButtonStyle())
        .font(.callout)
        .onAppear { form.drafts = store.configs }
    }

    /// Capture can only stand in for one printer, because clients always connect to port 3030 on one local address.
    private var captureLabel: String {
        guard store.printers.count > 1, let first = store.printers.first else {
            return "Keep a copy of files sent to the printer"
        }
        return "Keep a copy of files sent to \(first.displayName)"
    }

    private func detect(_ id: UUID) {
        guard let host = form.drafts.first(where: { $0.id == id })?.host else { return }
        Task {
            let found = await store.detect(host: host)
            guard let i = form.drafts.firstIndex(where: { $0.id == id }) else { return }
            if let found {
                form.drafts[i].mainboardID = found.id
                if form.drafts[i].name.isEmpty { form.drafts[i].name = found.name }
                form.note = "Found \(found.name.isEmpty ? found.id : found.name)"
            } else {
                form.note = "No discovery reply from \(host)"
            }
        }
    }
}

/// External camera window. Opens in full screen; Esc or the green button drops back to a normal window.
struct CameraView: View {
    @EnvironmentObject var store: PrinterStore
    @EnvironmentObject var cam: CameraState
    @Environment(\.dismissWindow) private var dismissWindow

    private var printer: Printer? { store.printer(cam.printerID) }

    var body: some View {
        VStack(spacing: 0) {
            PlayerView(player: cam.player, controls: .inline, enterFullScreen: true)
                .frame(minWidth: 480, minHeight: 270)
            HStack {
                if let printer {
                    Text(printer.displayName).bold()
                    CameraSourcePicker(printer: printer)
                    CameraStatusText(printer: printer)
                }
                Spacer()
                Button("Reload") {
                    printer?.refreshAttributes()
                    cam.start(printer?.cameraURL(cam.source), force: true)
                }
                Button("Show in widget") {
                    cam.unload()
                    cam.mode = .inline
                    dismissWindow(id: "camera")
                }
                if cam.source == 0, let page = printer?.cameraPageURL {
                    Button("Open in browser") { NSWorkspace.shared.open(page) }
                }
            }
            .font(.caption)
            .padding(8)
        }
        .onAppear {
            cam.mode = .window
            printer?.refreshAttributes()
            cam.start(printer?.cameraURL(cam.source))
        }
        .onDisappear {
            if cam.mode == .window {
                cam.mode = .off
                cam.unload()
            }
        }
    }
}

/// Switches between a printer's streams; hidden when it has only one.
struct CameraSourcePicker: View {
    @ObservedObject var printer: Printer
    @EnvironmentObject var cam: CameraState

    var body: some View {
        if printer.cameras.count > 1 {
            Picker("Stream", selection: Binding(
                get: { cam.source },
                set: { index in
                    cam.source = index
                    cam.start(printer.cameraURL(index), force: true)
                })) {
                ForEach(Array(printer.cameras.enumerated()), id: \.offset) { index, camera in
                    Text(camera.label).tag(index)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
        }
    }
}

struct CameraStatusText: View {
    @ObservedObject var printer: Printer
    @EnvironmentObject var cam: CameraState

    var body: some View {
        if let failure = cam.failure {
            Label(failure, systemImage: "exclamationmark.triangle").lineLimit(2)
        } else if let v = printer.videoStreams {
            Text("Printer video streams: \(v.connected) of \(v.max)")
                .foregroundStyle(v.connected > v.max ? .red : .secondary)
        }
    }
}

// View state lives in ObservableObjects because the command line tools ship no SwiftUI macro plugin for @State.
@MainActor final class PanelState: ObservableObject {
    @Published var showSettings = false
    /// Printer shown in the panel when there are several; nil means the first.
    @Published var selected: UUID?
}

@MainActor final class SettingsForm: ObservableObject {
    @Published var drafts: [PrinterConfig] = []
    @Published var note: String?
    @Published var launchAtLogin = SMAppService.mainApp.status == .enabled
}

/// One player shared by the panel and the external window, so switching between them keeps the stream.
@MainActor final class CameraState: ObservableObject {
    enum Mode { case off, inline, window }

    let player = AVPlayer()
    @Published var mode = Mode.off
    /// Which printer's camera is showing, and which of its streams.
    @Published var printerID: UUID?
    @Published var source = 0
    @Published var failure: String?
    private var url: URL?
    private var observer: NSObjectProtocol?

    init() {
        observer = NotificationCenter.default.addObserver(
            forName: AVPlayerItem.failedToPlayToEndTimeNotification, object: nil, queue: .main
        ) { [weak self] n in
            let text = (n.userInfo?[AVPlayerItemFailedToPlayToEndTimeErrorKey] as? Error)?.localizedDescription
            Task { @MainActor in self?.failure = text ?? "Playback failed" }
        }
    }

    /// Starts playback, or keeps the current stream if it is already loaded from the same URL.
    func start(_ newURL: URL?, force: Bool = false) {
        guard let newURL else {
            failure = "Invalid host"
            return
        }
        if !force, newURL == url, player.currentItem != nil {
            player.play()
            return
        }
        failure = nil
        url = newURL
        let item = AVPlayerItem(url: newURL)
        player.replaceCurrentItem(with: item)
        player.play()
        // AVPlayer reports a missing or empty stream through the item's status, not a notification.
        Task {
            try? await Task.sleep(for: .seconds(12))
            if player.currentItem === item, item.status != .readyToPlay {
                failure = item.error?.localizedDescription ?? "No video from the proxy yet"
            }
        }
    }

    func unload() {
        player.replaceCurrentItem(with: nil)
        failure = nil
    }
}

/// AppKit player view. SwiftUI's `VideoPlayer` aborts at runtime in builds made without Xcode.
struct PlayerView: NSViewRepresentable {
    let player: AVPlayer
    var controls: AVPlayerViewControlsStyle = .inline
    var enterFullScreen = false

    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.player = player
        view.controlsStyle = controls
        if enterFullScreen {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                guard let window = view.window, !window.styleMask.contains(.fullScreen) else { return }
                window.collectionBehavior.insert(.fullScreenPrimary)
                window.toggleFullScreen(nil)
            }
        }
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) {
        view.player = player
    }
}

/// Button look used throughout the panel: a soft fill that brightens under the pointer and when pressed.
/// `flat` buttons (Settings, Printer info, Quit) have no fill until hovered.
struct PanelButtonStyle: ButtonStyle {
    var tint: Color?
    var flat = false

    func makeBody(configuration: Configuration) -> some View {
        Surface(configuration: configuration, tint: tint, flat: flat)
    }

    private struct Surface: View {
        let configuration: Configuration
        let tint: Color?
        let flat: Bool
        @StateObject private var hover = HoverState()
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            let lit = hover.inside && isEnabled
            let fill: Double = configuration.isPressed ? 0.38 : lit ? 0.26 : flat ? 0 : 0.13
            configuration.label
                .foregroundStyle(tint ?? .primary)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background((tint ?? .primary).opacity(tint == nil ? fill * 0.6 : fill), in: .rect(cornerRadius: 6))
                .contentShape(.rect(cornerRadius: 6))
                .opacity(isEnabled ? 1 : 0.4)
                .onHover { hover.inside = $0 }
                .animation(.easeOut(duration: 0.12), value: lit)
        }
    }
}

@MainActor final class HoverState: ObservableObject {
    @Published var inside = false
}
