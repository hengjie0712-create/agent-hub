import Darwin
import Foundation

/// File fingerprint using POSIX `stat()` (one syscall, sub-second mtime + exact byte size).
struct FileStamp: Codable, Equatable, Sendable {
    let mtimeSec: Double
    let fileSize: Int64
    let walMtimeSec: Double?
    let walFileSize: Int64?

    var latestDate: Date {
        Date(timeIntervalSince1970: max(mtimeSec, walMtimeSec ?? 0))
    }

    static func of(_ path: String, includeWAL: Bool = false) -> FileStamp? {
        var st = stat()
        guard stat(path, &st) == 0 else { return nil }
        let mtime = Self.seconds(st.st_mtimespec)
        let size = Int64(st.st_size)
        guard includeWAL else {
            return FileStamp(mtimeSec: mtime, fileSize: size, walMtimeSec: nil, walFileSize: nil)
        }
        var wst = stat()
        if stat(path + "-wal", &wst) == 0 {
            return FileStamp(mtimeSec: mtime, fileSize: size,
                             walMtimeSec: Self.seconds(wst.st_mtimespec), walFileSize: Int64(wst.st_size))
        }
        return FileStamp(mtimeSec: mtime, fileSize: size, walMtimeSec: nil, walFileSize: nil)
    }

    /// Truncates to microseconds so `Double` roundtrips identically through JSON.
    private static func seconds(_ ts: timespec) -> Double {
        Double(ts.tv_sec) + Double(ts.tv_nsec / 1_000) / 1_000_000
    }
}

/// Compact `Codable` mirror of `UsageEvent` that omits zero fields on disk.
struct StoredEvent: Codable, Sendable {
    let d: Double
    let i: Int?
    let c: Int?
    let w: Int?
    let o: Int?
    let r: Int?
    let u: Int?
    let usd: Double?
    let cr: Double?

    init(_ event: UsageEvent) {
        d = event.date.timeIntervalSince1970
        i = event.input > 0 ? event.input : nil
        c = event.cached > 0 ? event.cached : nil
        w = event.cacheWrite > 0 ? event.cacheWrite : nil
        o = event.output > 0 ? event.output : nil
        r = event.reasoning > 0 ? event.reasoning : nil
        u = event.unspecified > 0 ? event.unspecified : nil
        usd = event.costUSD > 0 ? event.costUSD : nil
        cr = event.credits > 0 ? event.credits : nil
    }

    var event: UsageEvent {
        UsageEvent(
            date: Date(timeIntervalSince1970: d),
            input: i ?? 0,
            cached: c ?? 0,
            cacheWrite: w ?? 0,
            output: o ?? 0,
            reasoning: r ?? 0,
            unspecified: u ?? 0,
            costUSD: usd ?? 0,
            credits: cr ?? 0)
    }
}

struct StoredQuotaWindow: Codable, Sendable {
    let label: String
    let usedPercent: Double
    let resetsAt: Double?

    init(_ window: QuotaWindow) {
        label = window.label
        usedPercent = window.usedPercent
        resetsAt = window.resetsAt?.timeIntervalSince1970
    }

    var window: QuotaWindow {
        QuotaWindow(label: label, usedPercent: usedPercent, resetsAt: resetsAt.map(Date.init(timeIntervalSince1970:)))
    }
}

struct CachedCodexScan: Codable, Sendable {
    enum Marker: String, Codable, Sendable {
        case started, finished
    }

    struct Response: Codable, Sendable {
        let id: String
        let d: Double
        let i: Int
        let c: Int?
        let w: Int?
        let o: Int
        let r: Int?
    }

    struct TokenEvent: Codable, Sendable {
        let d: Double
        let i: Int
        let c: Int?
        let w: Int?
        let o: Int
        let r: Int?
    }

    let id: String
    let cwd: String?
    let firstUserPrompt: String?
    let hasMessage: Bool
    let lastMarker: Marker?
    let responses: [Response]
    let tokenEvents: [TokenEvent]
    let quotaWindows: [StoredQuotaWindow]
    let rateLimitDate: Double?
}

struct StoredCodeBuddyCredit: Codable, Sendable {
    let tsBracket: String
    let pid: String
    let rid: String
    let creditStr: String
    let credit: Double
    let fallbackDate: Double
}

struct CachedClaudeScan: Codable, Sendable {
    struct Usage: Codable, Sendable {
        let key: String?
        let d: Double
        let i: Int
        let c: Int?
        let w: Int?
        let o: Int

        var total: Int { i + (c ?? 0) + (w ?? 0) + o }
    }

