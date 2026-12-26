import AppKit
import SwiftUI
import AgentHubCore

/// `--snapshot <file.png> [--tab overview|sessions|usage] [--period today|week|month|all] [--pet-state idle|active|alert|docked] [--pet-skin lens|pupil|eyes]`
/// Renders the panel or Singularity Pet offscreen to a PNG, so layout can be checked without screen-recording access.
@MainActor
final class Snapshot {
    private let path: String
    private let tab: String?
    private let period: String?
    private let petState: String?
    private let petSkin: String?
    private var finished = false

    init(path: String, tab: String?, period: String?, petState: String? = nil, petSkin: String? = nil) {
        self.path = path
        self.tab = tab
        self.period = period
        self.petState = petState
        self.petSkin = petSkin
    }

    func render() {
        Task { @MainActor in
            do {
                if let petState {
                    try await performPetSnapshot(state: petState)
                } else {
                    try await perform()
                }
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

    private func performPetSnapshot(state: String) async throws {
        let model = AppModel()
        let skin = PetSkin(rawValue: petSkin ?? "") ?? .nest

        if state == "companion" {
            let store = CompanionStore(baseURLProvider: { DaemonManager.baseURL }, tokenProvider: { nil })
            store.applySnapshotDemo()
            let host = NSHostingView(
                rootView: PetCompanionView(model: model, store: store, onOpenStudio: {}, onOpenMonitor: {}, onClose: {})
            )
            host.appearance = NSAppearance(named: .darkAqua)
            host.frame = NSRect(origin: .zero, size: PetCompanionView.panelSize)
            let window = NSWindow(contentRect: host.frame, styleMask: [.borderless], backing: .buffered, defer: false)
            window.appearance = NSAppearance(named: .darkAqua)
            window.isOpaque = false
            window.backgroundColor = .clear
            window.contentView = host
            try await Task.sleep(nanoseconds: 600_000_000)
            host.layoutSubtreeIfNeeded()
            guard let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds) else {
                throw CocoaError(.fileWriteUnknown)
            }
            host.cacheDisplay(in: host.bounds, to: bitmap)
            guard let png = bitmap.representation(using: .png, properties: [:]) else {
                throw CocoaError(.fileWriteUnknown)
            }
            try png.write(to: URL(fileURLWithPath: path))
            return
        }

        if state == "insight" {
            model.applyPetSnapshotDemo(state: "idle", skin: skin)
            model.presentPetBubble(PetBubbleItem(
                id: "snapshot-insight",
                kind: .proactiveInsight(
                    insightId: "pi_demo",
                    category: "forgotten_thread",
                    title: "遗忘线头：补齐重试超时测试",
                    body: "3 天前你在 Codex 留下待办「补齐重连指数退避测试」，之后还没收尾。要我后台用便宜模型先整理一版草稿吗？",
                    suggestedPrompt: "补齐重连测试"
                ),
                createdAt: Date(),
                autoHideSeconds: 60
            ))
        } else {
            model.applyPetSnapshotDemo(state: state, skin: skin)
        }

        let hasBubble = (state == "alert" || state == "insight")
        let canvasSize = NSSize(width: hasBubble ? 500 : 220, height: 210)
        let container = PetSnapshotBackdropView(frame: NSRect(origin: .zero, size: canvasSize))

        let petSide: CGFloat = 104
        let petFrame: NSRect
        if state == "docked" {
            petFrame = NSRect(x: canvasSize.width - petSide * 0.44, y: (canvasSize.height - petSide) / 2, width: petSide, height: petSide)
        } else {
            petFrame = NSRect(x: canvasSize.width - petSide - 22, y: (canvasSize.height - petSide) / 2, width: petSide, height: petSide)
        }
        let petView = SingularityPetView(frame: petFrame)
        petView.skin = skin
        petView.baseState = model.petBaseState
        petView.hubConnected = true
        petView.activeAgentIDs = model.activeSatelliteAgentIDs
        petView.installedAgentIDs = ["antigravity", "codex", "claude", "zcode", "workbuddy", "minimax"]
        petView.alertPulseDate = (state == "alert") ? Date() : nil
        petView.unreadInsightCount = (state == "insight") ? 2 : 0
        if state == "docked" {
            petView.dockEdge = .right
            petView.isDockedTucked = true
        }
        petView.appearance = NSAppearance(named: .darkAqua)
        container.addSubview(petView)

        if hasBubble {
            let bubbleHost = NSHostingView(rootView: PetBubbleView(model: model, onOpenPopover: {}, onOpenStudio: {}))
            bubbleHost.appearance = NSAppearance(named: .darkAqua)
            bubbleHost.layoutSubtreeIfNeeded()
            let fit = bubbleHost.fittingSize
            let bH = max(120, min(195, fit.height))
            bubbleHost.frame = NSRect(x: 18, y: (canvasSize.height - bH) / 2, width: PetBubbleView.bubbleWidth, height: bH)
            container.addSubview(bubbleHost)
        }

        let window = NSWindow(contentRect: container.frame, styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .darkAqua)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.contentView = container

        try await Task.sleep(nanoseconds: 500_000_000)
        container.layoutSubtreeIfNeeded()
        petView.needsDisplay = true
        guard let bitmap = container.bitmapImageRepForCachingDisplay(in: container.bounds) else {
            throw CocoaError(.fileWriteUnknown)
        }
        container.cacheDisplay(in: container.bounds, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        try png.write(to: URL(fileURLWithPath: path))
        petView.stopAllTimers()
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

private final class PetSnapshotBackdropView: NSView {
    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let space = CGColorSpaceCreateDeviceRGB()
        let c1 = NSColor(red: 0.05, green: 0.08, blue: 0.14, alpha: 1.0).cgColor
        let c2 = NSColor(red: 0.09, green: 0.13, blue: 0.22, alpha: 1.0).cgColor
        if let grad = CGGradient(colorsSpace: space, colors: [c1, c2] as CFArray, locations: [0, 1]) {
            ctx.drawLinearGradient(grad, start: CGPoint(x: 0, y: bounds.maxY), end: CGPoint(x: bounds.maxX, y: 0), options: [])
        }
    }
}
