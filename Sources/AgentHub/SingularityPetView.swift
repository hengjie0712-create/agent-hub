import AppKit
import Foundation

/// Pure AppKit renderer and interaction handler for the #V5-B floating Singularity Pet.
/// Uses exact geometry from `packaging/make-icon.swift` with low-power adaptive animation.
@MainActor
final class SingularityPetView: NSView {
    // Visual state pushed by PetWindowController
    var skin: PetSkin = .nest { didSet { if oldValue != skin { needsDisplay = true } } }
    var baseState: PetBaseState = .idle { didSet { if oldValue != baseState { updateAnimationLoop(); needsDisplay = true } } }
    var hubConnected: Bool = true { didSet { if oldValue != hubConnected { needsDisplay = true } } }
    var activeAgentIDs: Set<String> = [] { didSet { if oldValue != activeAgentIDs { needsDisplay = true } } }
    var cooldownAgentIDs: Set<String> = [] { didSet { if oldValue != cooldownAgentIDs { needsDisplay = true } } }
    var installedAgentIDs: Set<String> = [] { didSet { if oldValue != installedAgentIDs { needsDisplay = true } } }
    var dockEdge: PetDockEdge = .none { didSet { if oldValue != dockEdge { updateAnimationLoop(); needsDisplay = true } } }
    var alertPulseDate: Date? { didSet { if oldValue != alertPulseDate { updateAnimationLoop(); needsDisplay = true } } }
    var isDockedTucked: Bool = false { didSet { if oldValue != isDockedTucked { updateAnimationLoop(); needsDisplay = true } } }
    var screensAsleep: Bool = false { didSet { if oldValue != screensAsleep { updateAnimationLoop() } } }
    var unreadInsightCount: Int = 0 { didSet { if oldValue != unreadInsightCount { needsDisplay = true } } }

    // Interaction callbacks
    var onSingleClick: (() -> Void)?
    var onDoubleClick: (() -> Void)?
    var onRightClick: ((NSEvent) -> Void)?
    var onDragBegan: (() -> Void)?
    var onDragMoved: ((CGFloat, CGFloat) -> Void)?
    var onDragEnded: (() -> Void)?
    var onHoverChanged: ((Bool) -> Void)?
    var onClosePopoverIfOpen: (() -> Bool)?

    // Tracking & animation internals
    private var trackingArea: NSTrackingArea?
    private var isHovered = false
    private var targetGaze = CGPoint.zero
    private var currentGaze = CGPoint.zero
    private var idleGlanceTarget = CGPoint.zero
    private var idleGlanceUntil: TimeInterval = 0
    private var hoverEnteredAt: Double = -10
    private var animTimer: Timer?
    private var blinkTimer: Timer?
    private var glanceTimer: Timer?
    private var animTime: Double = 0
    private var lastTick: TimeInterval = ProcessInfo.processInfo.systemUptime
    private var currentFps: Double = 0
    private var blinkStartTime: Double?
    private var blinkDuration: Double = 0.16
    private var doubleBlinkPending = false
    private var doubleBlinkTriggerAt: Double?

    // Click vs drag state
    private var mouseDownScreen = NSPoint.zero
    private var didDrag = false
    private var suppressNextClick = false
    private var pendingSingleClickWork: DispatchWorkItem?

    override var mouseDownCanMoveWindow: Bool { false }
    override var isOpaque: Bool { false }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = false
        setAccessibilityElement(true)
        setAccessibilityRole(.button)
        setAccessibilityLabel("Agent Hub 桌面精灵")
        scheduleNextBlink()
        scheduleNextGlance()
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    deinit {
        animTimer?.invalidate()
        blinkTimer?.invalidate()
        glanceTimer?.invalidate()
        pendingSingleClickWork?.cancel()
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let trackingArea {
            removeTrackingArea(trackingArea)
        }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        trackingArea = area
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        updateAnimationLoop()
    }

    // MARK: - Pointer & Gesture Handling

    override func mouseEntered(with event: NSEvent) {
        isHovered = true
        hoverEnteredAt = animTime
        updateGaze(from: event)
        onHoverChanged?(true)
        updateAnimationLoop()
        needsDisplay = true
    }

    override func mouseMoved(with event: NSEvent) {
        if !isHovered {
            isHovered = true
            onHoverChanged?(true)
        }
        updateGaze(from: event)
        updateAnimationLoop()
    }

    override func mouseExited(with event: NSEvent) {
        isHovered = false
        targetGaze = .zero
        onHoverChanged?(false)
        updateAnimationLoop()
        needsDisplay = true
    }

    func updateGazeFromGlobalPointer() {
        guard let window else { return }
        let pt = window.convertPoint(fromScreen: NSEvent.mouseLocation)
        let local = convert(pt, from: nil)
        let dx = local.x - bounds.midX
        let dy = local.y - bounds.midY
        let dist = max(1.0, hypot(dx, dy))
        let mag = min(1.0, dist / 140.0)
        targetGaze = CGPoint(x: (dx / dist) * mag, y: (dy / dist) * mag)
    }

    private func updateGaze(from event: NSEvent) {
        let local = convert(event.locationInWindow, from: nil)
        let dx = local.x - bounds.midX
        let dy = local.y - bounds.midY
        let dist = max(1.0, hypot(dx, dy))
        let mag = min(1.0, dist / max(40.0, bounds.width * 0.8))
        targetGaze = CGPoint(x: (dx / dist) * mag, y: (dy / dist) * mag)
    }

    override func rightMouseDown(with event: NSEvent) {
        pendingSingleClickWork?.cancel()
        pendingSingleClickWork = nil
        onRightClick?(event)
    }

    override func mouseDown(with event: NSEvent) {
        if event.modifierFlags.contains(.control) {
            pendingSingleClickWork?.cancel()
            pendingSingleClickWork = nil
            onRightClick?(event)
            return
        }
        mouseDownScreen = NSEvent.mouseLocation
        didDrag = false
        // Close already-open transient popover immediately on mouseDown to prevent close-then-reopen flicker.
        suppressNextClick = (onClosePopoverIfOpen?() == true)
    }

    override func mouseDragged(with event: NSEvent) {
        let cur = NSEvent.mouseLocation
        let dx = cur.x - mouseDownScreen.x
        let dy = cur.y - mouseDownScreen.y
        if !didDrag && hypot(dx, dy) > 4.0 {
            didDrag = true
            pendingSingleClickWork?.cancel()
            pendingSingleClickWork = nil
            onDragBegan?()
        }
        if didDrag {
            onDragMoved?(dx, dy)
        }
    }

