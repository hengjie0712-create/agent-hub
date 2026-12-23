import AppKit
import SwiftUI
import AgentHubCore

/// `--snapshot <file.png> [--tab overview|sessions|usage] [--period today|week|month|all]`
/// Renders the panel offscreen to a PNG, so layout can be checked without screen-recording access.
@MainActor
final class Snapshot {
    private let path: String
    private let tab: String?
    private let period: String?
    private var finished = false

    init(path: String, tab: String?, period: String?) {
        self.path = path
        self.tab = tab
        self.period = period
    }

    func render() {
        Task { @MainActor in
            do {
                try await perform()
                print("wrote \(self.path)")
            } catch {
                print("snapshot failed: \(error)")
                self.finished = true
                exit(1)
            }
            self.finished = true
        }
        while !finished {
            RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.05))
        }
    }

    private func perform() async throws {
        let model = AppModel()
        await model.refreshAll()
        switch tab {
        case "sessions": model.tab = .sessions
        case "usage": model.tab = .usage
        default: break
        }
        // Set directly rather than through the picker, so rendering does not touch the saved choice.
        if let period {
            model.usagePeriod = UsagePeriod.allCases.first { $0.rawValue == period || String(describing: $0) == period }
                ?? model.usagePeriod
        }

        let host = NSHostingView(rootView: RootView(model: model))
        host.frame = NSRect(origin: .zero, size: RootView.panelSize)
        let window = NSWindow(contentRect: host.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .aqua)
        window.contentView = host

        // Give SwiftUI a moment to lay out before asking for the pixels.
        try await Task.sleep(nanoseconds: 1_200_000_000)
        host.layoutSubtreeIfNeeded()
        guard let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds) else {
            throw CocoaError(.fileWriteUnknown)
        }
        host.cacheDisplay(in: host.bounds, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        try png.write(to: URL(fileURLWithPath: path))
    }
}
