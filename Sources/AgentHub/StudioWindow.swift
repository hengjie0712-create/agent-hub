import AppKit
import Foundation
import WebKit

/// Keeps the local Python `hub` HTTP server (127.0.0.1:17890) alive with version checks,
/// port conflict fallback, log redirection, and auto-restart self-healing.
@MainActor
final class DaemonManager {
    nonisolated static let port = 17890
    nonisolated static let baseURL = URL(string: "http://127.0.0.1:\(port)")!

    private(set) var activePort: Int = port
    private(set) var activeBaseURL: URL = baseURL
    var onBaseURLChanged: ((URL) -> Void)?

    private var ownedProcess: Process?
    private var starting = false
    private var lastAutoRestartAt: Date = .distantPast
    private var stderrLogHandle: FileHandle?

    private struct HealthDTO: Decodable {
        let ok: Bool?
        let service: String?
        let version: String?
        let pid: Int?
        let port: Int?
    }

    private func expectedVersion() -> String? {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return nil }
        return Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String
    }

    private func authToken() -> String? {
        let envDir = ProcessInfo.processInfo.environment["AGENTHUB_DATA_DIR"]
        let baseDir: URL
        if let envDir, !envDir.isEmpty {
            baseDir = URL(fileURLWithPath: (envDir as NSString).expandingTildeInPath)
        } else {
            baseDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".agenthub")
        }
        let tokenURL = baseDir.appendingPathComponent("auth.token")
        guard let raw = try? String(contentsOf: tokenURL, encoding: .utf8) else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    func ensureAliveIfDisconnected() async -> Bool {
        let now = Date()
        guard now.timeIntervalSince(lastAutoRestartAt) >= 15.0 else { return false }
        lastAutoRestartAt = now
        return await ensureRunning()
    }

    func ensureRunning() async -> Bool {
        let probe = await probeHealth(at: activeBaseURL)
        if let health = probe.health, health.ok == true {
            let isHub = (health.service == nil || health.service == "agent-hub")
            if isHub {
                if let wantVer = expectedVersion(), let gotVer = health.version, !gotVer.isEmpty, gotVer != wantVer {
                    NSLog("[AgentHub] daemon version mismatch (running %@, expected %@), restarting...", gotVer, wantVer)
                    await requestShutdown(at: activeBaseURL)
                    for _ in 0..<15 {
                        try? await Task.sleep(nanoseconds: 200_000_000)
                        if await probeHealth(at: activeBaseURL).statusCode == nil { break }
                    }
                } else {
                    return true
                }
            } else {
                // Another non-AgentHub process occupies this port; find a free port.
                if let freePort = findFreePort(from: Self.port + 1, through: Self.port + 20) {
                    activePort = freePort
                    activeBaseURL = URL(string: "http://127.0.0.1:\(freePort)")!
                    onBaseURLChanged?(activeBaseURL)
                    NSLog("[AgentHub] port %d occupied by foreign service, falling back to %d", Self.port, freePort)
                }
            }
        } else if probe.statusCode != nil {
            // Foreign server answered non-200 on default port -> fallback
            if let freePort = findFreePort(from: Self.port + 1, through: Self.port + 20) {
                activePort = freePort
                activeBaseURL = URL(string: "http://127.0.0.1:\(freePort)")!
                onBaseURLChanged?(activeBaseURL)
                NSLog("[AgentHub] port %d occupied (HTTP %d), falling back to %d", Self.port, probe.statusCode ?? 0, freePort)
            }
        }

        guard !starting else {
            for _ in 0..<20 {
                try? await Task.sleep(nanoseconds: 200_000_000)
                if await probeHealth(at: activeBaseURL).health?.ok == true { return true }
            }
            return false
        }
        starting = true
        defer { starting = false }

        guard let python = locatePython(), let hubParent = locateHubParent() else {
            NSLog("[AgentHub] could not locate python3 or hub package directory")
            return false
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: python)
        proc.arguments = ["-m", "hub", "serve", "--host", "127.0.0.1", "--port", String(activePort)]

        var env = ProcessInfo.processInfo.environment
        let prevPP = env["PYTHONPATH"] ?? ""
        env["PYTHONPATH"] = prevPP.isEmpty ? hubParent : "\(hubParent):\(prevPP)"
        if let exe = Bundle.main.executablePath {
            env["AGENTHUB_BIN"] = exe
        }
        env["AGENTHUB_DISABLE_OSASCRIPT"] = "1"
        env["AGENTHUB_ALLOW_PORT_FALLBACK"] = "0"
        proc.environment = env
        proc.standardInput = FileHandle.nullDevice
        let logHandle = openDaemonStderrLog()
        proc.standardOutput = logHandle ?? FileHandle.nullDevice
        proc.standardError = logHandle ?? FileHandle.nullDevice
        stderrLogHandle = logHandle

        do {
            try proc.run()
            ownedProcess = proc
            NSLog("[AgentHub] started hub daemon (pid %d) on port %d from %@", proc.processIdentifier, activePort, hubParent)
        } catch {
            NSLog("[AgentHub] failed to launch hub daemon: %@", error.localizedDescription)
            return false
        }

        for _ in 0..<30 {
            try? await Task.sleep(nanoseconds: 160_000_000)
            if await probeHealth(at: activeBaseURL).health?.ok == true { return true }
        }
        return false
    }

    func shutdown() {
        if let proc = ownedProcess, proc.isRunning {
            proc.terminate()
            ownedProcess = nil
        }
        try? stderrLogHandle?.close()
        stderrLogHandle = nil
    }

    private func openDaemonStderrLog() -> FileHandle? {
        let fm = FileManager.default
        let logDir = fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/AgentHub", isDirectory: true)
        try? fm.createDirectory(at: logDir, withIntermediateDirectories: true)
        let logURL = logDir.appendingPathComponent("daemon-stderr.log")
        if let attrs = try? fm.attributesOfItem(atPath: logURL.path),
           let size = attrs[.size] as? NSNumber, size.int64Value > 5 * 1024 * 1024 {
            try? Data().write(to: logURL)
        }
        if !fm.fileExists(atPath: logURL.path) {
            fm.createFile(atPath: logURL.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        guard let fh = try? FileHandle(forWritingTo: logURL) else { return nil }
        _ = try? fh.seekToEnd()
        return fh
    }

    private func requestShutdown(at base: URL) async {
        var req = URLRequest(url: base.appendingPathComponent("api/daemon/shutdown"))
        req.httpMethod = "POST"
        req.timeoutInterval = 2.0
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let tok = authToken() {
            req.setValue(tok, forHTTPHeaderField: "X-AgentHub-Token")
        }
        req.httpBody = Data("{}".utf8)
        _ = try? await URLSession.shared.data(for: req)
    }

    private func findFreePort(from start: Int, through end: Int) -> Int? {
        for p in start...end {
            var addr = sockaddr_in()
            addr.sin_family = sa_family_t(AF_INET)
            addr.sin_port = in_port_t(p).bigEndian
            addr.sin_addr.s_addr = inet_addr("127.0.0.1")
            let sock = Darwin.socket(AF_INET, SOCK_STREAM, 0)
            if sock < 0 { continue }
            defer { Darwin.close(sock) }
            let bound = withUnsafePointer(to: &addr) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    Darwin.bind(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
            if bound == 0 { return p }
        }
        return nil
    }

    private func probeHealth(at base: URL) async -> (health: HealthDTO?, statusCode: Int?) {
        var req = URLRequest(url: base.appendingPathComponent("api/health"))
        req.timeoutInterval = 1.0
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode
            if code == 200, let dto = try? JSONDecoder().decode(HealthDTO.self, from: data) {
                return (dto, code)
            }
            return (nil, code)
        } catch {
            return (nil, nil)
        }
    }

    private func hasCommandLineTools() -> Bool {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
        proc.arguments = ["-p"]
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
            return proc.terminationStatus == 0
        } catch {
            return false
        }
    }

    private func locatePython() -> String? {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser.path

        // 1. Bundled standalone Python inside .app/Contents/Resources/python/bin/python3
        if let res = Bundle.main.resourcePath {
            let bundled = "\(res)/python/bin/python3"
            if fm.isExecutableFile(atPath: bundled) { return bundled }
        }

        if let override = ProcessInfo.processInfo.environment["AGENTHUB_PYTHON"], fm.isExecutableFile(atPath: override) {
            return override
        }

        // 2. Dynamic uv-managed Python lookup (newest Python 3.x first).
        let uvDir = URL(fileURLWithPath: "\(home)/.local/share/uv/python")
        if let items = try? fm.contentsOfDirectory(atPath: uvDir.path) {
            for name in items.sorted(by: >) where name.hasPrefix("cpython-3.") {
                let binDir = uvDir.appendingPathComponent(name).appendingPathComponent("bin")
                if let bins = try? fm.contentsOfDirectory(atPath: binDir.path) {
                    if let match = bins.sorted(by: >).first(where: { $0.hasPrefix("python3") && !$0.hasSuffix("-config") }) {
                        let cand = binDir.appendingPathComponent(match).path
                        if fm.isExecutableFile(atPath: cand) { return cand }
                    }
                }
            }
        }

        // 3. Homebrew / local Python, then /usr/bin/python3 only when CLT is installed (avoids popup stub).
        for sys in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3"] {
            if fm.isExecutableFile(atPath: sys) { return sys }
        }
        if fm.isExecutableFile(atPath: "/usr/bin/python3") && hasCommandLineTools() {
            return "/usr/bin/python3"
        }
        return nil
    }

    private func locateHubParent() -> String? {
        let fm = FileManager.default

        if let override = ProcessInfo.processInfo.environment["AGENTHUB_HOME"], fm.fileExists(atPath: "\(override)/hub") {
            return override
        }
        if let res = Bundle.main.resourcePath {
            let bundled = (res as NSString).appendingPathComponent("hub")
            if fm.fileExists(atPath: bundled) { return res }
        }

        // When running a bare binary under .build/, walk ancestor directories to find the repo's hub/.
        if let exePath = Bundle.main.executablePath {
            var dir = URL(fileURLWithPath: exePath).deletingLastPathComponent()
            for _ in 0..<8 {
                let candidate = dir.appendingPathComponent("hub").path
                if fm.fileExists(atPath: "\(candidate)/__init__.py") {
                    return dir.path
                }
                let parent = dir.deletingLastPathComponent()
                if parent.path == dir.path { break }
                dir = parent
            }
        }

        let cwd = fm.currentDirectoryPath
        if fm.fileExists(atPath: "\(cwd)/hub/__init__.py") { return cwd }
        return nil
    }
}