    let sessionID: String
    let cwd: String?
    let projectSlug: String?
    let firstUserPrompt: String?
    let hasConversation: Bool
    let isSidechainOnly: Bool
    let lastEventDate: Double?
    let lastTurnEnded: Bool?
    let usages: [Usage]
}

/// Persistent cross-process scan cache at `~/Library/Caches/dev.agenthub.app/scan-cache-v1.json`.
/// Keyed by `(filePath, mtimeSec, fileSize)` (plus WAL mtime/size for Antigravity DBs).
/// Thread-safe via `NSLock`; writes atomically and only when dirty.
final class ScanCache: @unchecked Sendable {
    static let shared = ScanCache()

    private struct EventsEntry: Codable {
        let stamp: FileStamp
        let events: [StoredEvent]
    }

    private struct CodexEntry: Codable {
        let stamp: FileStamp
        let scan: CachedCodexScan?
    }

    private struct ClaudeEntry: Codable {
        let stamp: FileStamp
        let scan: CachedClaudeScan?
    }

    private struct CodeBuddyLogEntry: Codable {
        let stamp: FileStamp
        let entries: [StoredCodeBuddyCredit]
    }

    private struct Store: Codable {
        var version: Int = 1
        var antigravity: [String: EventsEntry] = [:]
        var workbuddy: [String: EventsEntry] = [:]
        var codebuddyLogs: [String: CodeBuddyLogEntry] = [:]
        var codex: [String: CodexEntry] = [:]
        var claude: [String: ClaudeEntry] = [:]

        init() {}