    override func mouseUp(with event: NSEvent) {
        if didDrag {
            didDrag = false
            onDragEnded?()
            return
        }
        if suppressNextClick {
            suppressNextClick = false
            return
        }
        if event.clickCount >= 2 {
            pendingSingleClickWork?.cancel()
            pendingSingleClickWork = nil
            onDoubleClick?()
            return
        }
        pendingSingleClickWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            self?.onSingleClick?()
        }
        pendingSingleClickWork = work
        let delay = min(0.30, max(0.22, NSEvent.doubleClickInterval * 0.55))
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    // MARK: - Low-Power Adaptive Animation Loop

    private var reduceMotion: Bool {
        NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    }

    private var isInAlertPulseWindow: Bool {
        guard let pulseDate = alertPulseDate else { return false }
        return Date().timeIntervalSince(pulseDate) < 6.0
    }

    private func effectiveTargetGaze() -> CGPoint {
        if isHovered {
            return targetGaze
        }
        if isDockedTucked {
            return dockEdge == .left ? CGPoint(x: 0.42, y: 0.06) : CGPoint(x: -0.42, y: 0.06)
        }
        if baseState.isActive {
            return CGPoint(x: CGFloat(sin(animTime * 1.55)) * 0.55, y: CGFloat(cos(animTime * 0.85)) * 0.12)
        }
        if baseState.isAlert {
            return CGPoint(x: 0.25, y: 0.35)
        }
        if animTime < idleGlanceUntil {
            return idleGlanceTarget
        }
        return .zero
    }

    private func desiredFps() -> Double {
        if screensAsleep || window == nil || reduceMotion { return 0 }
        if isDockedTucked && !isHovered { return 0 }
        let tgt = effectiveTargetGaze()
        if isHovered || hypot(tgt.x - currentGaze.x, tgt.y - currentGaze.y) > 0.02 {
            return 30
        }
        if blinkStartTime != nil || doubleBlinkPending || doubleBlinkTriggerAt != nil || idleGlanceUntil > animTime {
            return 30
        }
        if baseState.isActive || isInAlertPulseWindow {
            return 15
        }
        return 0
    }

    func updateAnimationLoop() {
        let target = desiredFps()
        if target == currentFps && (target == 0 ? animTimer == nil : animTimer != nil) {
            return
        }
        animTimer?.invalidate()
        animTimer = nil
        currentFps = target

        if target <= 0 {
            if !isHovered {
                currentGaze = effectiveTargetGaze()
            }
            needsDisplay = true
            return
        }

        lastTick = ProcessInfo.processInfo.systemUptime
        let interval = 1.0 / target
        let timer = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.stepAnimation()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        animTimer = timer
    }

    private func stepAnimation() {
        let now = ProcessInfo.processInfo.systemUptime
        let dt = min(0.1, max(0.0, now - lastTick))
        lastTick = now
        animTime += dt

        // Smooth gaze interpolation toward active behavioral target
        let goal = effectiveTargetGaze()
        let k = min(1.0, CGFloat(dt * 11.5))
        currentGaze.x += (goal.x - currentGaze.x) * k
        currentGaze.y += (goal.y - currentGaze.y) * k

        // Expire idle glance cleanly back to center
        if idleGlanceUntil > 0 && animTime >= idleGlanceUntil {
            idleGlanceUntil = 0
            idleGlanceTarget = .zero
        }

        // Trigger queued second blink of a playful double-blink
        if let triggerAt = doubleBlinkTriggerAt, animTime >= triggerAt {
            doubleBlinkTriggerAt = nil
            blinkStartTime = animTime
            blinkDuration = 0.14
        }

        // Finish active blink
        if let start = blinkStartTime, animTime - start >= blinkDuration {
            blinkStartTime = nil
            if doubleBlinkPending {
                doubleBlinkPending = false
                doubleBlinkTriggerAt = animTime + 0.09
            }
        }

        needsDisplay = true
        let nextFps = desiredFps()
        if nextFps != currentFps {
            updateAnimationLoop()
        }
    }

