import AppKit
import Foundation
import AgentHubCore

/// `--status-json`: prints normalized local session & usage data for all registered agents as JSON
/// on stdout, and atomically refreshes `~/.agenthub/native-snapshot.json` so Python reads it in <1ms.
enum StatusJSON {
    struct TotalsDTO: Encodable, Sendable {
        let calls: Int
        let input: Int
        let cached: Int
        let cacheWrite: Int
        let output: Int
        let reasoning: Int
        let unspecified: Int
        let total: Int
        let credits: Double
        let costUSD: Double

        init(_ t: TokenTotals) {
            calls = t.calls
            input = t.input
            cached = t.cached
            cacheWrite = t.cacheWrite
            output = t.output
            reasoning = t.reasoning
            unspecified = t.unspecified
            total = t.total
            credits = t.credits
            costUSD = t.costUSD
        }
    }

    struct QuotaWindowDTO: Encodable, Sendable {
        let label: String
        let usedPercent: Double
        let resetsAt: String?
    }

    struct UsageDTO: Encodable, Sendable {
        let fiveHour: TotalsDTO
        let today: TotalsDTO
        let week: TotalsDTO
        let month: TotalsDTO
        let calendarMonth: TotalsDTO
        let all: TotalsDTO
        let lastUsed: String?
        let windows: [QuotaWindowDTO]
        let notes: [String]
    }

    struct SessionDTO: Encodable, Sendable {
        let sessionID: String
        let title: String
        let project: String?
        let updatedAt: String
        let isActive: Bool
        let openURL: String?
    }

    struct AgentDTO: Encodable, Sendable {
        let id: String
        let name: String
        let bundleID: String
        let installed: Bool
        let running: Bool
        let loadFailed: Bool
        let sessions: [SessionDTO]
        let usage: UsageDTO
    }

    struct Payload: Encodable, Sendable {
        let generatedAt: String
        let agents: [AgentDTO]
    }