/// Weak proxy preventing WKUserContentController from retaining StudioWindowController.
private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

/// Resizable Dock-accessible desktop Studio window hosting the offline `WKWebView` dashboard.
@MainActor
final class StudioWindowController: NSObject, NSWindowDelegate, WKScriptMessageHandler {
    private static let messageHandlerName = "agentHub"

    private let daemon: DaemonManager
    private var window: NSWindow?
    private var webView: WKWebView?
    private var hasLoadedOnce = false

    init(daemon: DaemonManager) {
        self.daemon = daemon
        super.init()
    }

    var isVisible: Bool { window?.isVisible ?? false }
    var isKeyWindow: Bool { window?.isKeyWindow ?? false }

    func show() {
        ensureWindow()
        guard let window else { return }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        if !hasLoadedOnce {
            loadStudio()
        }
    }

    func hide() {
        window?.orderOut(nil)
    }

    /// Gives Studio JS first chance to dismiss open modals/drawers on Esc; hides window otherwise.
    func handleEscape() {
        guard let webView, hasLoadedOnce else {
            hide()
            return
        }
        let script = "(function(){ return (typeof window.__agentHubHandleEsc === 'function') ? Boolean(window.__agentHubHandleEsc()) : false; })()"
        webView.evaluateJavaScript(script) { [weak self] result, error in
            Task { @MainActor in
                if let handled = result as? Bool, handled, error == nil {
                    return
                }
                // Note: if JS itself called webkit.messageHandlers.agentHub.postMessage("close"),
                // calling hide() here is idempotent.
                self?.hide()
            }
        }
    }