    private func scheduleNextBlink() {
        blinkTimer?.invalidate()
        let delay = Double.random(in: 4.2...7.8)
        let timer = Timer(timeInterval: delay, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if !self.screensAsleep && !self.reduceMotion && !self.isDockedTucked && self.hubConnected && self.skin != .pupil {
                    self.blinkStartTime = self.animTime
                    self.blinkDuration = 0.16
                    self.doubleBlinkPending = (Double.random(in: 0...1) < 0.28)
                    self.updateAnimationLoop()
                }
                self.scheduleNextBlink()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        blinkTimer = timer
    }

    private func scheduleNextGlance() {
        glanceTimer?.invalidate()
        let delay = Double.random(in: 5.5...9.5)
        let timer = Timer(timeInterval: delay, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if !self.screensAsleep && !self.reduceMotion && !self.isDockedTucked && !self.isHovered && self.hubConnected && self.skin == .nest, case .idle = self.baseState {
                    self.idleGlanceTarget = CGPoint(
                        x: CGFloat.random(in: -0.65...0.65),
                        y: CGFloat.random(in: -0.22...0.28)
                    )
                    self.idleGlanceUntil = self.animTime + 0.85
                    self.updateAnimationLoop()
                }
                self.scheduleNextGlance()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        glanceTimer = timer
    }

    private func currentBlinkScale() -> CGFloat {
        guard let start = blinkStartTime else { return 1.0 }
        let u = max(0.0, min(1.0, (animTime - start) / max(0.05, blinkDuration)))
        return max(0.10, 1.0 - CGFloat(sin(u * .pi)) * 0.90)
    }

    func stopAllTimers() {
        animTimer?.invalidate()
        animTimer = nil
        blinkTimer?.invalidate()
        blinkTimer = nil
        glanceTimer?.invalidate()
        glanceTimer = nil
        pendingSingleClickWork?.cancel()
        pendingSingleClickWork = nil
        currentFps = 0
    }

    // MARK: - Drawing

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let isDarkAppearance = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        Self.drawPet(
            in: ctx,
            bounds: bounds,
            skin: skin,
            baseState: baseState,
            hubConnected: hubConnected,
            activeAgentIDs: activeAgentIDs,
            cooldownAgentIDs: cooldownAgentIDs,
            installedAgentIDs: installedAgentIDs,
            isHovered: isHovered,
            gaze: currentGaze,
            time: animTime,
            blinkScale: currentBlinkScale(),
            showAlertRipple: isInAlertPulseWindow,
            isDarkBackdrop: isDarkAppearance,
            unreadInsightCount: unreadInsightCount,
            dockEdge: dockEdge,
            isDockedTucked: isDockedTucked,
            hoverAge: animTime - hoverEnteredAt
        )
    }

    // Cached 3D plush companion asset (4-D NEST Google-palette wool felt).
    private static let nestImage: CGImage? = {
        var candidates: [URL] = []
        if let url = Bundle.main.url(forResource: "pet-nest", withExtension: "png") {
            candidates.append(url)
        }
        candidates.append(URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("packaging/pet-nest.png"))
        if let execURL = Bundle.main.executableURL {
            var dir = execURL.deletingLastPathComponent()
            for _ in 0..<5 {
                candidates.append(dir.appendingPathComponent("packaging/pet-nest.png"))
                dir.deleteLastPathComponent()
            }
        }
        for url in candidates where FileManager.default.fileExists(atPath: url.path) {
            if let nsImg = NSImage(contentsOf: url),
               let cg = nsImg.cgImage(forProposedRect: nil, context: nil, hints: nil) {
                return cg
            }
        }
        return nil
    }()

    /// Reusable static renderer used by both the live floating panel and offscreen `--snapshot`.
    static func drawPet(
        in ctx: CGContext,
        bounds: CGRect,
        skin: PetSkin,
        baseState: PetBaseState,
        hubConnected: Bool,
        activeAgentIDs: Set<String>,
        cooldownAgentIDs: Set<String>,
        installedAgentIDs: Set<String>,
        isHovered: Bool,
        gaze: CGPoint,
        time: Double,
        blinkScale: CGFloat,
        showAlertRipple: Bool,
        isDarkBackdrop: Bool,
        unreadInsightCount: Int = 0,
        dockEdge: PetDockEdge = .none,
        isDockedTucked: Bool = false,
        hoverAge: Double = 99
    ) {
        if skin == .nest, let img = Self.nestImage {
            Self.drawNestPet(
                in: ctx,
                bounds: bounds,
                image: img,
                baseState: baseState,
                hubConnected: hubConnected,
                isHovered: isHovered,
                gaze: gaze,
                time: time,
                blinkScale: blinkScale,
                showAlertRipple: showAlertRipple,
                isDarkBackdrop: isDarkBackdrop,
                unreadInsightCount: unreadInsightCount,
                dockEdge: dockEdge,
                isDockedTucked: isDockedTucked,
                hoverAge: hoverAge
            )
            return
        }

        ctx.saveGState()
        ctx.setShouldAntialias(true)
        ctx.setAllowsAntialiasing(true)

        let pad = max(14.0, min(bounds.width, bounds.height) * 0.175)
        let drawSpan = min(bounds.width, bounds.height) - pad * 2
        let scale = drawSpan / PetGeometry.svgTileSize
        let cx = bounds.midX
        let cy = bounds.midY

        let isAlertRed = baseState.isRedAlert
        let isAlertYellow: Bool = {
            if case .alertYellow = baseState { return true }
            return false
        }()
        let isAlert = isAlertRed || isAlertYellow
        let isActive = baseState.isActive

        let hoverScale: CGFloat = isHovered ? 1.055 : 1.0
        let breath: CGFloat = (isActive ? 1.0 + CGFloat(sin(time * 2.6)) * 0.024 : 1.0)
        var satSpread: CGFloat = 1.0
        if isActive { satSpread = 1.03 }
        if isAlertRed { satSpread = 0.96 }
        if isHovered { satSpread += 0.035 }

        // SVG (y down) -> CoreGraphics (y up) preserving exact clockwise #V5-B orientation.
        func mapPt(_ x: CGFloat, _ y: CGFloat, spread: CGFloat = 1.0) -> CGPoint {
            let sx = PetGeometry.svgCX + (x - PetGeometry.svgCX) * spread
            let sy = PetGeometry.svgCY + (y - PetGeometry.svgCY) * spread
            return CGPoint(
                x: cx + (sx - PetGeometry.svgCX) * scale * hoverScale,
                y: cy - (sy - PetGeometry.svgCY) * scale * hoverScale
            )
        }

        // Helper for hex color
        func cgColor(_ hex: UInt32, alpha: CGFloat = 1.0) -> CGColor {
            NSColor(
                red: CGFloat((hex >> 16) & 0xFF) / 255.0,
                green: CGFloat((hex >> 8) & 0xFF) / 255.0,
                blue: CGFloat(hex & 0xFF) / 255.0,
                alpha: alpha
            ).cgColor
        }

        let rgbSpace = CGColorSpaceCreateDeviceRGB()

        // 0. Ambient soft glow / Alert aura & temporary ripple ring
        let auraR = (PetGeometry.svgCoreOuterR + 100.0) * scale * hoverScale
        if isAlertRed {
            let pulse = showAlertRipple ? CGFloat(0.5 + 0.5 * sin(time * 3.0)) : 0.35
            let colors = [cgColor(0xFE6A3E, alpha: 0.38 + pulse * 0.12), cgColor(0xFF3B30, alpha: 0.14), cgColor(0xFF3B30, alpha: 0.0)] as CFArray
            if let g = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 0.52, 1]) {
                ctx.drawRadialGradient(g, startCenter: CGPoint(x: cx, y: cy), startRadius: 0, endCenter: CGPoint(x: cx, y: cy), endRadius: auraR, options: [])
            }
            if showAlertRipple {
                let phase = CGFloat((time * 0.58).truncatingRemainder(dividingBy: 1.0))
                let rr = (PetGeometry.svgCoreOuterR + 18.0 + phase * 115.0) * scale * hoverScale
                ctx.setStrokeColor(cgColor(0xFF5A42, alpha: (1.0 - phase) * 0.5))
                ctx.setLineWidth(1.5)
                ctx.strokeEllipse(in: CGRect(x: cx - rr, y: cy - rr, width: rr * 2, height: rr * 2))
            }
        } else if isAlertYellow {
            let colors = [cgColor(0xF9C449, alpha: 0.34), cgColor(0xF79432, alpha: 0.12), cgColor(0xF79432, alpha: 0.0)] as CFArray
            if let g = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 0.55, 1]) {
                ctx.drawRadialGradient(g, startCenter: CGPoint(x: cx, y: cy), startRadius: 0, endCenter: CGPoint(x: cx, y: cy), endRadius: auraR, options: [])
            }
        } else {
            let tintAlpha: CGFloat = isDarkBackdrop ? 0.24 : 0.14
            let colors = [cgColor(0x3C96E1, alpha: tintAlpha), cgColor(0x0F172A, alpha: 0.0)] as CFArray
            if let g = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 1]) {
                ctx.drawRadialGradient(g, startCenter: CGPoint(x: cx, y: cy), startRadius: 0, endCenter: CGPoint(x: cx, y: cy), endRadius: auraR, options: [])
            }
        }

        // 1. Six hybrid solid-to-dot clockwise spiral arms
        let armLineW = max(1.15, 9.5 * scale * hoverScale)
        let fallbackAllActive = isActive && activeAgentIDs.isEmpty

        for (idx, arm) in PetGeometry.arms.enumerated() {
            let sp = arm.spec
            let isSatActive = isActive && (activeAgentIDs.contains(sp.agentId) || (fallbackAllActive && (sp.key == "sky" || sp.key == "emerald")))
            let isSatAlert = isAlert && sp.key == "azure"
            let armAlpha: CGFloat = (isActive && !isSatActive && !isSatAlert) ? 0.58 : 0.92

            ctx.saveGState()
            ctx.setAlpha(armAlpha)

            let path = CGMutablePath()
            let first = mapPt(arm.solidPoly[0].x, arm.solidPoly[0].y, spread: satSpread)
            path.move(to: first)
            for pt in arm.solidPoly.dropFirst() {
                path.addLine(to: mapPt(pt.x, pt.y, spread: satSpread))
            }
            let last = mapPt(arm.solidPoly[arm.solidPoly.count - 1].x, arm.solidPoly[arm.solidPoly.count - 1].y, spread: satSpread)

            let startHex: UInt32 = isSatAlert ? (isAlertRed ? 0xFE6A3E : 0xF9C449) : PetGeometry.coreArmHex
            let endHex: UInt32 = isSatAlert ? (isAlertRed ? 0xFF3B30 : 0xF79432) : arm.midHex
            if let armGrad = CGGradient(colorsSpace: rgbSpace, colors: [cgColor(startHex, alpha: 0.95), cgColor(endHex, alpha: 0.98)] as CFArray, locations: [0, 1]) {
                ctx.saveGState()
                ctx.addPath(path)
                ctx.setLineWidth(armLineW)
                ctx.setLineCap(.round)
                ctx.setLineJoin(.round)
                ctx.replacePathWithStrokedPath()
                ctx.clip()
                ctx.drawLinearGradient(armGrad, start: first, end: last, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
                ctx.restoreGState()
            }

            // Trailing dots
            for d in 0..<sp.dotCount {
                let frac = sp.dotCount > 1 ? CGFloat(d) / CGFloat(sp.dotCount - 1) : 0.5
                let sd = arm.sDotStart + frac * (arm.sVisEnd - arm.sDotStart)
                let ptSvg = PetGeometry.pointAtS(arm.pts, arm.sVals, sd)
                let dp = mapPt(ptSvg.x, ptSvg.y, spread: satSpread)
                let dr = max(0.95, arm.dotRadii[d] * scale * hoverScale)
                let dHex = isSatAlert ? (isAlertRed ? 0xFF5A42 : 0xF9C449) : PetGeometry.lerpHex(arm.midHex, sp.g2, 0.30 + 0.70 * frac)
                ctx.setFillColor(cgColor(dHex))
                ctx.fillEllipse(in: CGRect(x: dp.x - dr, y: dp.y - dr, width: dr * 2, height: dr * 2))
            }

            // Flowing luminous bead on active agent arms (flows inward toward core)
            if isSatActive {
                let phase = CGFloat((time * 0.65 + Double(idx) * 0.22).truncatingRemainder(dividingBy: 1.0))
                let sBead = arm.sVisEnd - phase * (arm.sVisEnd - arm.sVisStart)
                let bpSvg = PetGeometry.pointAtS(arm.pts, arm.sVals, sBead)
                let bp = mapPt(bpSvg.x, bpSvg.y, spread: satSpread)
                let br = max(2.2, 22.0 * scale * hoverScale)
                let a = sin(phase * .pi)
                let colors = [cgColor(0xFFFFFF, alpha: a), cgColor(sp.g1, alpha: a * 0.65), cgColor(sp.g2, alpha: 0)] as CFArray
                if let bg = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 0.4, 1]) {
                    ctx.drawRadialGradient(bg, startCenter: bp, startRadius: 0, endCenter: bp, endRadius: br, options: [])
                }
            }
            ctx.restoreGState()
        }

        // 2. Central spectrum rim + 0.5pt adaptive wallpaper contrast outline
        let ringR = PetGeometry.svgRingR * scale * hoverScale * breath
        let ringSW = max(1.8, PetGeometry.svgRingSW * scale * hoverScale)
        let coreR = PetGeometry.svgCoreR * scale * hoverScale * breath

        ctx.saveGState()
        let outlineR = ringR + ringSW * 0.52 + 0.9
        ctx.setStrokeColor(cgColor(isDarkBackdrop ? 0xFFFFFF : 0x0F172A, alpha: isDarkBackdrop ? 0.20 : 0.16))
        ctx.setLineWidth(0.75)
        ctx.strokeEllipse(in: CGRect(x: cx - outlineR, y: cy - outlineR, width: outlineR * 2, height: outlineR * 2))
        ctx.restoreGState()

        let cgSpecColors = PetGeometry.spectrumColors.map { cgColor($0.0) } as CFArray
        let cgSpecLocs = PetGeometry.spectrumColors.map { $0.1 }
        if let ringGrad = CGGradient(colorsSpace: rgbSpace, colors: cgSpecColors, locations: cgSpecLocs) {
            ctx.saveGState()
            ctx.addEllipse(in: CGRect(x: cx - ringR, y: cy - ringR, width: ringR * 2, height: ringR * 2))
            ctx.setLineWidth(ringSW)
            ctx.replacePathWithStrokedPath()
            ctx.clip()
            ctx.drawLinearGradient(
                ringGrad,
                start: mapPt(407, 407, spread: breath),
                end: mapPt(617, 617, spread: breath),
                options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
            )
            ctx.restoreGState()
        }

        // Active rotating highlight arc
        if isActive {
            ctx.saveGState()
            let rot = CGFloat(-time * 1.1)
            ctx.addArc(center: CGPoint(x: cx, y: cy), radius: ringR, startAngle: rot, endAngle: rot + 0.95, clockwise: false)
            ctx.setStrokeColor(cgColor(0xFFFFFF, alpha: 0.78))
            ctx.setLineWidth(max(1.2, ringSW * 0.44))
            ctx.setLineCap(.round)
            ctx.strokePath()
            ctx.restoreGState()
        }

        // Alert rim arc overlay
        if isAlert {
            ctx.saveGState()
            let colorHex: UInt32 = isAlertRed ? 0xFF3B30 : 0xF9C449
            ctx.addArc(center: CGPoint(x: cx, y: cy), radius: ringR, startAngle: -0.15 * .pi, endAngle: 0.85 * .pi, clockwise: false)
            ctx.setStrokeColor(cgColor(colorHex, alpha: 0.95))
            ctx.setLineWidth(max(2.0, ringSW * 1.02))
            ctx.setLineCap(.round)
            ctx.strokePath()
            ctx.restoreGState()
        }

        // 3. Obsidian core (#0B0E14) with subtle gaze offset
        let maxShift = min(2.6, 20.0 * scale)
        let coreOffX = (skin == .pupil ? gaze.x * maxShift : gaze.x * maxShift * 0.35)
        let coreOffY = (skin == .pupil ? gaze.y * maxShift : gaze.y * maxShift * 0.35)
        let coreCenter = CGPoint(x: cx + coreOffX, y: cy + coreOffY)

        ctx.saveGState()
        ctx.setFillColor(cgColor(PetGeometry.coreFillHex))
        ctx.fillEllipse(in: CGRect(x: coreCenter.x - coreR, y: coreCenter.y - coreR, width: coreR * 2, height: coreR * 2))

        // Subtle inner gloss highlight (upper-left)
        let glossColors = [cgColor(0xFFFFFF, alpha: 0.14), cgColor(0xFFFFFF, alpha: 0.0)] as CFArray
        if let gloss = CGGradient(colorsSpace: rgbSpace, colors: glossColors, locations: [0, 1]) {
            let gc = CGPoint(x: coreCenter.x - coreR * 0.32, y: coreCenter.y + coreR * 0.35)
            ctx.drawRadialGradient(gloss, startCenter: gc, startRadius: 0, endCenter: coreCenter, endRadius: coreR, options: [])
        }

        // Eye skin overlay
        switch skin {
        case .pupil, .nest:
            break

        case .lens:
            let alpha: CGFloat = isHovered ? 0.86 : (isAlert ? 0.78 : (isActive ? 0.62 : 0.42))
            let eyeX = cx + gaze.x * maxShift * 1.35
            let eyeY = cy + gaze.y * maxShift * 1.15
            let sep = coreR * 0.38
            let lineW = max(1.4, coreR * 0.145)
            ctx.setStrokeColor(cgColor(isAlertRed ? 0xFFC6B2 : 0xFFFFFF, alpha: alpha))
            ctx.setLineWidth(lineW)
            ctx.setLineCap(.round)
            for side: CGFloat in [-1, 1] {
                let ex = eyeX + side * sep
                ctx.beginPath()
                if isAlert {
                    let halfLen = coreR * 0.19
                    ctx.move(to: CGPoint(x: ex - halfLen, y: eyeY))
                    ctx.addLine(to: CGPoint(x: ex + halfLen, y: eyeY))
                } else {
                    let halfH = coreR * 0.19 * blinkScale
                    ctx.move(to: CGPoint(x: ex, y: eyeY - halfH))
                    ctx.addLine(to: CGPoint(x: ex, y: eyeY + halfH))
                }
                ctx.strokePath()
            }

        case .eyes:
            let eyeX = cx + gaze.x * maxShift * 1.35
            let eyeY = cy + gaze.y * maxShift * 1.15
            let sep = coreR * 0.36
            if case .idle = baseState, !isHovered {
                ctx.setStrokeColor(cgColor(0xDCF4FF, alpha: 0.92))
                ctx.setLineWidth(max(1.4, coreR * 0.13))
                ctx.setLineCap(.round)
                for side: CGFloat in [-1, 1] {
                    let ex = eyeX + side * sep
                    ctx.addArc(center: CGPoint(x: ex, y: eyeY - coreR * 0.08), radius: coreR * 0.19, startAngle: 0.18 * .pi, endAngle: 0.82 * .pi, clockwise: false)
                    ctx.strokePath()
                }
            } else {
                ctx.saveGState()
                let eyeColor = cgColor(isAlertRed ? 0xFFE5DD : 0xEAF7FF)
                ctx.setShadow(offset: .zero, blur: 4.0, color: cgColor(isAlertRed ? 0xFE6A3E : 0x38B6F6, alpha: 0.85))
                ctx.setFillColor(eyeColor)
                for side: CGFloat in [-1, 1] {
                    let ex = eyeX + side * sep
                    let rx = coreR * 0.16
                    let ry = max(1.0, coreR * (isAlert ? 0.25 : 0.27) * blinkScale)
                    ctx.fillEllipse(in: CGRect(x: ex - rx, y: eyeY - ry, width: rx * 2, height: ry * 2))
                }
                ctx.restoreGState()
            }
        }
        ctx.restoreGState()

        // 4. Six Antigravity-palette smooth-gradient orbital spheres
        for sp in PetGeometry.satellites {
            let isSatAlert = isAlert && sp.key == "azure"
            let isSatActive = isActive && (activeAgentIDs.contains(sp.agentId) || (fallbackAllActive && (sp.key == "sky" || sp.key == "emerald")))
            let isSatCooldown = cooldownAgentIDs.contains(sp.agentId)
            let isInstalled = installedAgentIDs.isEmpty || installedAgentIDs.contains(sp.agentId) || sp.agentId == "antigravity"

            let boost: CGFloat = isSatActive ? 1.12 : (isAlertRed && sp.key == "rose" ? 1.06 : 1.0)
            let sc = mapPt(sp.cx, sp.cy, spread: satSpread)
            let sr = max(2.4, sp.r * scale * hoverScale * boost)

            ctx.saveGState()
            if !hubConnected {
                ctx.setAlpha(0.58)
            } else if isActive && !isSatActive && !isSatAlert {
                ctx.setAlpha(0.68)
            } else if !isInstalled {
                ctx.setAlpha(0.72)
            }

            // Always render all orbital spheres with solid smooth-gradient fills (never hollow outlines).
            ctx.saveGState()
            ctx.setShadow(offset: CGSize(width: 0, height: -1.2), blur: 3.5, color: cgColor(0x000000, alpha: isDarkBackdrop ? 0.45 : 0.22))
            let sRect = CGRect(x: sc.x - sr, y: sc.y - sr, width: sr * 2, height: sr * 2)
            if let sGrad = CGGradient(colorsSpace: rgbSpace, colors: [cgColor(sp.g1), cgColor(sp.g2)] as CFArray, locations: [0, 1]) {
                ctx.addEllipse(in: sRect)
                ctx.clip()
                ctx.drawLinearGradient(
                    sGrad,
                    start: mapPt(sp.cx - sp.r, sp.cy - sp.r, spread: satSpread),
                    end: mapPt(sp.cx + sp.r, sp.cy + sp.r, spread: satSpread),
                    options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
                )
            }
            ctx.restoreGState()

            if isSatCooldown {
                ctx.setStrokeColor(cgColor(0xF9C449, alpha: 0.9))
                ctx.setLineWidth(1.2)
                ctx.setLineDash(phase: 0, lengths: [2.5, 2.0])
                ctx.strokeEllipse(in: CGRect(x: sc.x - sr - 2, y: sc.y - sr - 2, width: (sr + 2) * 2, height: (sr + 2) * 2))
                ctx.setLineDash(phase: 0, lengths: [])
            }

            if isSatActive {
                ctx.setStrokeColor(cgColor(0xFFFFFF, alpha: 0.85))
                ctx.setLineWidth(1.2)
                ctx.strokeEllipse(in: CGRect(x: sc.x - sr - 2.2, y: sc.y - sr - 2.2, width: (sr + 2.2) * 2, height: (sr + 2.2) * 2))
            }

            if isSatAlert {
                let alertHex: UInt32 = isAlertRed ? 0xFF3B30 : 0xF9C449
                let haloR = sr + max(2.2, 16.0 * scale)
                ctx.setFillColor(cgColor(alertHex, alpha: 0.28))
                ctx.fillEllipse(in: CGRect(x: sc.x - haloR - 2.0, y: sc.y - haloR - 2.0, width: (haloR + 2.0) * 2, height: (haloR + 2.0) * 2))
                ctx.setStrokeColor(cgColor(alertHex, alpha: 0.95))
                ctx.setLineWidth(max(1.5, 11.0 * scale))
                ctx.strokeEllipse(in: CGRect(x: sc.x - haloR, y: sc.y - haloR, width: haloR * 2, height: haloR * 2))
            }

            ctx.restoreGState()
        }

        // 5. Compact status badge (top-right pill) & offline indicator (bottom-right)
        drawStatusBadge(in: ctx, bounds: bounds, baseState: baseState, hubConnected: hubConnected, unreadInsightCount: unreadInsightCount)

        ctx.restoreGState()
    }

    private static func drawNestPet(
        in ctx: CGContext,
        bounds: CGRect,
        image: CGImage,
        baseState: PetBaseState,
        hubConnected: Bool,
        isHovered: Bool,
        gaze: CGPoint,
        time: Double,
        blinkScale: CGFloat,
        showAlertRipple: Bool,
        isDarkBackdrop: Bool,
        unreadInsightCount: Int,
        dockEdge: PetDockEdge,
        isDockedTucked: Bool,
        hoverAge: Double
    ) {
        ctx.saveGState()
        ctx.setShouldAntialias(true)
        ctx.setAllowsAntialiasing(true)
        ctx.interpolationQuality = .high

        let rgbSpace = CGColorSpaceCreateDeviceRGB()
        func cgColor(_ hex: UInt32, alpha: CGFloat = 1.0) -> CGColor {
            NSColor(
                red: CGFloat((hex >> 16) & 0xFF) / 255.0,
                green: CGFloat((hex >> 8) & 0xFF) / 255.0,
                blue: CGFloat(hex & 0xFF) / 255.0,
                alpha: alpha
            ).cgColor
        }

        let isAlertRed = baseState.isRedAlert
        let isAlertYellow: Bool = {
            if case .alertYellow = baseState { return true }
            return false
        }()
        let isActive = baseState.isActive

        let minSide = min(bounds.width, bounds.height)
        let pad = max(7.0, minSide * 0.095)
        let drawSide = max(16.0, minSide - pad * 2)
        let cx = bounds.midX
        let cy = bounds.midY

        let hoverScale: CGFloat = isHovered ? 1.06 : 1.0
        let hoverLift: CGFloat = isHovered ? 1.6 : 0.0
        let tiltAngle: CGFloat = isHovered ? (-gaze.x * 0.045) : 0.0
        let bobY: CGFloat = isActive ? CGFloat(sin(time * 2.2)) * 1.4 : 0.0
        let activeScaleY: CGFloat = isActive ? (1.0 + CGFloat(sin(time * 2.2)) * 0.015) : 1.0
        let alertBounceY: CGFloat = ((isAlertRed || isAlertYellow) && showAlertRipple)
            ? abs(CGFloat(sin(time * 4.5))) * 2.2 : 0.0

        // Soft ambient glow behind the nest (status-coded)
        let auraR = drawSide * 0.56
        if isAlertRed {
            let pulse = showAlertRipple ? CGFloat(0.5 + 0.5 * sin(time * 3.2)) : 0.35
            let colors = [cgColor(0xEA4335, alpha: 0.38 + pulse * 0.14), cgColor(0xEA4335, alpha: 0.12), cgColor(0xEA4335, alpha: 0.0)] as CFArray
            if let g = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 0.55, 1]) {
                ctx.drawRadialGradient(g, startCenter: CGPoint(x: cx, y: cy), startRadius: 0, endCenter: CGPoint(x: cx, y: cy), endRadius: auraR, options: [])
            }
            if showAlertRipple {
                let phase = CGFloat((time * 0.58).truncatingRemainder(dividingBy: 1.0))
                let rr = drawSide * (0.34 + phase * 0.24)
                ctx.setStrokeColor(cgColor(0xEA4335, alpha: (1.0 - phase) * 0.55))
                ctx.setLineWidth(1.6)
                ctx.strokeEllipse(in: CGRect(x: cx - rr, y: cy - rr, width: rr * 2, height: rr * 2))
            }
        } else if isAlertYellow {
            let colors = [cgColor(0xFBBC05, alpha: 0.38), cgColor(0xFBBC05, alpha: 0.12), cgColor(0xFBBC05, alpha: 0.0)] as CFArray
            if let g = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 0.55, 1]) {
                ctx.drawRadialGradient(g, startCenter: CGPoint(x: cx, y: cy), startRadius: 0, endCenter: CGPoint(x: cx, y: cy), endRadius: auraR, options: [])
            }
        } else if isActive {
            let colors = [cgColor(0x4285F4, alpha: 0.26), cgColor(0x34A853, alpha: 0.08), cgColor(0x4285F4, alpha: 0.0)] as CFArray
            if let g = CGGradient(colorsSpace: rgbSpace, colors: colors, locations: [0, 0.55, 1]) {
                ctx.drawRadialGradient(g, startCenter: CGPoint(x: cx, y: cy), startRadius: 0, endCenter: CGPoint(x: cx, y: cy), endRadius: auraR, options: [])
            }
        }

        // Subtle backlight behind upper matte-charcoal head on dark wallpapers so silhouette stays crisp
        if isDarkBackdrop {
            let rimColors = [cgColor(0xFFFFFF, alpha: 0.18), cgColor(0xFFFFFF, alpha: 0.0)] as CFArray
            if let rg = CGGradient(colorsSpace: rgbSpace, colors: rimColors, locations: [0, 1]) {
                let hc = CGPoint(x: cx, y: cy + drawSide * 0.14 + hoverLift + bobY + alertBounceY)
                ctx.drawRadialGradient(rg, startCenter: hc, startRadius: 0, endCenter: hc, endRadius: drawSide * 0.44, options: [])
            }
        }

        // Render 3D Google-palette wool-felt NEST image + expressive live animated eyes
        ctx.saveGState()
        if !hubConnected {
            ctx.setAlpha(0.65)
        }
        ctx.translateBy(x: cx, y: cy + hoverLift + bobY + alertBounceY)
        if tiltAngle != 0 {
            ctx.rotate(by: tiltAngle)
        }
        ctx.scaleBy(x: hoverScale, y: hoverScale * activeScaleY)
        ctx.saveGState()
        ctx.setShadow(
            offset: CGSize(width: 0, height: -2.0),
            blur: 5.5,
            color: cgColor(0x000000, alpha: isDarkBackdrop ? 0.45 : 0.25)
        )
        let imgRect = CGRect(x: -drawSide * 0.5, y: -drawSide * 0.5, width: drawSide, height: drawSide)
        ctx.draw(image, in: imgRect)
        ctx.restoreGState()

        // Expressive live eyes aligned to exact measured coordinates in 512x512 eye-free pet-nest.png
        let effectiveGaze: CGPoint = {
            if isHovered { return gaze }
            if isDockedTucked {
                return dockEdge == .left ? CGPoint(x: 0.42, y: 0.06) : CGPoint(x: -0.42, y: 0.06)
            }
            if isActive && hypot(gaze.x, gaze.y) < 0.02 {
                return CGPoint(x: CGFloat(sin(time * 1.55)) * 0.45, y: 0.04)
            }
            if (isAlertRed || isAlertYellow) && hypot(gaze.x, gaze.y) < 0.02 {
                return CGPoint(x: 0.24, y: 0.34)
            }
            return gaze
        }()

        let gx = max(-1.0, min(1.0, effectiveGaze.x))
        let gy = max(-1.0, min(1.0, effectiveGaze.y))

        struct NestEyeSpec {
            let normX: CGFloat
            let cgY: CGFloat
            let normW: CGFloat
            let normH: CGFloat
            let isLeft: Bool
        }
        let eyeSpecs: [NestEyeSpec] = [
            NestEyeSpec(normX: 0.3340, cgY: 0.6086, normW: 0.0242, normH: 0.0550, isLeft: true),
            NestEyeSpec(normX: 0.4978, cgY: 0.5953, normW: 0.0328, normH: 0.0550, isLeft: false),
        ]

        let topColorHex: UInt32 = isAlertRed ? 0xFFEBE5 : (isAlertYellow ? 0xFFF4CC : 0xFFFDF9)
        let botColorHex: UInt32 = isAlertRed ? 0xF7C2B6 : (isAlertYellow ? 0xF2D785 : 0xE8E1D3)

        var wBoost: CGFloat = 1.0
        var hBoost: CGFloat = 1.0
        if isAlertRed { wBoost = 1.08; hBoost = 1.16 }
        else if isAlertYellow { wBoost = 1.04; hBoost = 1.08 }
        else if isHovered { wBoost = 1.04; hBoost = 1.08 }
        else if isActive { hBoost = 0.78 }

        // Brief excited widen on initial hover arrival
        if isHovered && hoverAge >= 0 && hoverAge < 0.22 {
            let pop = CGFloat(sin((hoverAge / 0.22) * .pi)) * 0.12
            hBoost += pop
        }

        let showCatchlight = isHovered || isAlertRed || isAlertYellow

        for spec in eyeSpecs {
            // 3D spherical parallax + curved-dome foreshortening
            let foreshortenW: CGFloat = spec.isLeft
                ? (1.0 - max(0, -gx) * 0.24)
                : (1.0 - max(0, gx) * 0.24)
            let edgeDamp: CGFloat = (spec.isLeft && gx < 0) || (!spec.isLeft && gx > 0) ? 0.72 : 1.0
            let shiftX = gx * drawSide * 0.030 * edgeDamp
            let shiftY = gy * drawSide * 0.022

            let ex = imgRect.minX + spec.normX * imgRect.width + shiftX
            let ey = imgRect.minY + spec.cgY * imgRect.height + shiftY
            let ew = max(1.6, spec.normW * imgRect.width * wBoost * foreshortenW)
            let eh = max(1.2, spec.normH * imgRect.height * hBoost * blinkScale)

            if !hubConnected {
                // Sleeping peaceful crescent arcs when offline
                ctx.saveGState()
                ctx.setStrokeColor(cgColor(0xF4EFE6, alpha: 0.92))
                ctx.setLineWidth(max(1.2, ew * 0.48))
                ctx.setLineCap(.round)
                ctx.addArc(
                    center: CGPoint(x: ex, y: ey + ew * 0.35),
                    radius: max(1.6, ew * 0.85),
                    startAngle: 1.15 * .pi,
                    endAngle: 1.85 * .pi,
                    clockwise: false
                )
                ctx.strokePath()
                ctx.restoreGState()
                continue
            }

            if blinkScale < 0.28 {
                // Crisp soft horizontal line at bottom of blink
                ctx.saveGState()
                ctx.setStrokeColor(cgColor(topColorHex, alpha: 0.95))
                ctx.setLineWidth(max(1.2, ew * 0.48))
                ctx.setLineCap(.round)
                ctx.move(to: CGPoint(x: ex - ew * 0.58, y: ey))
                ctx.addLine(to: CGPoint(x: ex + ew * 0.58, y: ey))
                ctx.strokePath()
                ctx.restoreGState()
                continue
            }

            let pillRect = CGRect(x: ex - ew * 0.5, y: ey - eh * 0.5, width: ew, height: eh)
            let cr = min(ew, eh) * 0.5
            let pillPath = CGPath(roundedRect: pillRect, cornerWidth: cr, cornerHeight: cr, transform: nil)

            // Subtle recessed dark socket shadow for embedded 3D enamel feel
            ctx.saveGState()
            ctx.setShadow(offset: CGSize(width: 0, height: -0.7), blur: 1.4, color: cgColor(0x0A0D12, alpha: 0.45))
            ctx.addPath(pillPath)
            ctx.setFillColor(cgColor(botColorHex))
            ctx.fillPath()
            ctx.restoreGState()

            // Tactile warm-cream vertical enamel gradient
            ctx.saveGState()
            ctx.addPath(pillPath)
            ctx.clip()
            if let eg = CGGradient(colorsSpace: rgbSpace, colors: [cgColor(topColorHex), cgColor(botColorHex)] as CFArray, locations: [0, 1]) {
                ctx.drawLinearGradient(
                    eg,
                    start: CGPoint(x: pillRect.midX, y: pillRect.maxY),
                    end: CGPoint(x: pillRect.midX, y: pillRect.minY),
                    options: []
                )
            }
            if showCatchlight && eh > 3.2 {
                let dr = max(0.7, ew * 0.24)
                let dotX = pillRect.minX + ew * 0.34
                let dotY = pillRect.maxY - eh * 0.26
                ctx.setFillColor(cgColor(0xFFFFFF, alpha: 0.80))
                ctx.fillEllipse(in: CGRect(x: dotX - dr * 0.5, y: dotY - dr * 0.5, width: dr, height: dr))
            }
            ctx.restoreGState()
        }

        ctx.restoreGState()

        drawStatusBadge(in: ctx, bounds: bounds, baseState: baseState, hubConnected: hubConnected, unreadInsightCount: unreadInsightCount)
        ctx.restoreGState()
    }

    private static func drawStatusBadge(in ctx: CGContext, bounds: CGRect, baseState: PetBaseState, hubConnected: Bool, unreadInsightCount: Int = 0) {
        let text: String?
        let bgColor: NSColor
        switch baseState {
        case .alertRed(let n):
            text = "● \(n)"
            bgColor = NSColor(red: 0.90, green: 0.24, blue: 0.20, alpha: 0.96)
        case .alertYellow(let n):
            text = "● \(n)"
            bgColor = NSColor(red: 0.93, green: 0.65, blue: 0.12, alpha: 0.96)
        case .active(let n):
            text = "⚡\(n)"
            bgColor = NSColor(red: 0.17, green: 0.56, blue: 0.88, alpha: 0.96)
        case .idle:
            text = nil
            bgColor = .clear
        }

        if let text {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 9.5, weight: .bold),
                .foregroundColor: NSColor.white,
            ]
            let nsStr = text as NSString
            let size = nsStr.size(withAttributes: attrs)
            let pillW = max(20, size.width + 9)
            let pillH: CGFloat = 16
            let pillRect = CGRect(x: bounds.maxX - pillW - 1, y: bounds.maxY - pillH - 1, width: pillW, height: pillH)
            let path = CGPath(roundedRect: pillRect, cornerWidth: pillH / 2, cornerHeight: pillH / 2, transform: nil)

            ctx.saveGState()
            ctx.setShadow(offset: CGSize(width: 0, height: -1), blur: 3, color: NSColor(white: 0, alpha: 0.30).cgColor)
            ctx.addPath(path)
            ctx.setFillColor(bgColor.cgColor)
            ctx.fillPath()
            ctx.addPath(path)
            ctx.setStrokeColor(NSColor(white: 1, alpha: 0.38).cgColor)
            ctx.setLineWidth(1.0)
            ctx.strokePath()
            ctx.restoreGState()

            let textPt = CGPoint(x: pillRect.midX - size.width / 2, y: pillRect.midY - size.height / 2 + 0.5)
            nsStr.draw(at: textPt, withAttributes: attrs)
        } else if unreadInsightCount > 0 {
            let dotR: CGFloat = 4.6
            let inset = max(14.0, min(bounds.width, bounds.height) * 0.21)
            let dotRect = CGRect(x: bounds.minX + inset, y: bounds.maxY - inset - dotR * 2, width: dotR * 2, height: dotR * 2)
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: 4.5, color: NSColor(red: 0.20, green: 0.78, blue: 0.62, alpha: 0.78).cgColor)
            ctx.setFillColor(NSColor(red: 0.18, green: 0.70, blue: 0.56, alpha: 0.96).cgColor)
            ctx.fillEllipse(in: dotRect)
            ctx.setStrokeColor(NSColor(white: 1.0, alpha: 0.85).cgColor)
            ctx.setLineWidth(1.0)
            ctx.strokeEllipse(in: dotRect)
            ctx.restoreGState()
        } else if !hubConnected {
            let r: CGFloat = 4.0
            let dotRect = CGRect(x: bounds.maxX - r * 2 - 10, y: 10, width: r * 2, height: r * 2)
            ctx.setFillColor(NSColor(white: 0.55, alpha: 0.85).cgColor)
            ctx.fillEllipse(in: dotRect)
            ctx.setStrokeColor(NSColor(white: 1.0, alpha: 0.7).cgColor)
            ctx.setLineWidth(1.0)
            ctx.strokeEllipse(in: dotRect)
        }
    }
}
