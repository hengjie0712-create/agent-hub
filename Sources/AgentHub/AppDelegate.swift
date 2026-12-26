import AppKit
import Combine
import SwiftUI
import UserNotifications
import AgentHubCore

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate, UNUserNotificationCenterDelegate {
    private enum PopoverAnchor {
        case statusItem
        case pet
    }

    private let model = AppModel()
    private let daemon = DaemonManager()
    private lazy var companion = CompanionStore(
        baseURLProvider: { [weak self] in self?.daemon.activeBaseURL ?? DaemonManager.baseURL },
        tokenProvider: { [weak self] in self?.model.hubAuthToken() },
        onHotKeyChanged: { [weak self] preset in self?.registerPrimaryHotKey(preset: preset) }
    )
    private lazy var studio = StudioWindowController(daemon: daemon)
    private var petController: PetWindowController?
    private var statusItem: NSStatusItem!
    private let popover = NSPopover()
    private var hotKey: HotKey?
    private var dockHotKey: HotKey?
    private var previousFrontmostApp: NSRunningApplication?
    private var keyMonitor: Any?
    private var observers: [NSObjectProtocol] = []
    private var cancellables: Set<AnyCancellable> = []
    private var hubPollTimer: Timer?
    private var currentPollInterval: TimeInterval = 0
    private var notificationsEnabled = false

    private lazy var idleStatusImage: NSImage = Self.makeMenubarIcon(active: false)
    private lazy var activeStatusImage: NSImage = Self.makeMenubarIcon(active: true)

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        configureMainMenu()
        configureStatusItem()
        configurePopover()
        configurePet()
        installKeyMonitor()
        observeApps()
        observeModel()
        configureNotifications()

        daemon.onBaseURLChanged = { [weak self] newURL in
            self?.model.setBaseURL(newURL)
        }
        model.onCompanionMessageUpdate = { [weak self] dto in
            self?.companion.handleMessageUpdate(dto)
        }
        model.onCompanionReply = { [weak self] dto in
            self?.companion.handleReply(dto)
        }
        model.onProactiveInsight = { [weak self] dto in
            self?.companion.handleProactiveInsight(dto)
        }
        model.onShouldSuppressProactiveBubble = { [weak self] in
            self?.petController?.isAnotherAppFullscreen() ?? false
        }

        registerPrimaryHotKey(preset: companion.hotKeyPreset)
        dockHotKey = HotKey(keyCode: HotKey.space, modifiers: HotKey.option | HotKey.shift) { [weak self] in
            guard let self, self.model.petEnabled else { return }
            self.petController?.toggleDockPeek()
        }
        NSLog("[AgentHub] hotkey %@ registered: %@", companion.hotKeyPreset.label, model.hotKeyRegistered ? "yes" : "no (taken by another app?)")

        // Load local files immediately and boot the Hub daemon silently in the background.
        // Do NOT auto-open Studio window on launch — stay resident in menubar & Dock.
        Task { await model.refresh() }
        Task {
            _ = await daemon.ensureRunning()
            model.setBaseURL(daemon.activeBaseURL)
            await model.refreshHubState()
            await companion.refreshAll()
            model.startEventStream()
            scheduleHubPolling()
        }
        scheduleHubPolling()

        if CommandLine.arguments.contains("--show") {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in self?.showPopover() }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        studio.show()
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        hubPollTimer?.invalidate()
        hubPollTimer = nil
        model.stopEventStream()
        petController?.teardown()
        if let keyMonitor {
            NSEvent.removeMonitor(keyMonitor)
            self.keyMonitor = nil
        }
        daemon.shutdown()
    }

    // MARK: Main Menu

    private func configureMainMenu() {
        let mainMenu = NSMenu()

        // App Menu
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "Agent Hub")
        appMenu.addItem(withTitle: "隐藏 Agent Hub", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "隐藏其他", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "显示全部", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出 Agent Hub", action: #selector(quitAction), keyEquivalent: "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        // Edit Menu (enables ⌘Z/⌘X/⌘C/⌘V/⌘A in popover TextField and Studio WKWebView)
        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)

        // Window Menu
        let winItem = NSMenuItem()
        let winMenu = NSMenu(title: "窗口")
        winMenu.addItem(withTitle: "关闭窗口", action: #selector(closeActiveWindowAction), keyEquivalent: "w")
        winMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(.separator())
        winMenu.addItem(withTitle: "打开工作台窗口", action: #selector(showStudioAction), keyEquivalent: "o")
        winMenu.addItem(withTitle: "显示/隐藏桌面精灵", action: #selector(togglePetAction), keyEquivalent: "")
        winMenu.addItem(withTitle: "刷新", action: #selector(refreshAction), keyEquivalent: "r")
        winItem.submenu = winMenu
        mainMenu.addItem(winItem)

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = winMenu
    }

    // MARK: Keyboard Monitor

    private func installKeyMonitor() {
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self else { return event }
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            let isEscape = event.keyCode == 53
            let isCmdW = event.keyCode == 13 && flags == .command

            guard isEscape || isCmdW else { return event }

            if self.popover.isShown {
                self.closePopover()
                return nil
            }
            if isEscape && (self.petController?.isCompanionVisible == true) {
                self.petController?.hideCompanion(animated: true, force: true)
                return nil
            }
            if isEscape && self.model.petBubble != nil {
                self.model.dismissPetBubble()
                return nil
            }
            if self.studio.isVisible && self.studio.isKeyWindow {
                if isCmdW {
                    self.studio.hide()
                } else {
                    self.studio.handleEscape()
                }
                return nil
            }
            return event
        }
    }

    // MARK: Status item & #V5-B Singularity Template Icon

    private static func makeMenubarIcon(active: Bool) -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let image = NSImage(size: size, flipped: false) { rect in
            NSColor.labelColor.setFill()
            NSColor.labelColor.setStroke()

            // Map SVG [140, 884] (y down) into crisp 18x18 template bounds (y up).
            let pad: CGFloat = 1.15
            let span = rect.width - pad * 2
            func pt(_ x: CGFloat, _ y: CGFloat) -> NSPoint {
                NSPoint(
                    x: rect.minX + pad + ((x - 140.0) / 744.0) * span,
                    y: rect.maxY - pad - ((y - 140.0) / 744.0) * span
                )
            }

            // Central singularity core silhouette.
            let center = pt(512, 512)
            let coreR: CGFloat = active ? 3.4 : 3.05
            NSBezierPath(ovalIn: NSRect(x: center.x - coreR, y: center.y - coreR, width: coreR * 2, height: coreR * 2)).fill()

            // 6 satellite nodes matching #V5-B orbital rhythm & relative sizes.
            let nodes: [(x: CGFloat, y: CGFloat, r: CGFloat)] = [
                (637, 273, 1.55), // azure
                (764, 402, 0.98), // sky
                (646, 749, 1.38), // gold
                (399, 729, 0.98), // rose
                (264, 626, 1.25), // emerald
                (389, 320, 1.05), // coral
            ]
            for node in nodes {
                let p = pt(node.x, node.y)
                NSBezierPath(ovalIn: NSRect(x: p.x - node.r, y: p.y - node.r, width: node.r * 2, height: node.r * 2)).fill()
            }

            // Short crisp clockwise curved pull strokes from core toward each node.
            let arcs: [(CGPoint, CGPoint, CGPoint)] = [
                (pt(494, 412), pt(510, 354), pt(566, 312)),
                (pt(562, 420), pt(622, 386), pt(696, 386)),
                (pt(608, 550), pt(646, 608), pt(654, 678)),
                (pt(532, 612), pt(502, 668), pt(448, 708)),
                (pt(466, 604), pt(406, 638), pt(334, 640)),
                (pt(414, 478), pt(384, 424), pt(382, 366)),
            ]
            for (s, c, e) in arcs {
                let arm = NSBezierPath()
                arm.lineWidth = active ? 1.15 : 0.95
                arm.lineCapStyle = .round
                arm.move(to: s)
                arm.curve(to: e, controlPoint1: c, controlPoint2: c)
                arm.stroke()
            }
            return true
        }
        image.isTemplate = true
        image.accessibilityDescription = "Agent Hub"
        return image
    }

    private func configureStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        guard let button = statusItem.button else { return }
        button.image = idleStatusImage
        button.imagePosition = .imageLeading
        button.toolTip = "Agent Hub（⌥Space 呼出）"
        button.target = self
        button.action = #selector(statusItemClicked)
        // Fire on mouseDown to prevent transient NSPopover close-then-reopen double toggle.
        button.sendAction(on: [.leftMouseDown, .rightMouseDown])
    }

    private func updateStatusItemDisplay() {
        guard let button = statusItem.button else { return }
        button.image = model.activeRunsCount > 0 ? activeStatusImage : idleStatusImage

        if model.activeRunsCount > 0 {
            button.title = " ⚡\(model.activeRunsCount)"
        } else if model.watchdogRedCount > 0 {
            button.title = " 🔴\(model.watchdogRedCount)"
        } else if model.watchdogNotifyYellow && model.watchdogYellowCount > 0 {
            button.title = " 🟡\(model.watchdogYellowCount)"
        } else if model.cooldownCount > 0 {
            button.title = " ⚠\(model.readyExternalCount)"
        } else if model.readyExternalCount > 0 {
            button.title = " ●\(model.readyExternalCount)"
        } else {
            button.title = ""
        }

        var parts: [String] = ["Agent Hub"]
        if model.hubConnected {
            parts.append("CLI 就绪 \(model.readyExternalCount)")
            if model.activeRunsCount > 0 { parts.append("运行中 \(model.activeRunsCount)") }
            if model.watchdogRedCount > 0 { parts.append("上下文红灯 \(model.watchdogRedCount)") }
            else if model.watchdogNotifyYellow && model.watchdogYellowCount > 0 { parts.append("上下文黄灯 \(model.watchdogYellowCount)") }
            if model.cooldownCount > 0 { parts.append("冷却 \(model.cooldownCount)") }
            if let q = model.lowestQuotaPercent {
                parts.append(String(format: "最低剩余额度 %.0f%%", q))
            }
        } else {
            let runningGUI = model.agents.filter(\.running).count
            parts.append(runningGUI > 0 ? "桌面运行 \(runningGUI)" : "后台服务待连接")
        }
        let shortcut = model.hotKeyRegistered ? "(⌥Space)" : ""
        button.toolTip = parts.joined(separator: " · ") + (shortcut.isEmpty ? "" : " \(shortcut)")
    }

    @objc private func statusItemClicked() {
        if NSApp.currentEvent?.type == .rightMouseDown {
            showMenu()
        } else {
            togglePopover()
        }
    }

    private func showMenu() {
        let menu = NSMenu()
        menu.addItem(withTitle: "打开工作台窗口", action: #selector(showStudioAction), keyEquivalent: "o")
        menu.addItem(withTitle: "打开快捷浮层", action: #selector(showPopoverAction), keyEquivalent: "")
        menu.addItem(withTitle: model.petEnabled ? "隐藏桌面精灵" : "显示桌面精灵", action: #selector(togglePetAction), keyEquivalent: "")
        menu.addItem(withTitle: "刷新", action: #selector(refreshAction), keyEquivalent: "r")
        menu.addItem(.separator())
        menu.addItem(withTitle: "退出 Agent Hub", action: #selector(quitAction), keyEquivalent: "q")
        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    // MARK: Floating Singularity Pet & Companion

    private func registerPrimaryHotKey(preset: HotKeyPreset) {
        hotKey = nil
        guard let spec = preset.keySpec else {
            model.hotKeyRegistered = false
            return
        }
        hotKey = HotKey(keyCode: spec.keyCode, modifiers: spec.modifiers) { [weak self] in
            guard let self else { return }
            if self.model.petEnabled {
                self.petController?.toggleCompanion()
            } else {
                self.togglePopover(anchor: .statusItem)
            }
        }
        model.hotKeyRegistered = (hotKey != nil)
    }

    private func configurePet() {
        petController = PetWindowController(
            model: model,
            companion: companion,
            onSingleClick: { [weak self] in self?.petController?.toggleCompanion() },
            onDoubleClick: { [weak self] in
                self?.closePopover()
                self?.petController?.hideCompanion(animated: false, force: true)
                self?.studio.show()
            },
            onOpenMonitor: { [weak self] in
                self?.petController?.hideCompanion(animated: false, force: true)
                self?.showPopover(anchor: .statusItem)
            },
            onOpenStudio: { [weak self] in
                self?.closePopover()
                self?.petController?.hideCompanion(animated: false, force: true)
                self?.studio.show()
            },
            onRefresh: { [weak self] in self?.refreshAction() },
            onQuit: { [weak self] in self?.quitAction() },
            isPopoverShown: { [weak self] in self?.popover.isShown ?? false },
            closePopoverIfOpen: { [weak self] in
                guard let self, self.popover.isShown else { return false }
                self.closePopover()
                return true
            }
        )
    }

    @objc private func togglePetAction() {
        model.setPetEnabled(!model.petEnabled)
    }

    // MARK: Popover

    private func configurePopover() {
        popover.behavior = .transient
        popover.animates = true
        popover.delegate = self
        popover.contentSize = RootView.panelSize
        popover.contentViewController = NSHostingController(
            rootView: RootView(
                model: model,
                close: { [weak self] in self?.closePopover() },
                openStudio: { [weak self] in
                    self?.closePopover()
                    self?.studio.show()
                }
            ))
    }

    private func togglePopover(anchor: PopoverAnchor = .statusItem) {
        if popover.isShown {
            closePopover()
        } else if studio.isVisible && studio.isKeyWindow && anchor == .statusItem {
            studio.hide()
        } else {
            showPopover(anchor: anchor)
        }
    }

    private func closePopover() {
        if popover.isShown {
            popover.performClose(nil)
        }
    }

    @objc private func showPopoverAction() { showPopover(anchor: .statusItem) }

    @objc private func showStudioAction() {
        closePopover()
        studio.show()
    }

    @objc private func closeActiveWindowAction() {
        if popover.isShown {
            closePopover()
        } else if studio.isVisible && studio.isKeyWindow {
            studio.hide()
        } else {
            NSApp.keyWindow?.performClose(nil)
        }
    }

    private func showPopover(anchor: PopoverAnchor = .statusItem) {
        guard !popover.isShown else { return }
        if let front = NSWorkspace.shared.frontmostApplication,
           front.bundleIdentifier != Bundle.main.bundleIdentifier {
            previousFrontmostApp = front
        }
        model.dismissPetBubble()

        let resolvedTarget: (view: NSView, rect: NSRect, edge: NSRectEdge)?
        if anchor == .pet, model.petEnabled, let petAnchor = petController?.popoverAnchor() {
            resolvedTarget = petAnchor
        } else if let button = statusItem.button {
            resolvedTarget = (button, button.bounds, .minY)
        } else {
            resolvedTarget = nil
        }
        guard let target = resolvedTarget else { return }

        NSApp.activate(ignoringOtherApps: true)
        popover.show(relativeTo: target.rect, of: target.view, preferredEdge: target.edge)
        popover.contentViewController?.view.window?.makeKey()
    }

    func popoverDidClose(_ notification: Notification) {
        petController?.popoverDidClose()
        if !studio.isVisible, let prev = previousFrontmostApp, !prev.isTerminated {
            prev.activate()
        }
        previousFrontmostApp = nil
    }

    @objc private func refreshAction() {
        Task { await model.refreshAll(force: true) }
    }

    @objc private func quitAction() {
        NSApp.terminate(nil)
    }

    func popoverWillShow(_ notification: Notification) {
        model.refreshRunningState()
        Task { await model.refreshAll() }
    }

    // MARK: Background Hub Polling (5s active / 60s idle with SSE / 30s fallback)

    private func scheduleHubPolling() {
        let targetInterval: TimeInterval
        if model.activeRunsCount > 0 {
            targetInterval = 5.0
        } else if model.sseConnected {
            targetInterval = 60.0
        } else {
            targetInterval = 30.0
        }
        guard targetInterval != currentPollInterval || hubPollTimer == nil else { return }
        currentPollInterval = targetInterval
        hubPollTimer?.invalidate()
        hubPollTimer = Timer.scheduledTimer(withTimeInterval: targetInterval, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if !self.model.hubConnected {
                    if await self.daemon.ensureAliveIfDisconnected() {
                        self.model.setBaseURL(self.daemon.activeBaseURL)
                        self.model.startEventStream()
                    }
                }
                await self.model.refreshHubState()
                self.scheduleHubPolling()
            }
        }
    }

    // MARK: Observing

    private func observeApps() {
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didLaunchApplicationNotification, NSWorkspace.didTerminateApplicationNotification] {
            observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.model.refreshRunningState() }
            })
        }
    }

    private func observeModel() {
        Publishers.CombineLatest4(
            model.$activeRunsCount,
            model.$readyExternalCount,
            model.$cooldownCount,
            model.$lowestQuotaPercent
        )
        .receive(on: RunLoop.main)
        .sink { [weak self] _, _, _, _ in
            guard let self else { return }
            self.updateStatusItemDisplay()
            self.scheduleHubPolling()
        }
        .store(in: &cancellables)

        model.$hubConnected
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.updateStatusItemDisplay() }
            .store(in: &cancellables)

        model.$agents
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.updateStatusItemDisplay() }
            .store(in: &cancellables)

        Publishers.CombineLatest(model.$watchdogRedCount, model.$watchdogYellowCount)
            .receive(on: RunLoop.main)
            .sink { [weak self] _, _ in self?.updateStatusItemDisplay() }
            .store(in: &cancellables)

        model.$sseConnected
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.scheduleHubPolling() }
            .store(in: &cancellables)

        model.$pendingNotificationAlert
            .receive(on: RunLoop.main)
            .sink { [weak self] alert in
                guard let self, let alert else { return }
                self.deliverWatchdogNotification(alert)
                self.model.consumePendingNotification()
            }
            .store(in: &cancellables)
    }

    // MARK: Native macOS Notifications (guarded for .app bundle only)

    private func configureNotifications() {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { [weak self] granted, _ in
            Task { @MainActor in
                self?.notificationsEnabled = granted
            }
        }
    }

    private func deliverWatchdogNotification(_ alert: HubWatchdogTopAlertDTO) {
        guard notificationsEnabled, Bundle.main.bundleURL.pathExtension == "app" else { return }
        // Default single-channel routing: avoid duplicate banner when floating pet bubble handles it.
        if model.petEnabled && model.petNotificationChannel == .petBubbleOnly {
            return
        }
        let content = UNMutableNotificationContent()
        let isRed = alert.alert_level == "red"
        let tokK = Int((alert.context_tokens ?? 0) / 1000)
        content.title = "Antigravity \(isRed ? "红灯预警" : "黄灯提醒") (\(tokK)K tokens)"
        let proj = alert.project_name ?? ""
        let title = alert.title ?? String(alert.conversation_id.prefix(8))
        content.subtitle = proj.isEmpty ? title : "\(proj) · \(title)"
        let reason = alert.reasons?.first ?? "上下文水位偏高"
        let ho = (alert.handoff_ready == true) ? "交接单已备好，点击打开指挥舱一键交接" : "后台正在准备增量交接单"
        content.body = "\(reason)。\(ho)"
        content.sound = .default
        content.userInfo = ["conversation_id": alert.conversation_id, "level": alert.alert_level ?? "yellow"]

        let req = UNNotificationRequest(
            identifier: "agenthub.wd.\(alert.conversation_id).\(alert.alert_level ?? "y")",
            content: content,
            trigger: nil
        )
        UNUserNotificationCenter.current().add(req, withCompletionHandler: nil)
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        Task { @MainActor in
            self.studio.show()
        }
        completionHandler()
    }
}