        init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            version = try container.decodeIfPresent(Int.self, forKey: .version) ?? 1
            antigravity = try container.decodeIfPresent([String: EventsEntry].self, forKey: .antigravity) ?? [:]
            workbuddy = try container.decodeIfPresent([String: EventsEntry].self, forKey: .workbuddy) ?? [:]
            codebuddyLogs = try container.decodeIfPresent([String: CodeBuddyLogEntry].self, forKey: .codebuddyLogs) ?? [:]
            codex = try container.decodeIfPresent([String: CodexEntry].self, forKey: .codex) ?? [:]
            claude = try container.decodeIfPresent([String: ClaudeEntry].self, forKey: .claude) ?? [:]
        }
    }

    private let cacheURL: URL
    private let lock = NSLock()
    private let flushLock = NSLock()
    private var loaded = false
    private var dirty = false
    private var store = Store()

    init() {
        cacheURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Caches/dev.agenthub.app/scan-cache-v1.json")
    }

    private func ensureLoadedLocked() {
        guard !loaded else { return }
        loaded = true
        guard let data = try? Data(contentsOf: cacheURL),
              let decoded = try? JSONDecoder().decode(Store.self, from: data),
              decoded.version == 1
        else { return }
        store = decoded
    }

    // MARK: - Antigravity

    func antigravityEvents(for url: URL, loader: (URL, FileStamp) throws -> [UsageEvent]) -> [UsageEvent] {
        guard let stamp = FileStamp.of(url.path, includeWAL: true) else { return [] }
        lock.lock()
        ensureLoadedLocked()
        if let entry = store.antigravity[url.path], entry.stamp == stamp {
            let events = entry.events.map(\.event)
            lock.unlock()
            return events
        }
        lock.unlock()

        let events = (try? loader(url, stamp)) ?? []
        lock.lock()
        ensureLoadedLocked()
        store.antigravity[url.path] = EventsEntry(stamp: stamp, events: events.map(StoredEvent.init))
        dirty = true
        lock.unlock()
        return events
    }

    func pruneAntigravity(under root: String, keeping livePaths: Set<String>) {
        let prefix = root.hasSuffix("/") ? root : root + "/"
        lock.lock()
        ensureLoadedLocked()
        let before = store.antigravity.count
        store.antigravity = store.antigravity.filter { !$0.key.hasPrefix(prefix) || livePaths.contains($0.key) }
        if store.antigravity.count != before { dirty = true }
        lock.unlock()
    }

    // MARK: - WorkBuddy

    func workBuddyEvents(for url: URL, loader: (URL) throws -> [UsageEvent]) -> [UsageEvent] {
        guard let stamp = FileStamp.of(url.path) else { return [] }
        lock.lock()
        ensureLoadedLocked()
        if let entry = store.workbuddy[url.path], entry.stamp == stamp {
            let events = entry.events.map(\.event)
            lock.unlock()
            return events
        }
        lock.unlock()

        let events = (try? loader(url)) ?? []
        lock.lock()
        ensureLoadedLocked()
        store.workbuddy[url.path] = EventsEntry(stamp: stamp, events: events.map(StoredEvent.init))
        dirty = true
        lock.unlock()
        return events
    }

    func pruneWorkBuddy(under root: String, keeping livePaths: Set<String>) {
        let prefix = root.hasSuffix("/") ? root : root + "/"
        lock.lock()
        ensureLoadedLocked()
        let before = store.workbuddy.count
        store.workbuddy = store.workbuddy.filter { !$0.key.hasPrefix(prefix) || livePaths.contains($0.key) }
        if store.workbuddy.count != before { dirty = true }
        lock.unlock()
    }

    // MARK: - CodeBuddy CLI Credit Logs

    func codeBuddyCredits(for url: URL, loader: (URL, FileStamp) throws -> [StoredCodeBuddyCredit]) -> [StoredCodeBuddyCredit] {
        guard let stamp = FileStamp.of(url.path) else { return [] }
        lock.lock()
        ensureLoadedLocked()
        if let entry = store.codebuddyLogs[url.path], entry.stamp == stamp {
            let entries = entry.entries
            lock.unlock()
            return entries
        }
        lock.unlock()

        let entries = (try? loader(url, stamp)) ?? []
        lock.lock()
        ensureLoadedLocked()
        store.codebuddyLogs[url.path] = CodeBuddyLogEntry(stamp: stamp, entries: entries)
        dirty = true
        lock.unlock()
        return entries
    }

    func pruneCodeBuddyLogs(under root: String, keeping livePaths: Set<String>) {
        let prefix = root.hasSuffix("/") ? root : root + "/"
        lock.lock()
        ensureLoadedLocked()
        let before = store.codebuddyLogs.count
        store.codebuddyLogs = store.codebuddyLogs.filter { !$0.key.hasPrefix(prefix) || livePaths.contains($0.key) }
        if store.codebuddyLogs.count != before { dirty = true }
        lock.unlock()
    }

    // MARK: - Codex

    func codexScan(for url: URL, stamp: FileStamp, loader: (URL) -> CachedCodexScan?) -> CachedCodexScan? {
        lock.lock()
        ensureLoadedLocked()
        if let entry = store.codex[url.path], entry.stamp == stamp {
            let scan = entry.scan
            lock.unlock()
            return scan
        }
        lock.unlock()

        let scan = loader(url)
        lock.lock()
        ensureLoadedLocked()
        store.codex[url.path] = CodexEntry(stamp: stamp, scan: scan)
        dirty = true
        lock.unlock()
        return scan
    }

    func pruneCodex(under root: String, keeping livePaths: Set<String>) {
        let prefix = root.hasSuffix("/") ? root : root + "/"
        lock.lock()
        ensureLoadedLocked()
        let before = store.codex.count
        store.codex = store.codex.filter { !$0.key.hasPrefix(prefix) || livePaths.contains($0.key) }
        if store.codex.count != before { dirty = true }
        lock.unlock()
    }

    // MARK: - Claude Code

    func claudeScan(for url: URL, stamp: FileStamp, loader: (URL) -> CachedClaudeScan?) -> CachedClaudeScan? {
        lock.lock()
        ensureLoadedLocked()
        if let entry = store.claude[url.path], entry.stamp == stamp {
            let scan = entry.scan
            lock.unlock()
            return scan
        }
        lock.unlock()

        let scan = loader(url)
        lock.lock()
        ensureLoadedLocked()
        store.claude[url.path] = ClaudeEntry(stamp: stamp, scan: scan)
        dirty = true
        lock.unlock()
        return scan
    }

    func pruneClaude(under root: String, keeping livePaths: Set<String>) {
        let prefix = root.hasSuffix("/") ? root : root + "/"
        lock.lock()
        ensureLoadedLocked()
        let before = store.claude.count
        store.claude = store.claude.filter { !$0.key.hasPrefix(prefix) || livePaths.contains($0.key) }
        if store.claude.count != before { dirty = true }
        lock.unlock()
    }

    // MARK: - Persistence

    /// Atomically persists the cache only when modified since the last flush.
    func flushIfDirty() {
        lock.lock()
        guard dirty else {
            lock.unlock()
            return
        }
        let snapshot = store
        dirty = false
        lock.unlock()

        flushLock.lock()
        defer { flushLock.unlock() }
        do {
            let dir = cacheURL.deletingLastPathComponent()
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let data = try JSONEncoder().encode(snapshot)
            try data.write(to: cacheURL, options: .atomic)
        } catch {
            lock.lock()
            dirty = true
            lock.unlock()
        }
    }
}
