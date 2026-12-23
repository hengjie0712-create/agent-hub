import AppKit
import Foundation
import WebKit

/// Keeps the local Python `hub` HTTP server (127.0.0.1:17890) alive for the popover & Studio window.
@MainActor
final class DaemonManager {
    nonisolated static let port = 17890
    nonisolated static let baseURL = URL(string: "http://127.0.0.1:\(port)")!
    private static let healthURL = URL(string: "http://127.0.0.1:\(port)/api/health")!

    private var ownedProcess: Process?
    private var starting = false

    func ensureRunning() async -> Bool {
        if await isHealthy() { return true }
        guard !starting else {
            for _ in 0..<20 {
                try? await Task.sleep(nanoseconds: 200_000_000)
                if await isHealthy() { return true }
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
        proc.arguments = ["-m", "hub", "serve", "--host", "127.0.0.1", "--port", String(Self.port)]

        var env = ProcessInfo.processInfo.environment
        let prevPP = env["PYTHONPATH"] ?? ""
        env["PYTHONPATH"] = prevPP.isEmpty ? hubParent : "\(hubParent):\(prevPP)"
        if let exe = Bundle.main.executablePath {
            env["AGENTHUB_BIN"] = exe
        }
        proc.environment = env
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice

        do {
            try proc.run()
            ownedProcess = proc
            NSLog("[AgentHub] started hub daemon (pid %d) from %@", proc.processIdentifier, hubParent)
        } catch {
            NSLog("[AgentHub] failed to launch hub daemon: %@", error.localizedDescription)
            return false
        }

        for _ in 0..<25 {
            try? await Task.sleep(nanoseconds: 160_000_000)
            if await isHealthy() { return true }
        }
        return false
    }

    func shutdown() {
        guard let proc = ownedProcess, proc.isRunning else { return }
        proc.terminate()
        ownedProcess = nil
    }

    private func isHealthy() async -> Bool {
        var req = URLRequest(url: Self.healthURL)
        req.timeoutInterval = 1.0
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }

    private func locatePython() -> String? {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser.path

        if let override = ProcessInfo.processInfo.environment["AGENTHUB_PYTHON"], fm.isExecutableFile(atPath: override) {
            return override
        }

        // Dynamic uv-managed Python lookup (newest Python 3.x first).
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

        // Check Homebrew, local, and system paths.
        for sys in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"] {
            if fm.isExecutableFile(atPath: sys) { return sys }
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
            }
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
              <div class="top">正在连接 Agent Hub v0.6 总控引擎…</div>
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
                webView.load(URLRequest(url: DaemonManager.baseURL))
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
                    </head><body><div><h3>无法启动本地总控服务</h3><p>请确认 Python 3 可用，且 127.0.0.1:\(DaemonManager.port) 未被其他程序占用。</p></div></body></html>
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
