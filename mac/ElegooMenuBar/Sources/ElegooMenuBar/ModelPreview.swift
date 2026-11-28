import AppKit
import ModelIO
import SceneKit
import SceneKit.ModelIO
import SwiftUI

/// Finds the mesh the print was sliced from on this Mac and loads it for the rotatable view.
/// The printer only holds sliced layers, so the 3D view needs the original STL/OBJ.
@MainActor final class ModelPreview: ObservableObject {
    @Published var scene: SCNScene?
    @Published var sourceURL: URL?
    @Published var loading = false
    @Published var message: String?
    @Published var showSlicerImage = false
    private var locatedFor = ""

    /// Slicer output is named `<model>.stl_<settings>.ctb`; returns `<model>.stl`.
    static func meshName(fromPrintFile name: String) -> String? {
        for ext in [".stl", ".obj"] {
            if let r = name.range(of: ext + "_", options: .caseInsensitive) {
                return String(name[..<r.lowerBound]) + ext
            }
        }
        return nil
    }

    /// Looks the mesh up with Spotlight, once per print file.
    func locate(forPrintFile name: String) {
        guard name != locatedFor else { return }
        locatedFor = name
        scene = nil
        sourceURL = nil
        message = nil
        guard let mesh = Self.meshName(fromPrintFile: name) else {
            message = "Can't tell the model file from the print's name. Choose it manually."
            return
        }
        loading = true
        Task {
            let found = await Task.detached { Self.spotlight(name: mesh) }.value
            guard self.locatedFor == name else { return }
            if let found {
                self.load(found)
            } else {
                self.loading = false
                self.message = "\(mesh) was not found on this Mac. Choose it manually."
            }
        }
    }

