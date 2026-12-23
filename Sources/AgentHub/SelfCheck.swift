import AppKit
import AgentHubCore

/// `--selfcheck`: read every installed agent's local data once and print what was found.
/// Used to verify the adapters without opening the UI. Token counts are printed raw, so they can be
/// checked line by line against an independent query.
enum SelfCheck {
    static func run() {
        let home = FileManager.default.homeDirectoryForCurrentUser
        var failed = false
        setvbuf(stdout, nil, _IONBF, 0)

        for id in AgentID.displayOrder {
            let provider = AgentCatalog.provider(for: id, home: home)
            let started = Date()
            do {
                let sessions = try provider.loadSessions(limit: 200)
                let usage = try provider.loadUsage()
                let elapsed = Int(Date().timeIntervalSince(started) * 1000)
                print("✓ \(id.rawValue): \(sessions.count) 个会话, 运行中 \(sessions.filter(\.isActive).count) — \(elapsed)ms")
                for period in UsagePeriod.allCases {
                    let t = usage.totals(for: period)
                    var line = "    \(period.rawValue): calls=\(t.calls) in=\(t.input) cached=\(t.cached) cacheWrite=\(t.cacheWrite) out=\(t.output) reasoning=\(t.reasoning) unspecified=\(t.unspecified) total=\(t.total)"
                    if t.credits > 0 { line += String(format: " credits=%.2f", t.credits) }
                    if t.costUSD > 0 { line += String(format: " usd=%.2f", t.costUSD) }
                    print(line)
                }
                let lastUsed = usage.lastUsed.map { "上次使用 " + RelativeTime.string(from: $0) } ?? "从未使用"
                let windows = usage.windows.map { "\($0.label) \(NumberFormatting.percent($0.usedPercent))" }.joined(separator: ", ")
                print("    \(lastUsed), 配额 [\(windows)]")
                for note in usage.notes { print("    备注: \(note)") }
                for session in sessions.prefix(3) {
                    let title = session.title.count > 8 ? "\(session.title.prefix(8))…" : session.title
                    print("    · \(title) | \(session.project ?? "-") | \(RelativeTime.string(from: session.updatedAt)) | \(session.openURL == nil ? "仅切换" : "可直达")")
                }
            } catch {
                failed = true
                print("✗ \(id.rawValue): \(error)")
            }
        }
        if failed { exit(1) }

        // Second read through a fresh provider shows what the rollouts memo saves.
        let started = Date()
        let again = (try? AgentCatalog.provider(for: .codex, home: home).loadSessions(limit: 200))?.count ?? 0
        print("↻ codex 再次读取: \(again) 个会话 — \(Int(Date().timeIntervalSince(started) * 1000))ms")
    }
}
