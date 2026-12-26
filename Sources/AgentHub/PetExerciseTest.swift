import AppKit
import Foundation

/// Automated in-process AppKit GUI test suite verifying real `PetPanel` / `PetCompanionPanel`
/// window placement, Combine bindings, `NSAnimationContext`, `RunLoop` timers, and all 4
/// right-click dock/hover/pin actions without needing TCC Accessibility cursor control.
@MainActor
enum PetExerciseTest {
    private static let savedKeys = [
        "petEnabled",
        "petSkin",
        "petSize",
        "petDockEdge",
        "petHoverExpandCompanion",
        "petPosU",
        "petPosV",
        "petEdgeAutoHideSeededV09",
        "petClickToOpenSeededV091",
        "petSkinNestSeededV09",
    ]

    private static func pump(_ seconds: TimeInterval) {
        let deadline = Date().addingTimeInterval(seconds)
        while Date() < deadline {
            RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.02))
        }
    }

    private static func expect(_ condition: @autoclosure () -> Bool, _ message: String) {
        if !condition() {
            fputs("FAIL: \(message)\n", stderr)
            exit(1)
        }
    }

    static func run() {
        let defaults = UserDefaults.standard
        var backup: [String: Any?] = [:]
        for key in savedKeys {
            backup[key] = defaults.object(forKey: key)
        }
        defer {
            for (key, value) in backup {
                if let value {
                    defaults.set(value, forKey: key)
                } else {
                    defaults.removeObject(forKey: key)
                }
            }
            defaults.synchronize()
        }

        // Seed clean starting state (free-floating center)
        defaults.set(true, forKey: "petEnabled")
        defaults.set(true, forKey: "petEdgeAutoHideSeededV09")
        defaults.set(true, forKey: "petClickToOpenSeededV091")
        defaults.set(true, forKey: "petSkinNestSeededV09")
        defaults.set(PetSkin.nest.rawValue, forKey: "petSkin")
        defaults.set(PetSizePreset.standard.rawValue, forKey: "petSize")
        defaults.set(PetDockEdge.none.rawValue, forKey: "petDockEdge")
        defaults.set(false, forKey: "petHoverExpandCompanion")
        defaults.set(0.5, forKey: "petPosU")
        defaults.set(0.5, forKey: "petPosV")

        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)

        let model = AppModel()
        let companion = CompanionStore(baseURLProvider: { DaemonManager.baseURL }, tokenProvider: { nil })
        var fakeCursor = NSPoint(x: 700, y: 450)

        let controller = PetWindowController(
            model: model,
            companion: companion,
            onSingleClick: {},
            onDoubleClick: {},
            onOpenMonitor: {},
            onOpenStudio: {},
            onRefresh: {},
            onQuit: {},
            isPopoverShown: { false },
            closePopoverIfOpen: { false }
        )
        controller.cursorLocationProvider = { fakeCursor }
        defer { controller.teardown() }

        let vf = controller.debugVisibleFrame
        let fullFrame = controller.debugScreenFrame
        let farAway = NSPoint(x: vf.minX + 100, y: vf.midY)
        fakeCursor = farAway
        pump(0.25)

        // Test 1: 贴右下角自动隐藏 (must tuck immediately & NOT bounce back via Combine sink)
        fakeCursor = NSPoint(x: controller.debugPetFrame.midX, y: controller.debugPetFrame.midY)
        controller.debugTriggerMenuDockBottomRight()
        pump(0.45)
        let f1 = controller.debugPetFrame
        expect(model.petDockEdge == .right, "T1: expected petDockEdge == .right, got \(model.petDockEdge)")
        expect(controller.debugIsDockedTucked, "T1: expected tucked after dockToBottomRightAutoHide")
        expect(f1.maxX > vf.maxX + 20, "T1: expected tucked frame past right edge (maxX=\(f1.maxX), vf.maxX=\(vf.maxX))")
        expect(f1.minY >= fullFrame.minY - 20 && f1.maxY <= vf.maxY, "T1: expected pet near physical bottom-right without clipping off-screen (minY=\(f1.minY), maxY=\(f1.maxY), full.minY=\(fullFrame.minY), vf.maxY=\(vf.maxY))")
        expect(!controller.isCompanionVisible, "T1: expected companion closed after dockToBottomRightAutoHide")
        expect(controller.debugCheckStates().dockBottomRightOn, "T1: expected dockBottomRightOn checkmark true")
        print("✓ Test 1 passed: 贴右下角自动隐藏 (no Combine bounce, frame=\(f1))")

        // Test 2: Docked hover peeks pet WITHOUT auto-opening dialog; click opens it; closing + exit re-tucks
        controller.debugClearHoverGrace()
        let peekPoint = NSPoint(x: vf.maxX - 10, y: f1.midY)
        fakeCursor = peekPoint
        controller.debugSimulatePetHover(true)
        pump(0.55)
        let f2 = controller.debugPetFrame
        expect(!controller.debugIsDockedTucked, "T2: expected untucked on hover")
        expect(f2.maxX <= vf.maxX + 1.5, "T2: expected fully onscreen on hover (maxX=\(f2.maxX), vf.maxX=\(vf.maxX))")
        expect(!controller.isCompanionVisible, "T2: expected companion NOT to auto-open on hover by default")

        // Click opens companion and keeps it open until explicitly closed (does not auto-hide when docked)
        controller.toggleCompanion()
        pump(0.35)
        expect(controller.isCompanionVisible, "T2: expected companion opened on click")
        fakeCursor = farAway
        controller.debugSimulatePetHover(false)
        pump(1.0)
        expect(controller.isCompanionVisible, "T2: expected click-opened companion to stay open until dismissed")
        controller.toggleCompanion()
        pump(0.30)
        expect(!controller.isCompanionVisible, "T2: expected companion closed on second click")

        // Exact old deadlock: mouseExited fires 1px outside pet frame, then cursor moves away -> re-tucks
        fakeCursor = NSPoint(x: f2.minX - 1, y: f2.midY)
        controller.debugSimulatePetHover(false)
        fakeCursor = farAway
        pump(1.15)
        expect(!controller.isCompanionVisible, "T2: expected companion closed after exit")
        expect(controller.debugIsDockedTucked, "T2: expected pet re-tucked after exit")
        expect(controller.debugPetFrame.maxX > vf.maxX + 20, "T2: expected tucked frame past right edge after exit")
        print("✓ Test 2 passed: 默认悬停仅探出桌宠不弹窗，点击打开，移开后自动贴边 (no 1px hotzone deadlock)")

        // Test 3: Opt-in hover-expand toggle while free-floating (petDockEdge == .none)
        controller.debugTriggerMenuToggleDock()
        pump(0.45)
        expect(model.petDockEdge == .none, "T3: expected petDockEdge == .none after undock")
        expect(!controller.debugIsDockedTucked, "T3: expected untucked after undock")
        let f3 = controller.debugPetFrame
        expect(f3.maxX <= vf.maxX + 1.0 && f3.minX >= vf.minX - 1.0, "T3: expected free-floating pet strictly onscreen (frame=\(f3), vf=\(vf))")

        expect(!controller.debugCheckStates().hoverExpandOn, "T3: precondition hoverExpandOn false")
        fakeCursor = NSPoint(x: f3.midX, y: f3.midY)
        controller.debugSimulatePetHover(true)
        pump(0.50)
        expect(!controller.isCompanionVisible, "T3: expected companion to stay closed when hover-expand disabled")

        controller.debugTriggerMenuToggleHoverExpand()
        expect(controller.debugCheckStates().hoverExpandOn, "T3: expected hoverExpandOn true after toggle")
        fakeCursor = NSPoint(x: f3.midX, y: f3.midY)
        controller.debugSimulatePetHover(true)
        pump(0.50)
        expect(controller.isCompanionVisible, "T3: expected free-floating hover to auto-expand when enabled")

        fakeCursor = farAway
        controller.debugSimulatePetHover(false)
        pump(1.15)
        expect(!controller.isCompanionVisible, "T3: expected auto-expanded companion to auto-hide after exit")

        controller.debugTriggerMenuToggleHoverExpand()
        expect(!controller.debugCheckStates().hoverExpandOn, "T3: expected hoverExpandOn restored false")
        fakeCursor = farAway
        print("✓ Test 3 passed: 可选开启悬停自动展开 + 默认点击打开切换生效")

        // Test 4: 固定当前浮窗 / 取消固定浮窗 (even when companion starts closed)
        expect(!controller.isCompanionVisible, "T4: precondition companion closed")
        controller.debugTriggerMenuTogglePin()
        pump(0.40)
        expect(companion.isPinned, "T4: expected isPinned true")
        expect(controller.isCompanionVisible, "T4: expected pin action to open companion when closed")
        expect(controller.debugCheckStates().pinOn, "T4: expected pinOn checkmark true")
        fakeCursor = farAway
        pump(1.15)
        expect(controller.isCompanionVisible, "T4: expected pinned companion to stay open with cursor away")

        controller.debugTriggerMenuTogglePin()
        pump(1.15)
        expect(!companion.isPinned, "T4: expected isPinned false after unpin")
        expect(!controller.debugCheckStates().pinOn, "T4: expected pinOn checkmark false")
        expect(controller.isCompanionVisible, "T4: expected unpinned manually-opened companion to stay open in click-to-open mode until dismissed")
        controller.toggleCompanion()
        pump(0.30)
        expect(!controller.isCompanionVisible, "T4: expected companion closed when dismissed")
        print("✓ Test 4 passed: 固定当前浮窗 (未开自动打开/保持常驻/取消固定后保持点击模式直到关闭)")

        // Test 5: 贴边半隐藏 & 取消贴边 (single clean animation, zero race)
        expect(model.petDockEdge == .none, "T5: precondition undocked")
        controller.debugTriggerMenuToggleDock()
        pump(0.45)
        expect(model.petDockEdge != .none, "T5: expected docked edge set")
        expect(controller.debugIsDockedTucked, "T5: expected tucked immediately after toggleDockPeek")
        expect(controller.debugCheckStates().dockOn, "T5: expected dockOn checkmark true")
        let f5t = controller.debugPetFrame
        expect(f5t.maxX > vf.maxX + 20 || f5t.minX < vf.minX - 20, "T5: expected tucked past edge (frame=\(f5t))")

        controller.debugTriggerMenuToggleDock()
        pump(0.45)
        expect(model.petDockEdge == .none, "T5: expected undocked")
        expect(!controller.debugIsDockedTucked, "T5: expected untucked")
        expect(!controller.debugCheckStates().dockOn, "T5: expected dockOn checkmark false")
        let f5u = controller.debugPetFrame
        expect(f5u.minX >= vf.minX - 1.0 && f5u.maxX <= vf.maxX + 1.0, "T5: expected fully onscreen after undock (frame=\(f5u))")
        print("✓ Test 5 passed: 贴边半隐藏 / 取消贴边")

        // Test 6: Right-click menu tracking lifecycle (zero bounce / stuck hover)
        let nc = NotificationCenter.default
        nc.post(name: NSMenu.didBeginTrackingNotification, object: nil)
        fakeCursor = NSPoint(x: f5u.midX, y: f5u.midY)
        controller.debugTriggerMenuDockBottomRight()
        nc.post(name: NSMenu.didEndTrackingNotification, object: nil)
        fakeCursor = farAway
        pump(1.15)
        expect(model.petDockEdge == .right, "T6: expected right dock")
        expect(controller.debugIsDockedTucked, "T6: expected tucked with zero bounce after menu close")
        expect(!controller.isCompanionVisible, "T6: expected companion closed after menu close")
        print("✓ Test 6 passed: 右键菜单收起后无回弹/无卡死")

        // Test 7: Dragging all the way down past visibleFrame (Dock strip) to screen bottom
        controller.debugTriggerMenuToggleDock()
        pump(0.45)
        expect(model.petDockEdge == .none, "T7: precondition undocked")
        controller.debugSimulateDrag(dx: 0, dy: -800)
        pump(0.45)
        let f7 = controller.debugPetFrame
        let expectedMinY = fullFrame.minY - max(0, (f7.height - model.petSize.visualSize) * 0.5 - 4.0)
        expect(abs(f7.minY - expectedMinY) <= 2.0, "T7: expected pet to reach screen bottom (minY=\(f7.minY), expected=\(expectedMinY))")
        if vf.minY > fullFrame.minY + 10 {
            expect(f7.minY < vf.minY, "T7: expected pet to drag below visibleFrame.minY into Dock row (minY=\(f7.minY), vf.minY=\(vf.minY))")
        }
        print("✓ Test 7 passed: 支持拖至屏幕最底部（含程序坞两侧区域，minY=\(f7.minY)）")

        // Test 8: Explicit close / toggle while cursor is inside hotzone or pinned
        fakeCursor = NSPoint(x: controller.debugPetFrame.midX, y: controller.debugPetFrame.midY)
        controller.toggleCompanion()
        pump(0.35)
        expect(controller.isCompanionVisible, "T8: expected companion opened on single click while cursor on pet")
        controller.toggleCompanion()
        pump(0.35)
        expect(!controller.isCompanionVisible, "T8: expected companion closed on second click while cursor still on pet")

        controller.toggleCompanion()
        pump(0.35)
        let cFrame = controller.debugCompanionFrame
        fakeCursor = NSPoint(x: cFrame.maxX - 18, y: cFrame.maxY - 18)
        controller.hideCompanion(animated: true, force: true)
        pump(0.35)
        expect(!controller.isCompanionVisible, "T8: expected companion closed when clicking X inside panel hotzone")

        companion.isPinned = true
        controller.showCompanion(activateApp: false)
        pump(0.35)
        expect(controller.isCompanionVisible, "T8: expected pinned companion visible")
        controller.hideCompanion(animated: true, force: true)
        pump(0.35)
        expect(!controller.isCompanionVisible, "T8: expected pinned companion closed on explicit close")
        companion.isPinned = false
        print("✓ Test 8 passed: 鼠标在热区/浮窗内或固定状态下，单击桌宠/点×都能可靠关闭且不回弹")

        print("ALL 8 PET GUI EXERCISE TESTS PASSED")
    }
}
