import SwiftUI

// `--screenshots <dir>` renders the panel to image files and exits; otherwise this is the menu bar app.
if let i = CommandLine.arguments.firstIndex(of: "--screenshots"), i + 1 < CommandLine.arguments.count {
    let directory = URL(fileURLWithPath: CommandLine.arguments[i + 1], isDirectory: true)
    MainActor.assumeIsolated { Screenshots.run(into: directory) }
} else {
    ElegooMenuBarApp.main()
}
