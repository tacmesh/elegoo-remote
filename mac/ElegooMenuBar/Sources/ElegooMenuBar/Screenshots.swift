import AppKit
import ImageIO
import SwiftUI
import UniformTypeIdentifiers

/// Renders the real panel views to PNGs and an animated GIF for the README.
///
/// Meant to run against mock printers (`tools/mock_printer.py`) so no private addresses appear, e.g.
/// `ElegooMenuBar --screenshots docs/images -printers '<hex JSON>' -captureUploads NO`.
/// The views are drawn from an off-screen window, so no screen-recording permission is needed.
@MainActor
enum Screenshots {
    private static var window: NSWindow!
    private static var hosting: NSHostingView<AnyView>!
    private static let ui = PanelState()
    private static let background = NSColor(calibratedWhite: 0.13, alpha: 1)

    static func run(into directory: URL) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let store = PrinterStore()
        let cam = CameraState()
        hosting = NSHostingView(rootView: AnyView(
            StatusPanel(ui: ui).environmentObject(store).environmentObject(cam)
                .background(Color(nsColor: background))))
        window = NSWindow(contentRect: NSRect(x: -4000, y: -4000, width: 320, height: 400),
                          styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .darkAqua)
        window.contentView = hosting
        window.orderFrontRegardless()

        Task {
            do {
                try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
                try await capture(store, into: directory)
                exit(0)
            } catch {
                FileHandle.standardError.write(Data("screenshots failed: \(error.localizedDescription)\n".utf8))
                exit(1)
            }
        }
        app.run()
    }

    private static func capture(_ store: PrinterStore, into directory: URL) async throws {
        // Wait for every printer to report a job and its thumbnail.
        for _ in 0..<60 where !store.printers.allSatisfy({ $0.online && $0.thumbnail != nil && !$0.attributes.isEmpty }) {
            try await pause(0.25)
        }
        guard let first = store.printers.first else { throw SDCPError("No printers configured") }
        let second = store.printers.count > 1 ? store.printers[1] : first

        ui.selected = first.id
        try await save("panel", to: directory)

        second.showInfo = true
        ui.selected = second.id
        try await save("printer-info", to: directory)
        second.showInfo = false

        ui.selected = first.id
        first.pendingAction = .stop
        try await save("confirm-stop", to: directory)
        first.pendingAction = nil

        ui.showSettings = true
        try await save("settings", to: directory)
        ui.showSettings = false

        // Animation: printing, pause with confirmation, resume, switch to the other printer.
        var frames: [CGImage] = []
        let interval = 0.25
        func record(_ seconds: Double) async throws {
            for _ in 0..<Int(seconds / interval) {
                frames.append(try await snapshot())
                try await pause(interval)
            }
        }
        try await record(3)
        first.pendingAction = .pause
        try await record(1.75)
        first.confirmPending()
        for _ in 0..<40 where first.status.status != 6 { try await record(interval) }
        try await record(1.5)
        first.resume()
        try await record(3.5)
        ui.selected = second.id
        try await record(3)
        ui.selected = first.id
        try await record(1)
        try writeGIF(frames, delay: interval, to: directory.appendingPathComponent("demo.gif"))
    }

    private static func pause(_ seconds: Double) async throws {
        try await Task.sleep(for: .milliseconds(Int(seconds * 1000)))
    }

    /// Draws the panel at its natural size.
    private static func snapshot() async throws -> CGImage {
        hosting.layoutSubtreeIfNeeded()
        let size = hosting.fittingSize
        window.setContentSize(size)
        hosting.layoutSubtreeIfNeeded()
        guard let rep = hosting.bitmapImageRepForCachingDisplay(in: hosting.bounds) else {
            throw SDCPError("Could not create a bitmap")
        }
        hosting.cacheDisplay(in: hosting.bounds, to: rep)
        guard let image = rep.cgImage else { throw SDCPError("Could not read the bitmap") }
        return image
    }

    private static func save(_ name: String, to directory: URL) async throws {
        // Give SwiftUI a moment to apply the state change and finish animations.
        try await pause(0.6)
        let image = try await snapshot()
        let rounded = try compose(image, width: image.width, height: image.height, cornerRadius: 24, transparent: true)
        try write(rounded, type: .png, to: directory.appendingPathComponent(name + ".png"))
    }

    /// Places a frame at the top of a canvas of the given size.
    private static func compose(_ image: CGImage, width: Int, height: Int, cornerRadius: CGFloat,
                                transparent: Bool) throws -> CGImage {
        guard let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
            throw SDCPError("Could not create a canvas")
        }
        let full = CGRect(x: 0, y: 0, width: width, height: height)
        if cornerRadius > 0 {
            ctx.addPath(CGPath(roundedRect: full, cornerWidth: cornerRadius, cornerHeight: cornerRadius, transform: nil))
            ctx.clip()
        }
        if !transparent || cornerRadius > 0 {
            ctx.setFillColor(background.cgColor)
            ctx.fill(full)
        }
        ctx.draw(image, in: CGRect(x: 0, y: height - image.height, width: image.width, height: image.height))
        guard let result = ctx.makeImage() else { throw SDCPError("Could not finish the canvas") }
        return result
    }

    private static func write(_ image: CGImage, type: UTType, to url: URL) throws {
        guard let dest = CGImageDestinationCreateWithURL(url as CFURL, type.identifier as CFString, 1, nil) else {
            throw SDCPError("Could not create \(url.lastPathComponent)")
        }
        CGImageDestinationAddImage(dest, image, nil)
        guard CGImageDestinationFinalize(dest) else { throw SDCPError("Could not write \(url.lastPathComponent)") }
        print("wrote \(url.path)")
    }

    private static func writeGIF(_ frames: [CGImage], delay: Double, to url: URL) throws {
        guard let width = frames.map(\.width).max(), let height = frames.map(\.height).max(),
              let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.gif.identifier as CFString,
                                                         frames.count, nil) else {
            throw SDCPError("Could not create \(url.lastPathComponent)")
        }
        CGImageDestinationSetProperties(dest, [kCGImagePropertyGIFDictionary: [kCGImagePropertyGIFLoopCount: 0]] as CFDictionary)
        let frameProperties = [kCGImagePropertyGIFDictionary: [kCGImagePropertyGIFUnclampedDelayTime: delay]] as CFDictionary
        for frame in frames {
            // Every frame gets the same canvas; panels of different heights are top-aligned on the background.
            let padded = try compose(frame, width: width, height: height, cornerRadius: 0, transparent: false)
            CGImageDestinationAddImage(dest, padded, frameProperties)
        }
        guard CGImageDestinationFinalize(dest) else { throw SDCPError("Could not write \(url.lastPathComponent)") }
        print("wrote \(url.path) (\(frames.count) frames)")
    }
}