    static var dataDirURL: URL {
        if let override = ProcessInfo.processInfo.environment["AGENTHUB_DATA_DIR"], !override.isEmpty {
            let expanded = (override as NSString).expandingTildeInPath
            return URL(fileURLWithPath: expanded, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".agenthub", isDirectory: true)
    }

    static var snapshotURL: URL {
        dataDirURL.appendingPathComponent("native-snapshot.json")
    }

    static var iconCacheDirURL: URL {
        dataDirURL.appendingPathComponent("icon-cache", isDirectory: true)
    }

    /// Exports 128×128 PNGs of installed agents' real macOS app icons into `~/.agenthub/icon-cache/`
    /// so the Studio Web UI can serve crisp native icons via `GET /api/icon/<agent_id>`.
    static func exportAppIcons() {
        let fm = FileManager.default
        let dir = iconCacheDirURL
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)

        for id in AgentID.displayOrder {
            guard let desc = AgentCatalog.all[id],
                  let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: desc.bundleID)
            else { continue }

            let outURL = dir.appendingPathComponent("\(id.rawValue).png")
            let plistURL = appURL.appendingPathComponent("Contents/Info.plist")
            if let existingAttrs = try? fm.attributesOfItem(atPath: outURL.path),
               let outMtime = existingAttrs[.modificationDate] as? Date,
               let outSize = (existingAttrs[.size] as? NSNumber)?.intValue, outSize > 0,
               let plistAttrs = try? fm.attributesOfItem(atPath: plistURL.path),
               let plistMtime = plistAttrs[.modificationDate] as? Date,
               outMtime >= plistMtime {
                continue
            }

            let icon = NSWorkspace.shared.icon(forFile: appURL.path)
            let size = 128
            guard let rep = NSBitmapImageRep(
                bitmapDataPlanes: nil,
                pixelsWide: size,
                pixelsHigh: size,
                bitsPerSample: 8,
                samplesPerPixel: 4,
                hasAlpha: true,
                isPlanar: false,
                colorSpaceName: .deviceRGB,
                bytesPerRow: 0,
                bitsPerPixel: 0
            ) else { continue }
            rep.size = NSSize(width: size, height: size)

            NSGraphicsContext.saveGraphicsState()
            if let ctx = NSGraphicsContext(bitmapImageRep: rep) {
                NSGraphicsContext.current = ctx
                ctx.imageInterpolation = .high
                icon.draw(
                    in: NSRect(x: 0, y: 0, width: size, height: size),
                    from: .zero,
                    operation: .sourceOver,
                    fraction: 1.0
                )
                ctx.flushGraphics()
            }
            NSGraphicsContext.restoreGraphicsState()

            if let png = rep.representation(using: .png, properties: [:]) {
                try? png.write(to: outURL, options: .atomic)
            }
        }
    }

    private static func makeISOFormatter() -> ISO8601DateFormatter {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter
    }

    static func makeAgentDTO(
        id: AgentID,
        desc: AgentDescriptor,
        installed: Bool,
        running: Bool,
        loadFailed: Bool,
        sessions: [AgentSession],
        usageReport: UsageReport
    ) -> AgentDTO {
        let formatter = makeISOFormatter()
        let sessionDTOs = sessions.prefix(100).map {
            SessionDTO(
                sessionID: $0.sessionID,
                title: $0.title,
                project: $0.project,
                updatedAt: formatter.string(from: $0.updatedAt),
                isActive: $0.isActive,
                openURL: $0.openURL?.absoluteString
            )
        }
        let usageDTO = UsageDTO(
            fiveHour: TotalsDTO(usageReport.fiveHour),
            today: TotalsDTO(usageReport.today),
            week: TotalsDTO(usageReport.week),
            month: TotalsDTO(usageReport.month),
            calendarMonth: TotalsDTO(usageReport.calendarMonth),
            all: TotalsDTO(usageReport.all),
            lastUsed: usageReport.lastUsed.map { formatter.string(from: $0) },
            windows: usageReport.windows.map {
                QuotaWindowDTO(
                    label: $0.label,
                    usedPercent: $0.usedPercent,
                    resetsAt: $0.resetsAt.map { formatter.string(from: $0) }
                )
            },
            notes: usageReport.notes
        )
        return AgentDTO(
            id: id.rawValue,
            name: desc.name,
            bundleID: desc.bundleID,
            installed: installed,
            running: running,
            loadFailed: loadFailed,
            sessions: Array(sessionDTOs),
            usage: usageDTO
        )
    }

    static func makePayload(agents: [AgentDTO], generatedAt: Date = Date()) -> Payload {
        Payload(generatedAt: makeISOFormatter().string(from: generatedAt), agents: agents)
    }

    /// Atomically persists the shared native snapshot to `~/.agenthub/native-snapshot.json`.
    @discardableResult
    static func writeNativeSnapshot(payload: Payload) -> Data? {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.withoutEscapingSlashes]
        guard let data = try? encoder.encode(payload) else { return nil }
        let url = snapshotURL
        let dir = url.deletingLastPathComponent()
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            try data.write(to: url, options: .atomic)
        } catch {
            NSLog("[AgentHub] failed to write native snapshot: %@", error.localizedDescription)
        }
        return data
    }

    private struct Target {
        let id: AgentID
        let desc: AgentDescriptor
        let installed: Bool
        let running: Bool
    }

    static func run() {
        exportAppIcons()
        let home = FileManager.default.homeDirectoryForCurrentUser
        let targets: [Target] = AgentID.displayOrder.compactMap { id in
            guard let desc = AgentCatalog.all[id] else { return nil }
            let installed = NSWorkspace.shared.urlForApplication(withBundleIdentifier: desc.bundleID) != nil
            let running = !NSRunningApplication.runningApplications(withBundleIdentifier: desc.bundleID).isEmpty
            return Target(id: id, desc: desc, installed: installed, running: running)
        }

        let lock = NSLock()
        var results = Array<AgentDTO?>(repeating: nil, count: targets.count)

        DispatchQueue.concurrentPerform(iterations: targets.count) { index in
            let target = targets[index]
            let provider = AgentCatalog.provider(for: target.id, home: home)

            var loadFailed = false
            var loadedSessions: [AgentSession] = []
            var usageReport = UsageReport.empty
            do {
                loadedSessions = try provider.loadSessions(limit: 100)
                usageReport = try provider.loadUsage()
            } catch {
                loadFailed = true
            }

            let dto = makeAgentDTO(
                id: target.id,
                desc: target.desc,
                installed: target.installed,
                running: target.running,
                loadFailed: loadFailed,
                sessions: loadedSessions,
                usageReport: usageReport
            )
            lock.lock()
            results[index] = dto
            lock.unlock()
        }

        let payload = makePayload(agents: results.compactMap { $0 })
        if let data = writeNativeSnapshot(payload: payload) {
            FileHandle.standardOutput.write(data)
            FileHandle.standardOutput.write(Data([0x0A]))
        } else {
            FileHandle.standardError.write(Data("Failed to encode status JSON\n".utf8))
            exit(1)
        }
    }
}
