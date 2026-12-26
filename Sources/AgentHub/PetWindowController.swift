import AppKit
import Combine
import SwiftUI

/// Non-activating transparent floating panel hosting `SingularityPetView`.
final class PetPanel: NSPanel {
    var allowOffscreenDock = false

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect {
        frameRect
    }
}

/// Non-activating frosted panel hosting `PetBubbleView`.
final class BubblePanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

/// Interactive frosted panel hosting `PetCompanionView` (chat, insights, settings).
/// Keeps `canBecomeKey = true` for typing/Chinese IME, while `.nonactivatingPanel` lets
/// hover slide-in avoid stealing focus until the user clicks inside.
final class PetCompanionPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func sendEvent(_ event: NSEvent) {
        if event.type == .leftMouseDown {
            if !NSApp.isActive {
                NSApp.activate(ignoringOtherApps: true)
            }
            if !isKeyWindow {
                makeKeyAndOrderFront(nil)
            }
        }
        super.sendEvent(event)
    }
}

/// Wrapper view tracking hover over the companion drawer even while Agent Hub is inactive.
private final class CompanionHoverContainerView: NSView {
    var onHoverChanged: ((Bool) -> Void)?
    private var trackingArea: NSTrackingArea?

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let trackingArea {
            removeTrackingArea(trackingArea)
        }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        trackingArea = area
    }

    override func mouseEntered(with event: NSEvent) {
        onHoverChanged?(true)
    }

    override func mouseExited(with event: NSEvent) {
        onHoverChanged?(false)
    }
}

/// Owns the floating Singularity Pet panel and its companion frosted speech-bubble panel.
/// Handles drag/snap edge docking, hover pop-out & auto-hide, draggable pinning, multi-display
/// persistence (never uses `NSScreen.main`), right-click menu, and dynamic `NSPopover` anchoring.
@MainActor
final class PetWindowController: NSObject, NSWindowDelegate {
    private static let posUKey = "petPosU"
    private static let posVKey = "petPosV"
    private static let dockThreshold: CGFloat = 36.0
    private static let edgePadding: CGFloat = 8.0
    private static let bubbleGap: CGFloat = 10.0

    private let model: AppModel
    private let companion: CompanionStore
    private let onSingleClick: () -> Void
    private let onDoubleClick: () -> Void
    private let onOpenMonitor: () -> Void
    private let onOpenStudio: () -> Void
    private let onRefresh: () -> Void
    private let onQuit: () -> Void
    private let isPopoverShown: () -> Bool
    private let closePopoverIfOpen: () -> Bool

    private var petPanel: PetPanel?
    private var petView: SingularityPetView?
    private var bubblePanel: BubblePanel?
    private var bubbleHost: NSHostingView<PetBubbleView>?
    private var companionPanel: PetCompanionPanel?
    private var companionHost: NSHostingView<PetCompanionView>?
    private var globalClickMonitor: Any?

    private var cancellables: Set<AnyCancellable> = []
    private var observers: [NSObjectProtocol] = []
    private var dragStartOrigin = NSPoint.zero
    private var isDragging = false
    private var isHovered = false
    private var isCompanionHovered = false
    private var isMenuTracking = false
    private var isDockedTucked = false
    private var lastHandledDockEdge: PetDockEdge
    private var hotzoneWatchTimer: Timer?
    private var lastInHotzoneAt: Date = .distantPast
    private var ignoreHoverUntil: Date = .distantPast
    private var hoverExpandTimer: Timer?
    private var companionCustomOrigin: NSPoint?
    private var suppressCompanionMoveUntil: Date = .distantPast
    private var companionAnimGen: Int = 0
    private var isCompanionHiding = false
    private var openedByHover = false
    private var lastAnchorEdge: NSRectEdge = .minX

    /// Injectable cursor source so `--exercise-pet` can simulate real pointer trajectories.
    var cursorLocationProvider: () -> NSPoint = { NSEvent.mouseLocation }

    // Normalized position within the current screen's visibleFrame (default bottom-right)
    private var normU: CGFloat
    private var normV: CGFloat

    var isVisible: Bool { petPanel?.isVisible ?? false }
    var isBubbleVisible: Bool { bubblePanel?.isVisible ?? false }
    var isCompanionVisible: Bool { companionPanel?.isVisible ?? false }

    init(
        model: AppModel,
        companion: CompanionStore,
        onSingleClick: @escaping () -> Void,
        onDoubleClick: @escaping () -> Void,
        onOpenMonitor: @escaping () -> Void,
        onOpenStudio: @escaping () -> Void,
        onRefresh: @escaping () -> Void,
        onQuit: @escaping () -> Void,
        isPopoverShown: @escaping () -> Bool,
        closePopoverIfOpen: @escaping () -> Bool
    ) {
        self.model = model
        self.companion = companion
        self.onSingleClick = onSingleClick
        self.onDoubleClick = onDoubleClick
        self.onOpenMonitor = onOpenMonitor
        self.onOpenStudio = onOpenStudio
        self.onRefresh = onRefresh
        self.onQuit = onQuit
        self.isPopoverShown = isPopoverShown
        self.closePopoverIfOpen = closePopoverIfOpen

        let defaults = UserDefaults.standard
        if defaults.object(forKey: Self.posUKey) != nil {
            self.normU = CGFloat(defaults.double(forKey: Self.posUKey))
        } else {
            self.normU = 0.985
        }
        if defaults.object(forKey: Self.posVKey) != nil {
            self.normV = CGFloat(defaults.double(forKey: Self.posVKey))
        } else {
            self.normV = 0.08
        }

        self.lastHandledDockEdge = model.petDockEdge

        super.init()
        buildPanels()
        observeState()
        observeSystem()
        syncAll()
    }

    func teardown() {
        hotzoneWatchTimer?.invalidate()
        hotzoneWatchTimer = nil
        hoverExpandTimer?.invalidate()
        hoverExpandTimer = nil
        petView?.stopAllTimers()
        for obs in observers {
            NotificationCenter.default.removeObserver(obs)
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
        }
        if let globalClickMonitor {
            NSEvent.removeMonitor(globalClickMonitor)
            self.globalClickMonitor = nil
        }
        observers.removeAll()
        companionPanel?.orderOut(nil)
        bubblePanel?.orderOut(nil)
        petPanel?.orderOut(nil)
    }