    func chooseFile() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = ["stl", "obj"].compactMap { .init(filenameExtension: $0) }
        panel.message = "Choose the model that is printing"
        if panel.runModal() == .OK, let url = panel.url { load(url) }
    }

    func load(_ url: URL) {
        loading = true
        message = nil
        Task {
            let node = await Task.detached { Self.buildNode(url) }.value
            self.loading = false
            guard let node else {
                self.message = "Could not read \(url.lastPathComponent)."
                return
            }
            let scene = SCNScene()
            scene.background.contents = NSColor(white: 0.08, alpha: 1)
            scene.rootNode.addChildNode(node.value)
            // Start from a three-quarter view that fits the whole model.
            let (lo, hi) = node.value.boundingBox
            let size = max(hi.x - lo.x, hi.y - lo.y, hi.z - lo.z)
            let camera = SCNCamera()
            camera.zNear = Double(size) / 100
            camera.zFar = Double(size) * 20
            let eye = SCNNode()
            eye.camera = camera
            eye.position = SCNVector3(size * 0.6, size * 0.4, size * 0.85)
            eye.look(at: SCNVector3Zero)
            scene.rootNode.addChildNode(eye)
            self.scene = scene
            self.sourceURL = url
            self.showSlicerImage = false
        }
    }

    /// Newest file with exactly this name, by modification date.
    nonisolated private static func spotlight(name: String) -> URL? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/mdfind")
        p.arguments = ["-name", name]
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return nil }
        let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        p.waitUntilExit()
        return out.split(separator: "\n")
            .map { URL(fileURLWithPath: String($0)) }
            .filter { $0.lastPathComponent.caseInsensitiveCompare(name) == .orderedSame }
            .max { modified($0) < modified($1) }
    }

    nonisolated private static func modified(_ url: URL) -> Date {
        (try? url.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate ?? .distantPast
    }

    nonisolated private static func buildNode(_ url: URL) -> SendableNode? {
        let asset = MDLAsset(url: url)
        guard asset.count > 0 else { return nil }
        let loaded = SCNScene(mdlAsset: asset)
        let material = SCNMaterial()
        material.diffuse.contents = NSColor(calibratedRed: 0.20, green: 0.55, blue: 0.95, alpha: 1)
        material.specular.contents = NSColor(white: 0.4, alpha: 1)
        material.isDoubleSided = true
        let holder = SCNNode()
        for child in loaded.rootNode.childNodes {
            child.enumerateHierarchy { n, _ in n.geometry?.materials = [material] }
            holder.addChildNode(child)
        }
        // Centre the model on the origin so the camera orbits around its middle.
        let (lo, hi) = holder.boundingBox
        holder.pivot = SCNMatrix4MakeTranslation((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, (lo.z + hi.z) / 2)
        return SendableNode(value: holder)
    }
}

/// The node is built off the main thread and handed over once, before anything else touches it.
struct SendableNode: @unchecked Sendable {
    let value: SCNNode
}

/// SceneKit view with mouse orbit, zoom and pan.
struct SceneView3D: NSViewRepresentable {
    let scene: SCNScene

    func makeNSView(context: Context) -> SCNView {
        let view = SCNView()
        view.allowsCameraControl = true
        view.autoenablesDefaultLighting = true
        view.antialiasingMode = .multisampling4X
        view.scene = scene
        return view
    }

    func updateNSView(_ view: SCNView, context: Context) {
        if view.scene !== scene { view.scene = scene }
    }
}

/// Large view of the printing file: rotatable mesh when it can be found, otherwise the slicer's picture.
struct ModelWindow: View {
    @EnvironmentObject var store: PrinterStore
    @EnvironmentObject var preview: ModelPreview

    var body: some View {
        if let printer = store.printer(store.focusedPrinterID) ?? store.printers.first {
            ModelContent(printer: printer)
        } else {
            Text("No printer").frame(minWidth: 520, minHeight: 390)
        }
    }
}

struct ModelContent: View {
    @ObservedObject var printer: Printer
    @EnvironmentObject var preview: ModelPreview

    var body: some View {
        VStack(spacing: 0) {
            ZStack {
                Color(white: 0.08)
                if let scene = preview.scene, !preview.showSlicerImage {
                    SceneView3D(scene: scene)
                } else if let thumbnail = printer.thumbnail {
                    Image(nsImage: thumbnail).resizable().interpolation(.high).aspectRatio(contentMode: .fit)
                } else if !preview.loading {
                    Text("No preview available").foregroundStyle(.secondary)
                }
                if preview.loading {
                    ProgressView("Loading model…").padding(12).background(.regularMaterial, in: .rect(cornerRadius: 8))
                }
            }
            .frame(minWidth: 520, minHeight: 390)
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("\(printer.displayName) · \(printer.status.filename)").lineLimit(1).truncationMode(.middle)
                    Spacer()
                    if let file = printer.capturedFile {
                        Button("Sliced file saved") { NSWorkspace.shared.activateFileViewerSelecting([file]) }
                            .buttonStyle(.link)
                            .help("Show the captured copy in Finder")
                    }
                    Text(printer.jobSummary).foregroundStyle(.secondary)
                }
                HStack {
                    if let message = preview.message {
                        Label(message, systemImage: "exclamationmark.triangle").lineLimit(2)
                    } else if let url = preview.sourceURL, !preview.showSlicerImage {
                        Text("3D: \(url.path(percentEncoded: false)) · original model, without supports. Drag to rotate, scroll to zoom.")
                            .lineLimit(2)
                    } else {
                        Text("Slicer preview from the printer")
                    }
                    Spacer()
                    if preview.scene != nil, printer.thumbnail != nil {
                        Button(preview.showSlicerImage ? "Show 3D model" : "Show slicer preview") {
                            preview.showSlicerImage.toggle()
                        }
                    }
                    Button("Choose model…") { preview.chooseFile() }
                }
                .foregroundStyle(.secondary)
            }
            .font(.caption)
            .padding(10)
        }
        .onAppear { preview.locate(forPrintFile: printer.status.filename) }
        .onChange(of: printer.status.filename) { _, name in preview.locate(forPrintFile: name) }
    }
}