    // MARK: WKScriptMessageHandler

    nonisolated func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        MainActor.assumeIsolated {
            if let action = message.body as? String {
                if action == "close" { self.hide() }
                return
            }
            guard let dict = message.body as? [String: Any],
                  let action = dict["action"] as? String else { return }
            if action == "close" {
                self.hide()
            } else if action == "theme", let mode = dict["value"] as? String {
                self.applyTheme(mode)
            } else if action == "pickDirectory" {
                let target = (dict["target"] as? String) ?? "lc-cwd"
                let initialPath = dict["initialPath"] as? String
                self.pickDirectory(target: target, initialPath: initialPath)
            }
        }
    }

    private func pickDirectory(target: String, initialPath: String?) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.prompt = "选择项目目录"
        panel.message = "选择要派发给 Agent 的本地项目目录"

        if let raw = initialPath?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty {
            let expanded = (raw as NSString).expandingTildeInPath
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir), isDir.boolValue {
                panel.directoryURL = URL(fileURLWithPath: expanded, isDirectory: true)
            }
        }

        let handleChoice: (NSApplication.ModalResponse) -> Void = { [weak self] response in
            guard response == .OK, let url = panel.url else { return }
            Task { @MainActor in
                guard let self, let webView = self.webView else { return }
                let enc = JSONEncoder()
                guard let pathData = try? enc.encode(url.path),
                      let targetData = try? enc.encode(target),
                      let pathJSON = String(data: pathData, encoding: .utf8),
                      let targetJSON = String(data: targetData, encoding: .utf8) else { return }
                let js = "window.AgentHubApp && window.AgentHubApp.onNativeDirectoryPicked(\(pathJSON), \(targetJSON));"
                webView.evaluateJavaScript(js, completionHandler: nil)
            }
        }

        if let window {
            panel.beginSheetModal(for: window, completionHandler: handleChoice)
        } else {
            let resp = panel.runModal()
            handleChoice(resp)
        }
    }

    private func applyTheme(_ mode: String) {
        guard let window else { return }
        switch mode {
        case "dark":
            window.appearance = NSAppearance(named: .darkAqua)
            window.backgroundColor = NSColor(red: 0.051, green: 0.067, blue: 0.090, alpha: 1.0)
        case "light":
            window.appearance = NSAppearance(named: .aqua)
            window.backgroundColor = NSColor(red: 0.957, green: 0.961, blue: 0.969, alpha: 1.0)
        default:
            window.appearance = nil
            window.backgroundColor = .windowBackgroundColor
        }
    }

    // MARK: Window setup

    private func ensureWindow() {
        if window != nil { return }
        let frame = NSRect(x: 0, y: 0, width: 1240, height: 800)
        let win = NSWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        win.title = "Agent Hub · 舰队总控工作台"
        win.appearance = nil
        win.backgroundColor = .windowBackgroundColor
        win.minSize = NSSize(width: 920, height: 600)
        win.center()
        win.delegate = self
        win.isReleasedWhenClosed = false

        let contentController = WKUserContentController()
        contentController.add(WeakScriptMessageHandler(self), name: Self.messageHandlerName)

        let config = WKWebViewConfiguration()
        config.userContentController = contentController

        let wv = WKWebView(frame: frame, configuration: config)
        wv.autoresizingMask = [.width, .height]
        win.contentView = wv

        window = win
        webView = wv
    }

    private func loadStudio() {
        guard let webView else { return }
        webView.loadHTMLString(
            """
            <!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
            <style>
              :root{color-scheme:light dark;--bg:#f4f5f7;--fg:#475569;--sk1:rgba(15,23,42,.06);--sk2:rgba(15,23,42,.12)}
              @media(prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#8b949e;--sk1:rgba(148,163,184,.08);--sk2:rgba(148,163,184,.18)}}
              body{font-family:-apple-system,sans-serif;margin:0;height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--fg)}
              .top{height:52px;border-bottom:1px solid var(--sk2);display:flex;align-items:center;padding:0 16px;font-size:13px}
              .wrap{flex:1;display:flex;gap:12px;padding:12px}
              .side{width:248px;display:flex;flex-direction:column;gap:8px}
              .main{flex:1;display:flex;flex-direction:column;gap:12px}
              .sk{border-radius:10px;background:linear-gradient(90deg,var(--sk1) 25%,var(--sk2) 50%,var(--sk1) 75%);background-size:200% 100%;animation:s 1.3s ease-in-out infinite}
              @keyframes s{0%{background-position:200% 0}100%{background-position:-200% 0}}
            </style>
            </head><body>
              <div class="top">正在连接 Agent Hub v0.8 总控引擎…</div>
              <div class="wrap">
                <div class="side"><div class="sk" style="height:52px"></div><div class="sk" style="height:52px"></div><div class="sk" style="height:52px"></div></div>
                <div class="main"><div class="sk" style="flex:1"></div><div class="sk" style="height:170px"></div></div>
              </div>
            </body></html>
            """,
            baseURL: nil
        )
        Task { @MainActor in
            let ok = await daemon.ensureRunning()
            if ok {
                hasLoadedOnce = true
                webView.load(URLRequest(url: daemon.activeBaseURL))
            } else {
                webView.loadHTMLString(
                    """
                    <!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
                    <style>
                      :root{color-scheme:light dark;--bg:#f4f5f7;--err:#dc2626;--fg:#475569}
                      @media(prefers-color-scheme:dark){:root{--bg:#0d1117;--err:#f87171;--fg:#8b949e}}
                      body{font-family:-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;color:var(--err);background:var(--bg);padding:24px;text-align:center;}
                      p{color:var(--fg)}
                    </style>
                    </head><body><div><h3>无法启动本地总控服务</h3><p>请确认 Python 3 可用，且 127.0.0.1:\(daemon.activePort) 未被其他程序占用。</p></div></body></html>
                    """,
                    baseURL: nil
                )
            }
        }
    }

    // Closing the Studio window hides it so the app stays resident in the Dock and Menu Bar.
    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }
}