    /// Best-effort fullscreen detection for suppressing non-urgent proactive bubbles during presentations/video.
    func isAnotherAppFullscreen() -> Bool {
        guard let active = NSWorkspace.shared.frontmostApplication,
              active.bundleIdentifier != Bundle.main.bundleIdentifier else { return false }
        let vf = currentScreen()?.frame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            return false
        }
        for win in info {
            guard let pid = win[kCGWindowOwnerPID as String] as? Int32, pid == active.processIdentifier,
                  let layer = win[kCGWindowLayer as String] as? Int, layer == 0,
                  let boundsDict = win[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: boundsDict) else { continue }
            if rect.width >= vf.width - 2 && rect.height >= vf.height - 2 {
                return true
            }
        }
        return false
    }

    func toggleCompanion() {
        if isCompanionVisible && !isCompanionHiding {
            hideCompanion(animated: true, force: true)
        } else {
            showCompanion()
        }
    }

    /// Unified hotzone across the pet, docked screen-edge strip, open companion drawer, bubble,
    /// and the narrow bridge between pet & companion so moving across the gap never drops hover,
    /// while moving 10px away from both immediately leaves the hotzone (preventing mouseExited deadlocks).
    private func isMouseInHotzone() -> Bool {
        let mouse = cursorLocationProvider()
        guard let pFrame = petPanel?.frame else { return false }
        if pFrame.insetBy(dx: -8, dy: -8).contains(mouse) {
            return true
        }
        if model.petDockEdge != .none {
            let scr = screenFor(point: NSPoint(x: pFrame.midX, y: pFrame.midY))
            let mf = petMovementFrame(for: scr)
            let strip: NSRect
            if model.petDockEdge == .right {
                strip = NSRect(x: mf.maxX - 14, y: pFrame.minY - 8, width: 16, height: pFrame.height + 16)
            } else {
                strip = NSRect(x: mf.minX - 2, y: pFrame.minY - 8, width: 16, height: pFrame.height + 16)
            }
            if strip.contains(mouse) {
                return true
            }
        }
        if isCompanionVisible, let cFrame = companionPanel?.frame {
            if cFrame.insetBy(dx: -8, dy: -8).contains(mouse) {
                return true
            }
            // Narrow bridge spanning the gap between pet and companion
            let overlapYMin = max(pFrame.minY, cFrame.minY)
            let overlapYMax = min(pFrame.maxY, cFrame.maxY)
            if overlapYMax > overlapYMin {
                let bx = min(pFrame.maxX, cFrame.maxX) - 2
                let bw = max(0, max(pFrame.minX, cFrame.minX) - min(pFrame.maxX, cFrame.maxX)) + 4
                let bridge = NSRect(x: bx, y: overlapYMin - 4, width: bw, height: overlapYMax - overlapYMin + 8)
                if bridge.contains(mouse) {
                    return true
                }
            }
            let overlapXMin = max(pFrame.minX, cFrame.minX)
            let overlapXMax = min(pFrame.maxX, cFrame.maxX)
            if overlapXMax > overlapXMin {
                let by = min(pFrame.maxY, cFrame.maxY) - 2
                let bh = max(0, max(pFrame.minY, cFrame.minY) - min(pFrame.maxY, cFrame.maxY)) + 4
                let bridge = NSRect(x: overlapXMin - 4, y: by, width: overlapXMax - overlapXMin + 8, height: bh)
                if bridge.contains(mouse) {
                    return true
                }
            }
        }
        if isBubbleVisible, let bFrame = bubblePanel?.frame, bFrame.insetBy(dx: -8, dy: -8).contains(mouse) {
            return true
        }
        return false
    }

    private func shouldAutoHideCompanion() -> Bool {
        isCompanionVisible && !companion.isPinned && (openedByHover || model.petHoverExpandCompanion)
    }

    private func ensureHotzoneWatcher() {
        let needsCompanionWatch = shouldAutoHideCompanion()
        let needsTuckWatch = (model.petDockEdge != .none && !isDockedTucked)
        guard needsCompanionWatch || needsTuckWatch else {
            hotzoneWatchTimer?.invalidate()
            hotzoneWatchTimer = nil
            return
        }
        if hotzoneWatchTimer != nil { return }
        let timer = Timer(timeInterval: 0.15, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.checkHotzoneTick()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        hotzoneWatchTimer = timer
    }

    private func checkHotzoneTick() {
        let now = Date()
        if isMenuTracking || isDragging || NSApp.modalWindow != nil {
            lastInHotzoneAt = now
            return
        }
        if let cPanel = companionPanel, isCompanionVisible, cPanel.isKeyWindow, !companion.composerText.isEmpty {
            lastInHotzoneAt = now
            return
        }
        if isMouseInHotzone() {
            lastInHotzoneAt = now
            return
        }
        isHovered = false
        isCompanionHovered = false
        if isCompanionHiding {
            return
        }
        if now.timeIntervalSince(lastInHotzoneAt) >= 0.65 {
            if shouldAutoHideCompanion() {
                hideCompanion(animated: true)
            } else if model.petDockEdge != .none && !isDockedTucked && !isCompanionVisible && !isBubbleVisible && !isPopoverShown() {
                setDockedTucked(true, animated: true)
            }
            if !shouldAutoHideCompanion() && (model.petDockEdge == .none || isDockedTucked) {
                hotzoneWatchTimer?.invalidate()
                hotzoneWatchTimer = nil
            }
        }
    }

    func showCompanion(activateApp: Bool = true, fromHover: Bool = false) {
        guard let cPanel = companionPanel, let pPanel = petPanel else { return }
        hoverExpandTimer?.invalidate()
        hoverExpandTimer = nil
        companionAnimGen += 1
        isCompanionHiding = false
        openedByHover = fromHover
        lastInHotzoneAt = Date()
        if !model.petEnabled {
            model.setPetEnabled(true)
        }
        let targetPetFrame: NSRect
        if isDockedTucked {
            let untuckedOrigin = resolveOrigin(for: pPanel.frame.size, docked: model.petDockEdge, tucked: false)
            targetPetFrame = NSRect(origin: untuckedOrigin, size: pPanel.frame.size)
            setDockedTucked(false, animated: true)
        } else {
            targetPetFrame = pPanel.frame
        }
        _ = closePopoverIfOpen()
        model.dismissPetBubble()

        // Seed active project path only when empty and not explicitly cleared by the user.
        if companion.selectedProjectPath.isEmpty && !companion.userClearedProject {
            if !companion.activeAntigravityProject.isEmpty {
                companion.selectedProjectPath = companion.activeAntigravityProject
            } else if let ws = model.watchdogTopAlert?.workspace_path, !ws.isEmpty {
                companion.selectedProjectPath = ws
            }
        }

        let alreadyVisible = cPanel.isVisible && cPanel.alphaValue > 0.9
        let cSize = PetCompanionView.panelSize
        cPanel.setContentSize(cSize)
        let targetOrigin: NSPoint
        if let custom = companionCustomOrigin, companion.isPinned {
            targetOrigin = clampPanelOrigin(custom, size: cSize)
        } else {
            targetOrigin = anchoredPanelOrigin(panelSize: cSize, petFrame: targetPetFrame, gap: Self.bubbleGap)
        }

        suppressCompanionMoveUntil = Date().addingTimeInterval(0.45)
        if !alreadyVisible {
            let slideOffset: CGFloat = (model.petDockEdge == .left) ? -18.0 : 18.0
            let startOrigin = NSPoint(x: targetOrigin.x + slideOffset, y: targetOrigin.y)
            cPanel.alphaValue = 0.0
            cPanel.setFrameOrigin(startOrigin)
            if activateApp {
                NSApp.activate(ignoringOtherApps: true)
                cPanel.makeKeyAndOrderFront(nil)
            } else {
                cPanel.orderFrontRegardless()
            }
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.20
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                cPanel.animator().alphaValue = 1.0
                cPanel.animator().setFrame(NSRect(origin: targetOrigin, size: cSize), display: true)
            }
        } else {
            cPanel.alphaValue = 1.0
            cPanel.setFrameOrigin(targetOrigin)
            if activateApp {
                NSApp.activate(ignoringOtherApps: true)
                cPanel.makeKeyAndOrderFront(nil)
            }
        }
        ensureHotzoneWatcher()
        Task { await companion.refreshAll() }
    }

    func hideCompanion(animated: Bool = true, rearmWatcher: Bool = true, force: Bool = false) {
        hoverExpandTimer?.invalidate()
        hoverExpandTimer = nil
        guard let cPanel = companionPanel, cPanel.isVisible else {
            isCompanionHiding = false
            if rearmWatcher {
                lastInHotzoneAt = Date()
                ensureHotzoneWatcher()
            }
            return
        }
        if force {
            ignoreHoverUntil = Date().addingTimeInterval(0.45)
        }
        if animated && isCompanionHiding && !force {
            return
        }
        companionAnimGen += 1
        let myGen = companionAnimGen
        openedByHover = false
        if !animated {
            isCompanionHiding = false
            cPanel.orderOut(nil)
            cPanel.alphaValue = 1.0
            if rearmWatcher {
                lastInHotzoneAt = Date()
                ensureHotzoneWatcher()
            }
            return
        }
        isCompanionHiding = true
        let slideOffset: CGFloat = (model.petDockEdge == .left) ? -14.0 : 14.0
        let exitOrigin = NSPoint(x: cPanel.frame.minX + slideOffset, y: cPanel.frame.minY)
        suppressCompanionMoveUntil = Date().addingTimeInterval(0.35)
        let targetPanel = cPanel
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.18
            ctx.timingFunction = CAMediaTimingFunction(name: .easeIn)
            targetPanel.animator().alphaValue = 0.0
            targetPanel.animator().setFrame(NSRect(origin: exitOrigin, size: targetPanel.frame.size), display: true)
        }, completionHandler: { [weak self] in
            Task { @MainActor in
                guard let self else { return }
                guard self.companionAnimGen == myGen else { return }
                self.isCompanionHiding = false
                if force || (!self.companion.isPinned && !self.isMenuTracking && !self.isMouseInHotzone()) {
                    targetPanel.orderOut(nil)
                    targetPanel.alphaValue = 1.0
                    if rearmWatcher {
                        if self.model.petDockEdge != .none && !self.isDockedTucked && !self.isMouseInHotzone() {
                            self.setDockedTucked(true, animated: true)
                        } else {
                            self.lastInHotzoneAt = Date()
                            self.ensureHotzoneWatcher()
                        }
                    }
                } else {
                    targetPanel.alphaValue = 1.0
                }
            }
        })
    }

    func dockToBottomRightAutoHide() {
        guard let panel = petPanel else { return }
        normU = 0.985
        normV = 0.02
        UserDefaults.standard.set(Double(normU), forKey: Self.posUKey)
        UserDefaults.standard.set(Double(normV), forKey: Self.posVKey)
        companion.isPinned = false
        companionCustomOrigin = nil
        lastHandledDockEdge = .right
        model.setPetDockEdge(.right)
        isHovered = false
        isCompanionHovered = false
        ignoreHoverUntil = Date().addingTimeInterval(0.85)
        hoverExpandTimer?.invalidate()
        hoverExpandTimer = nil
        hotzoneWatchTimer?.invalidate()
        hotzoneWatchTimer = nil
        hideCompanion(animated: false, rearmWatcher: false)
        setDockedTucked(true, animated: true)
        panel.orderFrontRegardless()
    }

    private func clampPanelOrigin(_ origin: NSPoint, size: NSSize) -> NSPoint {
        let vf = screenFor(point: NSPoint(x: origin.x + size.width / 2, y: origin.y + size.height / 2))?.visibleFrame ?? currentVisibleFrame()
        let margin: CGFloat = 8.0
        return NSPoint(
            x: max(vf.minX + margin, min(vf.maxX - size.width - margin, origin.x)).rounded(),
            y: max(vf.minY + margin, min(vf.maxY - size.height - margin, origin.y)).rounded()
        )
    }

    func windowDidMove(_ notification: Notification) {
        guard let moved = notification.object as? NSWindow,
              moved === companionPanel,
              companionPanel?.isVisible == true else { return }
        if Date() < suppressCompanionMoveUntil { return }
        companionCustomOrigin = moved.frame.origin
        if !companion.isPinned {
            companion.isPinned = true
        }
    }

    /// Computes a snug origin for any panel anchored to the floating pet.
    /// Automatically flips above/below the pet near the Dock or screen edges so the panel never drifts away.
    private func anchoredPanelOrigin(panelSize: NSSize, petFrame pf: NSRect, gap: CGFloat) -> NSPoint {
        let vf = screenFor(point: NSPoint(x: pf.midX, y: pf.midY))?.visibleFrame ?? currentVisibleFrame()
        let visPad = max(6.0, (pf.width - model.petSize.visualSize) * 0.42)
        let vis = pf.insetBy(dx: visPad, dy: visPad)
        let margin: CGFloat = 8.0

        let idealMidY = vis.midY - panelSize.height * 0.45
        let clampedSideY = max(vf.minY + margin, min(vf.maxY - panelSize.height - margin, idealMidY))
        let verticalDrift = abs(clampedSideY - idealMidY)

        let leftSpace = vis.minX - vf.minX
        let rightSpace = vf.maxX - vis.maxX
        let sideTooTight = max(leftSpace, rightSpace) < panelSize.width + gap + margin

        if verticalDrift > 24.0 || sideTooTight {
            // Near Dock / top / bottom corners: anchor directly above (or below) the pet constellation.
            let aboveY = max(vf.minY + margin, vis.maxY + gap)
            let rawY: CGFloat
            if aboveY + panelSize.height <= vf.maxY - margin {
                rawY = aboveY
            } else {
                rawY = vis.minY - panelSize.height - gap
            }
            let rawX = (pf.midX >= vf.midX) ? (vis.maxX - panelSize.width + 6.0) : (vis.minX - 6.0)
            return NSPoint(
                x: max(vf.minX + margin, min(vf.maxX - panelSize.width - margin, rawX)).rounded(),
                y: max(vf.minY + margin, min(vf.maxY - panelSize.height - margin, rawY)).rounded()
            )
        }

        // Normal side anchoring: keep the panel snug beside the pet's visible edge.
        let showOnLeft = pf.midX >= vf.midX
        let rawX = showOnLeft ? (vis.minX - panelSize.width - gap) : (vis.maxX + gap)
        return NSPoint(
            x: max(vf.minX + margin, min(vf.maxX - panelSize.width - margin, rawX)).rounded(),
            y: clampedSideY.rounded()
        )
    }

    private func syncAttachedPanels(forPetFrame petFrame: NSRect, animated: Bool) {
        if bubblePanel?.isVisible == true {
            layoutBubblePanel(forPetFrame: petFrame, animated: animated)
        }
        if companionPanel?.isVisible == true {
            layoutCompanionPanel(forPetFrame: petFrame, animated: animated)
        }
    }

    private func layoutCompanionPanel(forPetFrame petFrame: NSRect? = nil, animated: Bool = false) {
        guard let cPanel = companionPanel, let pPanel = petPanel else { return }
        let cSize = PetCompanionView.panelSize
        cPanel.setContentSize(cSize)
        if let custom = companionCustomOrigin, companion.isPinned {
            let clamped = clampPanelOrigin(custom, size: cSize)
            suppressCompanionMoveUntil = Date().addingTimeInterval(0.35)
            cPanel.setFrameOrigin(clamped)
            return
        }
        let target = anchoredPanelOrigin(panelSize: cSize, petFrame: petFrame ?? pPanel.frame, gap: Self.bubbleGap)
        suppressCompanionMoveUntil = Date().addingTimeInterval(0.35)
        if animated {
            cPanel.animator().setFrame(NSRect(origin: target, size: cSize), display: true)
        } else {
            cPanel.setFrameOrigin(target)
        }
    }

    func toggleDockPeek() {
        guard let panel = petPanel else { return }
        if model.petDockEdge == .none {
            // Dock to nearest horizontal edge and tuck immediately
            let vf = screenFor(point: NSPoint(x: panel.frame.midX, y: panel.frame.midY))?.visibleFrame ?? currentVisibleFrame()
            let edge: PetDockEdge = panel.frame.midX < vf.midX ? .left : .right
            lastHandledDockEdge = edge
            model.setPetDockEdge(edge)
            if isCompanionVisible && !companion.isPinned {
                hideCompanion(animated: false, rearmWatcher: false)
            }
            isHovered = false
            isCompanionHovered = false
            ignoreHoverUntil = Date().addingTimeInterval(0.85)
            hoverExpandTimer?.invalidate()
            hoverExpandTimer = nil
            hotzoneWatchTimer?.invalidate()
            hotzoneWatchTimer = nil
            setDockedTucked(true, animated: true)
        } else {
            lastHandledDockEdge = .none
            model.setPetDockEdge(.none)
            moveToUndockedOnscreen(animated: true)
        }
    }

    private func moveToUndockedOnscreen(animated: Bool) {
        guard let panel = petPanel else { return }
        isDockedTucked = false
        petView?.isDockedTucked = false
        panel.allowOffscreenDock = false
        hotzoneWatchTimer?.invalidate()
        hotzoneWatchTimer = nil
        let rawTarget = resolveOrigin(for: panel.frame.size, docked: .none, tucked: false)
        let target = clampOrigin(rawTarget, size: panel.frame.size)
        let targetFrame = NSRect(origin: target, size: panel.frame.size)
        persistNormalizedCoords(forOrigin: target, size: panel.frame.size)
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.24
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(targetFrame, display: true)
                syncAttachedPanels(forPetFrame: targetFrame, animated: true)
            }
        } else {
            panel.setFrameOrigin(target)
            syncAttachedPanels(forPetFrame: targetFrame, animated: false)
        }
    }

    func popoverAnchor() -> (view: NSView, rect: NSRect, edge: NSRectEdge)? {
        guard let panel = petPanel, let view = petView, panel.isVisible else { return nil }
        if isDockedTucked {
            setDockedTucked(false, animated: false)
        }
        let vf = currentVisibleFrame()
        let pf = panel.frame
        let popSize = RootView.panelSize
        let leftSpace = pf.minX - vf.minX
        let rightSpace = vf.maxX - pf.maxX
        let hysteresis: CGFloat = 24.0

        let edge: NSRectEdge
        if lastAnchorEdge == .minX {
            if leftSpace >= popSize.width + 12 - hysteresis {
                edge = .minX
            } else if rightSpace >= popSize.width + 12 {
                edge = .maxX
            } else {
                edge = (pf.midY > vf.midY) ? .minY : .maxY
            }
        } else {
            if rightSpace >= popSize.width + 12 - hysteresis {
                edge = .maxX
            } else if leftSpace >= popSize.width + 12 {
                edge = .minX
            } else {
                edge = (pf.midY > vf.midY) ? .minY : .maxY
            }
        }
        lastAnchorEdge = edge

        let coreSide = max(36.0, model.petSize.visualSize * 0.62)
        let rect = NSRect(
            x: view.bounds.midX - coreSide / 2,
            y: view.bounds.midY - coreSide / 2,
            width: coreSide,
            height: coreSide
        )
        return (view, rect, edge)
    }

    func popoverDidClose() {
        lastInHotzoneAt = Date()
        ensureHotzoneWatcher()
    }

    // MARK: - Panel Setup

    private func buildPanels() {
        let side = model.petSize.panelSize
        let initialFrame = NSRect(x: 0, y: 0, width: side, height: side)
        let panel = PetPanel(
            contentRect: initialFrame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.isFloatingPanel = true
        panel.becomesKeyOnlyIfNeeded = true
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.animationBehavior = .none
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.isMovableByWindowBackground = false

        let view = SingularityPetView(frame: NSRect(origin: .zero, size: initialFrame.size))
        view.autoresizingMask = [.width, .height]
        view.onSingleClick = { [weak self] in self?.onSingleClick() }
        view.onDoubleClick = { [weak self] in self?.onDoubleClick() }
        view.onRightClick = { [weak self] event in self?.showContextMenu(event: event) }
        view.onDragBegan = { [weak self] in self?.handleDragBegan() }
        view.onDragMoved = { [weak self] dx, dy in self?.handleDragMoved(dx: dx, dy: dy) }
        view.onDragEnded = { [weak self] in self?.handleDragEnded() }
        view.onHoverChanged = { [weak self] hovering in self?.handleHoverChanged(hovering) }
        view.onClosePopoverIfOpen = { [weak self] in self?.closePopoverIfOpen() ?? false }

        panel.contentView = view
        self.petPanel = panel
        self.petView = view

        // Place initial frame before ordering front
        let origin = resolveOrigin(for: initialFrame.size, docked: model.petDockEdge, tucked: model.petDockEdge != .none)
        panel.allowOffscreenDock = (model.petDockEdge != .none)
        panel.setFrameOrigin(origin)
        isDockedTucked = (model.petDockEdge != .none)

        // Companion frosted bubble panel
        let bPanel = BubblePanel(
            contentRect: NSRect(x: 0, y: 0, width: PetBubbleView.bubbleWidth, height: 140),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        bPanel.isFloatingPanel = true
        bPanel.becomesKeyOnlyIfNeeded = true
        bPanel.hidesOnDeactivate = false
        bPanel.isReleasedWhenClosed = false
        bPanel.isOpaque = false
        bPanel.backgroundColor = .clear
        bPanel.hasShadow = true
        bPanel.animationBehavior = .utilityWindow
        bPanel.level = .floating
        bPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]

        let rootBubble = PetBubbleView(
            model: model,
            onOpenPopover: { [weak self] in self?.onOpenMonitor() },
            onOpenStudio: { [weak self] in self?.onOpenStudio() },
            onOpenCompanion: { [weak self] in self?.showCompanion() },
            onInsightAction: { [weak self] id, action in
                guard let self else { return }
                Task { await self.companion.actOnInsight(id: id, action: action) }
            }
        )
        let host = NSHostingView(rootView: rootBubble)
        host.frame = NSRect(origin: .zero, size: bPanel.frame.size)
        bPanel.contentView = host
        self.bubblePanel = bPanel
        self.bubbleHost = host

        // Interactive Companion Drawer panel (non-activating for hover peek, activates on click for typing/IME)
        let cPanel = PetCompanionPanel(
            contentRect: NSRect(origin: .zero, size: PetCompanionView.panelSize),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        cPanel.isFloatingPanel = true
        cPanel.hidesOnDeactivate = false
        cPanel.isReleasedWhenClosed = false
        cPanel.isMovableByWindowBackground = true
        cPanel.isOpaque = false
        cPanel.backgroundColor = .clear
        cPanel.hasShadow = true
        cPanel.level = .floating
        cPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        cPanel.delegate = self

        let rootCompanion = PetCompanionView(
            model: model,
            store: companion,
            onOpenStudio: { [weak self] in
                self?.hideCompanion(animated: false, force: true)
                self?.onOpenStudio()
            },
            onOpenMonitor: { [weak self] in
                self?.hideCompanion(animated: false, force: true)
                self?.onOpenMonitor()
            },
            onClose: { [weak self] in self?.hideCompanion(animated: true, force: true) },
            onDockBottomRight: { [weak self] in self?.dockToBottomRightAutoHide() }
        )
        let cHost = NSHostingView(rootView: rootCompanion)
        cHost.frame = NSRect(origin: .zero, size: PetCompanionView.panelSize)
        cHost.autoresizingMask = [.width, .height]
        let hoverContainer = CompanionHoverContainerView(frame: NSRect(origin: .zero, size: PetCompanionView.panelSize))
        hoverContainer.autoresizingMask = [.width, .height]
        hoverContainer.addSubview(cHost)
        hoverContainer.onHoverChanged = { [weak self] hovering in
            self?.handleCompanionHoverChanged(hovering)
        }
        cPanel.contentView = hoverContainer
        self.companionPanel = cPanel
        self.companionHost = cHost

        // Auto-dismiss unpinned companion when clicking outside both companion and pet hotzones.
        globalClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            Task { @MainActor in
                guard let self, self.isCompanionVisible, !self.companion.isPinned else { return }
                if self.isMenuTracking || NSApp.modalWindow != nil { return }
                if !self.isMouseInHotzone() {
                    self.hideCompanion(animated: true)
                }
            }
        }
    }

    // MARK: - Observation

    private func observeState() {
        model.$petEnabled
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.syncVisibility() }
            .store(in: &cancellables)

        model.$petSkin
            .receive(on: RunLoop.main)
            .sink { [weak self] skin in self?.petView?.skin = skin }
            .store(in: &cancellables)

        model.$petSize
            .receive(on: RunLoop.main)
            .sink { [weak self] size in self?.applySize(size) }
            .store(in: &cancellables)

        model.$petDockEdge
            .dropFirst()
            .receive(on: RunLoop.main)
            .sink { [weak self] edge in
                guard let self else { return }
                self.petView?.dockEdge = edge
                self.petPanel?.allowOffscreenDock = (edge != .none)
                guard edge != self.lastHandledDockEdge else { return }
                self.lastHandledDockEdge = edge
                guard !self.isDragging else { return }
                if edge == .none {
                    self.moveToUndockedOnscreen(animated: true)
                } else {
                    self.setDockedTucked(false, animated: true)
                    self.lastInHotzoneAt = Date()
                    self.ensureHotzoneWatcher()
                }
            }
            .store(in: &cancellables)

        model.$petAlertPulseDate
            .receive(on: RunLoop.main)
            .sink { [weak self] pulseDate in
                guard let self else { return }
                self.petView?.alertPulseDate = pulseDate
                if pulseDate != nil && self.isDockedTucked {
                    self.setDockedTucked(false, animated: true)
                    self.lastInHotzoneAt = Date()
                    self.ensureHotzoneWatcher()
                }
            }
            .store(in: &cancellables)

        Publishers.CombineLatest4(
            model.$hubConnected,
            model.$activeRunsCount,
            model.$watchdogRedCount,
            model.$watchdogYellowCount
        )
        .receive(on: RunLoop.main)
        .sink { [weak self] _, _, _, _ in self?.syncPetVisualState() }
        .store(in: &cancellables)

        model.$hubAgents
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.syncPetVisualState() }
            .store(in: &cancellables)

        model.$watchdogNotifyYellow
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.syncPetVisualState() }
            .store(in: &cancellables)

        model.$petBubble
            .receive(on: RunLoop.main)
            .sink { [weak self] item in self?.syncBubble(item) }
            .store(in: &cancellables)

        model.$petBubbleToast
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in
                guard let self, self.model.petBubble != nil else { return }
                DispatchQueue.main.async { [weak self] in
                    self?.layoutBubblePanel()
                }
            }
            .store(in: &cancellables)

        companion.$unreadInsightCount
            .receive(on: RunLoop.main)
            .sink { [weak self] count in
                self?.petView?.unreadInsightCount = count
            }
            .store(in: &cancellables)

        companion.$isPinned
            .dropFirst()
            .receive(on: RunLoop.main)
            .sink { [weak self] pinned in
                guard let self else { return }
                if pinned {
                    self.hotzoneWatchTimer?.invalidate()
                    self.hotzoneWatchTimer = nil
                } else {
                    self.companionCustomOrigin = nil
                    if self.isCompanionVisible {
                        self.layoutCompanionPanel(forPetFrame: self.petPanel?.frame, animated: true)
                        self.lastInHotzoneAt = Date()
                        self.ensureHotzoneWatcher()
                    }
                }
            }
            .store(in: &cancellables)
    }

    private func observeSystem() {
        let nc = NotificationCenter.default
        observers.append(nc.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.repositionForScreenChange() }
        })
        observers.append(nc.addObserver(forName: NSMenu.didBeginTrackingNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.isMenuTracking = true
                self.hoverExpandTimer?.invalidate()
                self.hoverExpandTimer = nil
            }
        })
        observers.append(nc.addObserver(forName: NSMenu.didEndTrackingNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.isMenuTracking = false
                if !self.isMouseInHotzone() {
                    self.isHovered = false
                    self.isCompanionHovered = false
                }
                self.lastInHotzoneAt = Date()
                self.ensureHotzoneWatcher()
            }
        })
        let wnc = NSWorkspace.shared.notificationCenter
        observers.append(wnc.addObserver(forName: NSWorkspace.screensDidSleepNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.petView?.screensAsleep = true }
        })
        observers.append(wnc.addObserver(forName: NSWorkspace.screensDidWakeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.petView?.screensAsleep = false }
        })
    }

    private func syncAll() {
        petView?.skin = model.petSkin
        petView?.dockEdge = model.petDockEdge
        petView?.isDockedTucked = isDockedTucked
        syncPetVisualState()
        syncVisibility()
        syncBubble(model.petBubble)
    }

    private func syncPetVisualState() {
        guard let petView else { return }
        petView.hubConnected = model.hubConnected
        petView.baseState = model.petBaseState
        petView.activeAgentIDs = model.activeSatelliteAgentIDs
        petView.cooldownAgentIDs = model.cooldownSatelliteAgentIDs
        petView.installedAgentIDs = model.installedSatelliteAgentIDs
    }

    private func syncVisibility() {
        guard let panel = petPanel else { return }
        if model.petEnabled {
            if !panel.isVisible {
                panel.orderFrontRegardless()
            }
        } else {
            panel.orderOut(nil)
            bubblePanel?.orderOut(nil)
        }
    }

    private func applySize(_ size: PetSizePreset) {
        guard let panel = petPanel else { return }
        let side = size.panelSize
        let oldCenter = NSPoint(x: panel.frame.midX, y: panel.frame.midY)
        panel.setContentSize(NSSize(width: side, height: side))
        if model.petDockEdge == .none {
            let newOrigin = NSPoint(x: oldCenter.x - side / 2, y: oldCenter.y - side / 2)
            panel.setFrameOrigin(clampOrigin(newOrigin, size: NSSize(width: side, height: side)))
        } else {
            let origin = resolveOrigin(for: NSSize(width: side, height: side), docked: model.petDockEdge, tucked: isDockedTucked)
            panel.setFrameOrigin(origin)
        }
        petView?.needsDisplay = true
        syncAttachedPanels(forPetFrame: panel.frame, animated: false)
    }

    // MARK: - Screen & Docking Geometry (NEVER uses NSScreen.main)

    private func currentScreen() -> NSScreen? {
        if let s = petPanel?.screen { return s }
        if let pf = petPanel?.frame {
            let center = NSPoint(x: pf.midX, y: pf.midY)
            if let hit = NSScreen.screens.first(where: { $0.frame.contains(center) }) {
                return hit
            }
        }
        return NSScreen.screens.first
    }

    private func currentVisibleFrame() -> NSRect {
        currentScreen()?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
    }

    /// Physical screen bounds down to the very bottom (beside the macOS Dock),
    /// while keeping the top edge cleanly below the menu bar.
    private func petMovementFrame(for screen: NSScreen?) -> NSRect {
        let full = screen?.frame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let vis = screen?.visibleFrame ?? full
        return NSRect(x: full.minX, y: full.minY, width: full.width, height: max(1, vis.maxY - full.minY))
    }

    /// Vertical resting/drag limits for the pet panel, compensating for transparent halo padding
    /// so the visible pet figure can sit right down on the bottom edge of the screen.
    private func petVerticalBounds(for size: NSSize, screen: NSScreen?) -> (minY: CGFloat, maxY: CGFloat) {
        let mf = petMovementFrame(for: screen)
        let visPad = max(0, (size.height - model.petSize.visualSize) * 0.5)
        let minY = mf.minY - max(0, visPad - 4.0)
        let maxY = mf.maxY - size.height + max(0, visPad - Self.edgePadding)
        return (minY, max(minY, maxY))
    }

    private func resolveOrigin(for size: NSSize, docked: PetDockEdge, tucked: Bool) -> NSPoint {
        let scr = currentScreen()
        let mf = petMovementFrame(for: scr)
        let (minY, maxY) = petVerticalBounds(for: size, screen: scr)
        let availH = max(1, maxY - minY)
        let y = minY + max(0, min(1, normV)) * availH

        switch docked {
        case .left:
            let x = tucked ? (mf.minX - size.width * 0.58) : mf.minX
            return NSPoint(x: x.rounded(), y: y.rounded())
        case .right:
            let x = tucked ? (mf.maxX - size.width * 0.42) : (mf.maxX - size.width)
            return NSPoint(x: x.rounded(), y: y.rounded())
        case .none:
            let availW = max(1, mf.width - size.width - Self.edgePadding * 2)
            let x = mf.minX + Self.edgePadding + max(0, min(1, normU)) * availW
            return NSPoint(x: x.rounded(), y: y.rounded())
        }
    }

    private func clampOrigin(_ origin: NSPoint, size: NSSize) -> NSPoint {
        let scr = screenFor(point: NSPoint(x: origin.x + size.width / 2, y: origin.y + size.height / 2))
        let mf = petMovementFrame(for: scr)
        let (minY, maxY) = petVerticalBounds(for: size, screen: scr)
        let minX = mf.minX + Self.edgePadding
        let maxX = mf.maxX - size.width - Self.edgePadding
        return NSPoint(
            x: max(minX, min(maxX, origin.x)).rounded(),
            y: max(minY, min(maxY, origin.y)).rounded()
        )
    }

    private func screenFor(point: NSPoint) -> NSScreen? {
        NSScreen.screens.first(where: { $0.frame.contains(point) }) ?? currentScreen()
    }

    private func persistNormalizedCoords() {
        guard let panel = petPanel else { return }
        persistNormalizedCoords(forOrigin: panel.frame.origin, size: panel.frame.size)
    }

    private func persistNormalizedCoords(forOrigin origin: NSPoint, size: NSSize) {
        let scr = screenFor(point: NSPoint(x: origin.x + size.width / 2, y: origin.y + size.height / 2))
        let mf = petMovementFrame(for: scr)
        let (minY, maxY) = petVerticalBounds(for: size, screen: scr)
        let availW = max(1, mf.width - size.width - Self.edgePadding * 2)
        let availH = max(1, maxY - minY)
        normU = max(0, min(1, (origin.x - (mf.minX + Self.edgePadding)) / availW))
        normV = max(0, min(1, (origin.y - minY) / availH))
        UserDefaults.standard.set(Double(normU), forKey: Self.posUKey)
        UserDefaults.standard.set(Double(normV), forKey: Self.posVKey)
    }

    private func clampAndPersistCurrentOrigin(animated: Bool) {
        guard let panel = petPanel else { return }
        let target = clampOrigin(panel.frame.origin, size: panel.frame.size)
        let targetFrame = NSRect(origin: target, size: panel.frame.size)
        persistNormalizedCoords(forOrigin: target, size: panel.frame.size)
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.22
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(targetFrame, display: true)
                syncAttachedPanels(forPetFrame: targetFrame, animated: true)
            }
        } else {
            panel.setFrameOrigin(target)
            syncAttachedPanels(forPetFrame: targetFrame, animated: false)
        }
    }

    private func repositionForScreenChange() {
        guard let panel = petPanel else { return }
        let origin = resolveOrigin(for: panel.frame.size, docked: model.petDockEdge, tucked: isDockedTucked)
        panel.setFrameOrigin(origin)
        syncAttachedPanels(forPetFrame: NSRect(origin: origin, size: panel.frame.size), animated: false)
    }

    private func setDockedTucked(_ tucked: Bool, animated: Bool) {
        guard let panel = petPanel else { return }
        isDockedTucked = tucked
        petView?.isDockedTucked = tucked
        panel.allowOffscreenDock = (model.petDockEdge != .none)
        let origin = resolveOrigin(for: panel.frame.size, docked: model.petDockEdge, tucked: tucked)
        let targetFrame = NSRect(origin: origin, size: panel.frame.size)
        if animated {
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.24
                ctx.timingFunction = CAMediaTimingFunction(name: .easeOut)
                panel.animator().setFrame(targetFrame, display: true)
                syncAttachedPanels(forPetFrame: targetFrame, animated: true)
            }
        } else {
            panel.setFrameOrigin(origin)
            syncAttachedPanels(forPetFrame: targetFrame, animated: false)
        }
    }

    // MARK: - Drag & Hover Callbacks

    private func handleDragBegan() {
        guard let panel = petPanel else { return }
        isDragging = true
        hotzoneWatchTimer?.invalidate()
        hotzoneWatchTimer = nil
        hoverExpandTimer?.invalidate()
        hoverExpandTimer = nil
        dragStartOrigin = panel.frame.origin
        panel.allowOffscreenDock = false
    }

    private func handleDragMoved(dx: CGFloat, dy: CGFloat) {
        guard let panel = petPanel else { return }
        panel.allowOffscreenDock = false
        let scr = screenFor(point: NSPoint(x: dragStartOrigin.x + panel.frame.width / 2, y: dragStartOrigin.y + panel.frame.height / 2))
        let (minY, maxY) = petVerticalBounds(for: panel.frame.size, screen: scr)
        let rawY = dragStartOrigin.y + dy
        let clampedY = max(minY, min(maxY, rawY))
        let newOrigin = NSPoint(x: (dragStartOrigin.x + dx).rounded(), y: clampedY.rounded())
        panel.setFrameOrigin(newOrigin)
        syncAttachedPanels(forPetFrame: NSRect(origin: newOrigin, size: panel.frame.size), animated: false)
    }

    private func handleDragEnded() {
        guard let panel = petPanel else { return }
        isDragging = false
        companionCustomOrigin = nil
        let scr = screenFor(point: NSPoint(x: panel.frame.midX, y: panel.frame.midY))
        let mf = petMovementFrame(for: scr)

        // Snap into edge dock if released within 36pt of left or right screen edge.
        if panel.frame.minX - mf.minX <= Self.dockThreshold {
            persistNormalizedCoords()
            lastHandledDockEdge = .left
            model.setPetDockEdge(.left)
            setDockedTucked(false, animated: true)
            lastInHotzoneAt = Date()
            ensureHotzoneWatcher()
        } else if mf.maxX - panel.frame.maxX <= Self.dockThreshold {
            persistNormalizedCoords()
            lastHandledDockEdge = .right
            model.setPetDockEdge(.right)
            setDockedTucked(false, animated: true)
            lastInHotzoneAt = Date()
            ensureHotzoneWatcher()
        } else {
            lastHandledDockEdge = .none
            model.setPetDockEdge(.none)
            isDockedTucked = false
            petView?.isDockedTucked = false
            clampAndPersistCurrentOrigin(animated: true)
        }
    }

    private func handleHoverChanged(_ hovering: Bool) {
        if hovering {
            guard Date() >= ignoreHoverUntil else { return }
            isHovered = true
            lastInHotzoneAt = Date()
            if model.petDockEdge != .none && isDockedTucked {
                setDockedTucked(false, animated: true)
            }
            if model.petHoverExpandCompanion && !isCompanionVisible && !isDragging && !isBubbleVisible && !isPopoverShown() {
                hoverExpandTimer?.invalidate()
                let timer = Timer(timeInterval: 0.24, repeats: false) { [weak self] _ in
                    Task { @MainActor in
                        guard let self, self.isMouseInHotzone(), !self.isDragging, !self.isCompanionVisible, !self.isBubbleVisible, !self.isPopoverShown() else { return }
                        self.showCompanion(activateApp: false, fromHover: true)
                    }
                }
                RunLoop.main.add(timer, forMode: .common)
                hoverExpandTimer = timer
            }
            ensureHotzoneWatcher()
        } else {
            isHovered = false
            if !isMouseInHotzone() {
                hoverExpandTimer?.invalidate()
                hoverExpandTimer = nil
                lastInHotzoneAt = Date()
            }
            ensureHotzoneWatcher()
        }
    }

    private func handleCompanionHoverChanged(_ hovering: Bool) {
        isCompanionHovered = hovering
        if hovering {
            lastInHotzoneAt = Date()
        }
        ensureHotzoneWatcher()
    }

    // MARK: - Companion Bubble Panel

    private func syncBubble(_ item: PetBubbleItem?) {
        guard let bPanel = bubblePanel, let pPanel = petPanel else { return }
        guard model.petEnabled, item != nil, !isPopoverShown() else {
            bPanel.orderOut(nil)
            lastInHotzoneAt = Date()
            ensureHotzoneWatcher()
            return
        }
        let targetPetFrame: NSRect
        if isDockedTucked {
            let untuckedOrigin = resolveOrigin(for: pPanel.frame.size, docked: model.petDockEdge, tucked: false)
            targetPetFrame = NSRect(origin: untuckedOrigin, size: pPanel.frame.size)
            setDockedTucked(false, animated: true)
        } else {
            targetPetFrame = pPanel.frame
        }
        layoutBubblePanel(forPetFrame: targetPetFrame, animated: false)
        if !bPanel.isVisible {
            bPanel.orderFrontRegardless()
        }
    }

    private func layoutBubblePanel(forPetFrame petFrame: NSRect? = nil, animated: Bool = false) {
        guard let pPanel = petPanel, let bPanel = bubblePanel, let host = bubbleHost else { return }
        host.layoutSubtreeIfNeeded()
        let fit = host.fittingSize
        let bSize = NSSize(width: PetBubbleView.bubbleWidth, height: max(96, min(320, fit.height)))
        bPanel.setContentSize(bSize)
        let target = anchoredPanelOrigin(panelSize: bSize, petFrame: petFrame ?? pPanel.frame, gap: Self.bubbleGap)
        if animated {
            bPanel.animator().setFrame(NSRect(origin: target, size: bSize), display: true)
        } else {
            bPanel.setFrameOrigin(target)
        }
    }

    // MARK: - Right-Click Context Menu

    private func showContextMenu(event: NSEvent) {
        guard let view = petView else { return }
        let menu = NSMenu()

        // Status summary header
        var summary = "Agent Hub"
        if model.hubConnected {
            summary += " · CLI 就绪 \(model.readyExternalCount)"
            if model.activeRunsCount > 0 { summary += " · 运行 \(model.activeRunsCount)" }
            if model.watchdogRedCount > 0 { summary += " · 红灯 \(model.watchdogRedCount)" }
        } else {
            summary += " · 后台连接中"
        }
        let headerItem = NSMenuItem(title: summary, action: nil, keyEquivalent: "")
        headerItem.isEnabled = false
        menu.addItem(headerItem)
        menu.addItem(.separator())

        let compItem = NSMenuItem(title: "打开桌宠对话浮窗", action: #selector(menuOpenCompanion), keyEquivalent: "")
        compItem.target = self
        menu.addItem(compItem)

        let popItem = NSMenuItem(title: "打开监控浮层（总览/会话/用量）", action: #selector(menuOpenMonitor), keyEquivalent: "")
        popItem.target = self
        menu.addItem(popItem)

        let studioItem = NSMenuItem(title: "打开工作台窗口", action: #selector(menuOpenStudio), keyEquivalent: "")
        studioItem.target = self
        menu.addItem(studioItem)

        let reflectItem = NSMenuItem(title: "立即主动复盘一次", action: #selector(menuReflectNow), keyEquivalent: "")
        reflectItem.target = self
        menu.addItem(reflectItem)

        let diagItem = NSMenuItem(title: "导出脱敏诊断日志", action: #selector(menuExportDiagnostics), keyEquivalent: "")
        diagItem.target = self
        menu.addItem(diagItem)

        let refreshItem = NSMenuItem(title: "刷新状态", action: #selector(menuRefresh), keyEquivalent: "")
        refreshItem.target = self
        menu.addItem(refreshItem)

        // Contextual alert quick actions
        if let alert = model.watchdogTopAlert,
           alert.alert_level == "red" || (alert.alert_level == "yellow" && model.watchdogNotifyYellow) {
            menu.addItem(.separator())
            let handoffItem = NSMenuItem(title: "一键交接：\(alert.project_name ?? "Antigravity")", action: #selector(menuHandoffTopAlert), keyEquivalent: "")
            handoffItem.target = self
            menu.addItem(handoffItem)

            let muteItem = NSMenuItem(title: "静默当前预警 2 小时", action: #selector(menuMuteTopAlert), keyEquivalent: "")
            muteItem.target = self
            menu.addItem(muteItem)
        }

        menu.addItem(.separator())

        // Skin submenu
        let skinMenu = NSMenu()
        for skin in PetSkin.allCases {
            let item = NSMenuItem(title: skin.label, action: #selector(menuSelectSkin(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = skin.rawValue
            item.state = (model.petSkin == skin) ? .on : .off
            skinMenu.addItem(item)
        }
        let skinRoot = NSMenuItem(title: "桌宠外观", action: nil, keyEquivalent: "")
        skinRoot.submenu = skinMenu
        menu.addItem(skinRoot)

        // Size submenu
        let sizeMenu = NSMenu()
        for size in PetSizePreset.allCases {
            let item = NSMenuItem(title: size.label, action: #selector(menuSelectSize(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = size.rawValue
            item.state = (model.petSize == size) ? .on : .off
            sizeMenu.addItem(item)
        }
        let sizeRoot = NSMenuItem(title: "精灵尺寸", action: nil, keyEquivalent: "")
        sizeRoot.submenu = sizeMenu
        menu.addItem(sizeRoot)

        // Notification channel submenu
        let chMenu = NSMenu()
        for ch in PetNotificationChannel.allCases {
            let item = NSMenuItem(title: ch.label, action: #selector(menuSelectChannel(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = ch.rawValue
            item.state = (model.petNotificationChannel == ch) ? .on : .off
            chMenu.addItem(item)
        }
        let chRoot = NSMenuItem(title: "提醒通道", action: nil, keyEquivalent: "")
        chRoot.submenu = chMenu
        menu.addItem(chRoot)

        // Dock & Auto-Hide controls
        let states = debugCheckStates()
        let dockBRItem = NSMenuItem(title: "贴右下角自动隐藏", action: #selector(menuDockBottomRight), keyEquivalent: "")
        dockBRItem.target = self
        dockBRItem.state = states.dockBottomRightOn ? .on : .off
        menu.addItem(dockBRItem)

        let hoverExpItem = NSMenuItem(title: "鼠标靠近自动展开浮窗", action: #selector(menuToggleHoverExpand), keyEquivalent: "")
        hoverExpItem.target = self
        hoverExpItem.state = states.hoverExpandOn ? .on : .off
        menu.addItem(hoverExpItem)

        let pinItem = NSMenuItem(title: companion.isPinned ? "取消固定浮窗" : "固定当前浮窗", action: #selector(menuTogglePinCompanion), keyEquivalent: "")
        pinItem.target = self
        pinItem.state = states.pinOn ? .on : .off
        menu.addItem(pinItem)

        let dockTitle = model.petDockEdge == .none ? "贴边半隐藏 (⌥⇧Space)" : "取消贴边 (⌥⇧Space)"
        let dockItem = NSMenuItem(title: dockTitle, action: #selector(menuToggleDock), keyEquivalent: "")
        dockItem.target = self
        dockItem.state = states.dockOn ? .on : .off
        menu.addItem(dockItem)

        // Snooze toggle
        if model.isPetBubbleSnoozed {
            let resumeItem = NSMenuItem(title: "恢复气泡提醒", action: #selector(menuResumeBubbles), keyEquivalent: "")
            resumeItem.target = self
            menu.addItem(resumeItem)
        } else {
            let snoozeItem = NSMenuItem(title: "暂停气泡提醒 30 分钟", action: #selector(menuSnoozeBubbles), keyEquivalent: "")
            snoozeItem.target = self
            menu.addItem(snoozeItem)
        }

        menu.addItem(.separator())

        let hideItem = NSMenuItem(title: "隐藏桌面精灵", action: #selector(menuHidePet), keyEquivalent: "")
        hideItem.target = self
        menu.addItem(hideItem)

        let quitItem = NSMenuItem(title: "退出 Agent Hub", action: #selector(menuQuit), keyEquivalent: "")
        quitItem.target = self
        menu.addItem(quitItem)

        NSMenu.popUpContextMenu(menu, with: event, for: view)
    }

    @objc private func menuOpenCompanion() { showCompanion() }
    @objc private func menuOpenMonitor() { onOpenMonitor() }
    @objc private func menuOpenStudio() { onOpenStudio() }
    @objc private func menuRefresh() { onRefresh() }
    @objc private func menuReflectNow() {
        showCompanion()
        companion.activeTab = .insights
        companion.insightSubTab = 0
        Task { await companion.runReflectionNow() }
    }
    @objc private func menuExportDiagnostics() {
        Task { _ = await companion.exportDiagnostics() }
    }
    @objc private func menuDockBottomRight() { dockToBottomRightAutoHide() }
    @objc private func menuToggleHoverExpand() { model.setPetHoverExpandCompanion(!model.petHoverExpandCompanion) }
    @objc private func menuTogglePinCompanion() {
        if companion.isPinned {
            companion.isPinned = false
        } else {
            companion.isPinned = true
            if !isCompanionVisible {
                showCompanion(activateApp: false)
            }
        }
    }

    // MARK: - Automated In-Process GUI Test Hooks (`--exercise-pet`)

    var debugPetFrame: NSRect { petPanel?.frame ?? .zero }
    var debugCompanionFrame: NSRect { companionPanel?.frame ?? .zero }
    var debugIsDockedTucked: Bool { isDockedTucked }
    var debugVisibleFrame: NSRect { currentVisibleFrame() }
    var debugScreenFrame: NSRect { currentScreen()?.frame ?? currentVisibleFrame() }
    func debugSimulateDrag(dx: CGFloat, dy: CGFloat) {
        handleDragBegan()
        handleDragMoved(dx: dx, dy: dy)
        handleDragEnded()
    }
    func debugClearHoverGrace() { ignoreHoverUntil = .distantPast }
    func debugSimulatePetHover(_ hovering: Bool) { handleHoverChanged(hovering) }
    func debugSimulateCompanionHover(_ hovering: Bool) { handleCompanionHoverChanged(hovering) }
    func debugTriggerMenuDockBottomRight() { menuDockBottomRight() }
    func debugTriggerMenuToggleHoverExpand() { menuToggleHoverExpand() }
    func debugTriggerMenuTogglePin() { menuTogglePinCompanion() }
    func debugTriggerMenuToggleDock() { menuToggleDock() }
    func debugCheckStates() -> (dockBottomRightOn: Bool, hoverExpandOn: Bool, pinOn: Bool, dockOn: Bool) {
        let dockBR = (model.petDockEdge == .right && normV <= 0.12)
        return (dockBR, model.petHoverExpandCompanion, companion.isPinned, model.petDockEdge != .none)
    }
    @objc private func menuToggleDock() { toggleDockPeek() }
    @objc private func menuSnoozeBubbles() { model.snoozePetBubble(minutes: 30) }
    @objc private func menuResumeBubbles() { model.clearPetBubbleSnooze() }
    @objc private func menuHidePet() { model.setPetEnabled(false) }
    @objc private func menuQuit() { onQuit() }

    @objc private func menuHandoffTopAlert() {
        guard let alert = model.watchdogTopAlert else { return }
        model.launchHandoff(convId: alert.conversation_id, prompt: alert.handoff_prompt)
    }

    @objc private func menuMuteTopAlert() {
        guard let alert = model.watchdogTopAlert else { return }
        Task { await model.muteWatchdogSession(convId: alert.conversation_id, minutes: 120) }
    }

    @objc private func menuSelectSkin(_ sender: NSMenuItem) {
        if let raw = sender.representedObject as? String, let skin = PetSkin(rawValue: raw) {
            model.setPetSkin(skin)
        }
    }

    @objc private func menuSelectSize(_ sender: NSMenuItem) {
        if let raw = sender.representedObject as? String, let size = PetSizePreset(rawValue: raw) {
            model.setPetSize(size)
        }
    }

    @objc private func menuSelectChannel(_ sender: NSMenuItem) {
        if let raw = sender.representedObject as? String, let ch = PetNotificationChannel(rawValue: raw) {
            model.setPetNotificationChannel(ch)
        }
    }
}
