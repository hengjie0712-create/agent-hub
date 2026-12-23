import Darwin
import Foundation

/// ChatGPT desktop app (bundle `com.openai.codex`, with Codex merged in).
///
/// Threads live in `~/.codex`: `session_index.jsonl` holds thread titles, and each thread is one
/// or more rollout `.jsonl` files. A rollout records every model response (`token_usage_record`)
/// and, in its `token_count` events, the account's rate-limit windows.
public struct CodexProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .codex, name: "ChatGPT · Codex", bundleID: "com.openai.codex")

    private let cache: AnalysisCache

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        cache = AnalysisCache(home: home)
    }

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        Array(try cache.analysis().sessions.prefix(limit))
    }

    public func loadUsage() throws -> UsageReport {
        try cache.analysis().usage
    }
}

/// Sessions and usage come from the same rollout scan, so it runs once per provider instance.
final class AnalysisCache: @unchecked Sendable {
    private let home: URL
    private let lock = NSLock()
    private var cached: Result<CodexAnalysis, Error>?

    init(home: URL) {
        self.home = home
    }

    func analysis() throws -> CodexAnalysis {
        lock.lock()
        defer { lock.unlock() }
        if let cached { return try cached.get() }
        let computed = Result { try CodexAnalysis.build(home: home) }
        cached = computed
        return try computed.get()
    }
}

struct CodexAnalysis {
    var sessions: [AgentSession] = []
    var usage = UsageReport()

    /// A thread counts as running if its last turn opened more recently than this.
    static let activeWindow: TimeInterval = 6 * 3600

    static func build(home: URL) throws -> CodexAnalysis {
        let codexDir = home.appendingPathComponent(".codex", isDirectory: true)
        let index = loadIndex(codexDir.appendingPathComponent("session_index.jsonl"))
        let now = Date()

        var analysis = CodexAnalysis()
        var events: [UsageEvent] = []
        var countedResponses = Set<String>()
        var newestQuota: (date: Date, windows: [QuotaWindow])?

        // One thread can span several rollout files: resuming it starts a new one. Group them so a
        // thread is listed once, and treat the newest file as the live continuation.
        var threads: [String: [(scan: CachedCodexScan, modified: Date)]] = [:]
        var livePaths = Set<String>()
        for file in rolloutFiles(in: codexDir) {
            livePaths.insert(file.url.path)
            guard let scan = ScanCache.shared.codexScan(for: file.url, stamp: file.stamp, loader: RolloutScan.scan) else { continue }
            threads[scan.id, default: []].append((scan, file.modified))
        }
        ScanCache.shared.pruneCodex(under: codexDir.path, keeping: livePaths)
        ScanCache.shared.flushIfDirty()

        for (id, parts) in threads {
            let ordered = parts.sorted { $0.modified < $1.modified }
            guard let newest = ordered.last else { continue }
            let entry = index[id]
            let firstPrompt = ordered.lazy.compactMap { $0.scan.firstUserPrompt }.first
            let hasConversation = ordered.contains {
                $0.scan.hasMessage || $0.scan.firstUserPrompt != nil
                    || !$0.scan.responses.isEmpty || !$0.scan.tokenEvents.isEmpty
                    || $0.scan.lastMarker != nil
            }

            // Skip empty 1-line session_meta-only draft stubs absent from session_index.jsonl.
            if entry != nil || hasConversation {
                analysis.sessions.append(AgentSession(
                    agent: .codex,
                    sessionID: id,
                    title: nonEmpty(entry?.title) ?? firstPrompt ?? "无标题",
                    project: newest.scan.cwd.map(basename),
                    updatedAt: max(newest.modified, entry?.updated ?? .distantPast),
                    isActive: now.timeIntervalSince(newest.modified) < activeWindow && newest.scan.lastMarker == .started,
                    openURL: URL(string: "codex://threads/\(TextEncoding.pathComponent(id))")))
            }

            let responses = ordered.flatMap { $0.scan.responses }
            if responses.isEmpty {
                // Rollouts that predate per-response records only keep a running total.
                for part in ordered {
                    for item in part.scan.tokenEvents {
                        events.append(Self.event(item.d, item.i, item.c ?? 0, item.w ?? 0, item.o, item.r ?? 0))
                    }
                }
            } else {
                // A resumed thread copies its history into the new rollout, which records the same
                // responses a second time.
                for response in responses where countedResponses.insert(response.id).inserted {
                    events.append(Self.event(response.d, response.i, response.c ?? 0, response.w ?? 0, response.o, response.r ?? 0))
                }
            }
            if let rateTS = newest.scan.rateLimitDate, !newest.scan.quotaWindows.isEmpty {
                let date = Date(timeIntervalSince1970: rateTS)
                if newestQuota.map({ date > $0.date }) ?? true {
                    newestQuota = (date, newest.scan.quotaWindows.map(\.window))
                }
            }
        }

        analysis.sessions.sort { $0.updatedAt > $1.updatedAt }
        var notes: [String] = []
        if let quota = newestQuota {
            notes.append("额度是 \(RelativeTime.string(from: quota.date)) 一次响应时记下的")
        }
        analysis.usage = UsageReport(events: events, windows: newestQuota?.windows ?? [], notes: notes)
        return analysis
    }

    /// Codex's `input_tokens` includes the cached part, so it is split back out here.
    private static func event(_ dateTS: Double, _ input: Int, _ cached: Int, _ cacheWrite: Int, _ output: Int, _ reasoning: Int) -> UsageEvent {
        UsageEvent(date: Date(timeIntervalSince1970: dateTS), input: input - cached - cacheWrite, cached: cached,
                   cacheWrite: cacheWrite, output: output, reasoning: reasoning)
    }

    private static func loadIndex(_ url: URL) -> [String: (title: String, updated: Date)] {
        var index: [String: (title: String, updated: Date)] = [:]
        try? MappedLineScanner.scan(url: url, byteLimit: 64 << 20) { line in
            guard !line.isEmpty,
                  let object = withNoCopyData(line, JSONCoding.decode),
                  let id = object["id"] as? String else { return true }
            // The index is append-only, so the last line for an id is the current one.
            index[id] = (
                object["thread_name"] as? String ?? "",
                (object["updated_at"] as? String).flatMap(DateParsing.parse) ?? .distantPast
            )
            return true
        }
        return index
    }

    /// Every rollout on disk, newest first. Usage can only be cumulative if none is left out.
    private static func rolloutFiles(in codexDir: URL) -> [(url: URL, stamp: FileStamp, modified: Date)] {
        var rollouts: [(url: URL, stamp: FileStamp, modified: Date)] = []
        for folder in ["sessions", "archived_sessions"] {
            let directory = codexDir.appendingPathComponent(folder, isDirectory: true)
            guard let enumerator = FileManager.default.enumerator(at: directory, includingPropertiesForKeys: nil) else { continue }
            for case let url as URL in enumerator where url.pathExtension == "jsonl" {
                guard let stamp = FileStamp.of(url.path) else { continue }
                rollouts.append((url, stamp, Date(timeIntervalSince1970: stamp.mtimeSec)))
            }
        }
        return rollouts.sorted { $0.modified > $1.modified }
    }

    static func quotaWindows(_ limits: [String: Any]) -> [QuotaWindow] {
        ["primary", "secondary"].compactMap { key in
            guard let window = limits[key] as? [String: Any], let used = window["used_percent"] as? NSNumber else { return nil }
            let minutes = (window["window_minutes"] as? NSNumber)?.intValue
            let resets = (window["resets_at"] as? NSNumber).map { Date(timeIntervalSince1970: $0.doubleValue) }
            return QuotaWindow(label: windowLabel(minutes: minutes), usedPercent: used.doubleValue, resetsAt: resets)
        }
    }

    private static func windowLabel(minutes: Int?) -> String {
        guard let minutes else { return "额度" }
        if minutes == 7 * 1440 { return "每周额度" }
        if minutes % 1440 == 0 { return "\(minutes / 1440) 天额度" }
        if minutes % 60 == 0 { return "\(minutes / 60) 小时额度" }
        return "\(minutes) 分钟额度"
    }
}

/// Token counts of one model response, as Codex reports them: `input` includes the cached part.
struct ResponseTokens {
    let input: Int
    let cached: Int
    let cacheWrite: Int
    let output: Int
    let reasoning: Int

    init?(_ usage: [String: Any]) {
        func count(_ key: String) -> Int { (usage[key] as? NSNumber)?.intValue ?? 0 }
        input = count("input_tokens")
        cached = count("cached_input_tokens")
        cacheWrite = count("cache_write_input_tokens")
        output = count("output_tokens")
        reasoning = count("reasoning_output_tokens")
        guard input + output > 0 else { return nil }
    }
}

/// One zero-copy pass over a rollout file.
struct RolloutScan {
    let id: String
    let cwd: String?
    var firstUserPrompt: String?
    var hasMessage = false
    var lastMarker: CachedCodexScan.Marker?
    var responses: [CachedCodexScan.Response] = []
    var tokenEvents: [CachedCodexScan.TokenEvent] = []
    var lastRateLimits: [String: Any]?
    var rateLimitDate: Date?
    private var previousTotal = -1
    private var anonymousResponses = 0

    private static let userMarker = Array(#""role":"user""#.utf8)
    private static let assistantMarker = Array(#""role":"assistant""#.utf8)
    private static let startedMarker = Array(#""type":"task_started""#.utf8)
    private static let completeMarker = Array(#""type":"task_complete""#.utf8)
    private static let abortedMarker = Array(#""type":"turn_aborted""#.utf8)
    private static let recordMarker = Array(#""type":"token_usage_record""#.utf8)
    private static let tokenMarker = Array(#""type":"token_count""#.utf8)
    private static let typeKey = Array(#""type":""#.utf8)

    private static let typeEventMsg = Array("event_msg".utf8)
    private static let typeUsageRecord = Array("token_usage_record".utf8)
    private static let typeTokenCount = Array("token_count".utf8)
    private static let typeTaskStarted = Array("task_started".utf8)
    private static let typeTaskComplete = Array("task_complete".utf8)
    private static let typeTurnAborted = Array("turn_aborted".utf8)
    private static let typeResponseItem = Array("response_item".utf8)

    /// Enough for the timestamp, the ordinal, the top-level type and an event's payload type.
    private static let headLimit = 160

    private enum Kind {
        case usageRecord, tokenCount, started, finished, responseItem, other, unrecognised
    }

    static func scan(url: URL) -> CachedCodexScan? {
        var headerParsed = false
        var scan: RolloutScan?

        try? MappedLineScanner.scan(url: url, byteLimit: 512 << 20) { line in
            if !headerParsed {
                headerParsed = true
                guard let header = withNoCopyData(line, JSONCoding.decode),
                      header["type"] as? String == "session_meta",
                      let payload = header["payload"] as? [String: Any]
                else { return false }
                let id = payload["id"] as? String ?? payload["session_id"] as? String ?? url.deletingPathExtension().lastPathComponent
                scan = RolloutScan(id: id, cwd: payload["cwd"] as? String)
                return true
            }
            guard var current = scan else { return false }
            current.readLine(line)
            scan = current
            return true
        }

        guard var result = scan else { return nil }

        // Every response is followed by a token_count event carrying the rate limits. Responses with
        // none of those means the lines were not recognised for what they hold, so re-read by full
        // marker search using C `memmem`.
        if !result.responses.isEmpty && result.lastRateLimits == nil {
            var redo = RolloutScan(id: result.id, cwd: result.cwd)
            try? MappedLineScanner.scan(url: url, byteLimit: 512 << 20) { line in
                redo.readByMarkers(line)
                return true
            }
            result = redo
        }

        let windows = result.lastRateLimits.map { CodexAnalysis.quotaWindows($0).map(StoredQuotaWindow.init) } ?? []
        return CachedCodexScan(
            id: result.id,
            cwd: result.cwd,
            firstUserPrompt: result.firstUserPrompt,
            hasMessage: result.hasMessage,
            lastMarker: result.lastMarker,
            responses: result.responses,
            tokenEvents: result.tokenEvents,
            quotaWindows: windows,
            rateLimitDate: result.rateLimitDate?.timeIntervalSince1970)
    }

    private mutating func readLine(_ line: UnsafeRawBufferPointer) {
        switch Self.kind(line) {
        case .usageRecord:
            hasMessage = true
            readUsageRecord(line)
        case .tokenCount:
            hasMessage = true
            readTokenEvent(line)
        case .started:
            hasMessage = true
            lastMarker = .started
        case .finished:
            hasMessage = true
            lastMarker = .finished
        case .responseItem:
            if !hasMessage {
                if rawBufferContains(line, Self.userMarker) || rawBufferContains(line, Self.assistantMarker) {
                    hasMessage = true
                }
            }
            if firstUserPrompt == nil, rawBufferContains(line, Self.userMarker) {
                readUserPrompt(line)
            }
        case .unrecognised:
            readByMarkers(line)
        case .other:
            break
        }
    }

    private static func kind(_ line: UnsafeRawBufferPointer) -> Kind {
        guard let top = typeSlice(line, from: 0) else { return .unrecognised }
        let target: (start: Int, count: Int)
        if sliceEquals(line, top.start, top.count, typeEventMsg),
           let inner = typeSlice(line, from: top.end) {
            target = (inner.start, inner.count)
        } else {
            target = (top.start, top.count)
        }
        if sliceEquals(line, target.start, target.count, typeUsageRecord) { return .usageRecord }
        if sliceEquals(line, target.start, target.count, typeTokenCount) { return .tokenCount }
        if sliceEquals(line, target.start, target.count, typeTaskStarted) { return .started }
        if sliceEquals(line, target.start, target.count, typeTaskComplete)
            || sliceEquals(line, target.start, target.count, typeTurnAborted) { return .finished }
        if sliceEquals(line, target.start, target.count, typeResponseItem) { return .responseItem }
        return .other
    }

    /// Finds the byte range of the next `"type":"..."` within `headLimit` bytes of `from`.
    @inline(__always)
    private static func typeSlice(_ line: UnsafeRawBufferPointer, from: Int) -> (start: Int, count: Int, end: Int)? {
        guard from < line.count, let base = line.baseAddress else { return nil }
        let windowCount = min(line.count - from, headLimit)
        let window = UnsafeRawBufferPointer(start: base.advanced(by: from), count: windowCount)
        guard let keyOffset = rawBufferFind(window, typeKey) else { return nil }
        let valueStart = from + keyOffset + typeKey.count
        guard valueStart < line.count else { return nil }
        let rest = line.count - valueStart
        guard let quote = memchr(base.advanced(by: valueStart), 0x22, rest) else { return nil }
        let count = base.advanced(by: valueStart).distance(to: quote)
        return (valueStart, count, valueStart + count + 1)
    }

    @inline(__always)
    private static func sliceEquals(_ line: UnsafeRawBufferPointer, _ start: Int, _ count: Int, _ expected: [UInt8]) -> Bool {
        guard count == expected.count, let base = line.baseAddress else { return false }
        return expected.withUnsafeBytes { raw in
            guard let eBase = raw.baseAddress else { return false }
            return memcmp(base.advanced(by: start), eBase, count) == 0
        }
    }

    /// Full-line fallback using C `memmem` for lines whose type was not near the start.
    private mutating func readByMarkers(_ line: UnsafeRawBufferPointer) {
        if rawBufferContains(line, Self.startedMarker) {
            hasMessage = true
            lastMarker = .started
        } else if rawBufferContains(line, Self.completeMarker) || rawBufferContains(line, Self.abortedMarker) {
            hasMessage = true
            lastMarker = .finished
        }
        if rawBufferContains(line, Self.recordMarker) {
            hasMessage = true
            readUsageRecord(line)
        } else if rawBufferContains(line, Self.tokenMarker) {
            hasMessage = true
            readTokenEvent(line)
        }
        if !hasMessage, rawBufferContains(line, Self.assistantMarker) {
            hasMessage = true
        }
        if rawBufferContains(line, Self.userMarker) {
            hasMessage = true
            if firstUserPrompt == nil { readUserPrompt(line) }
        }
    }

    private mutating func readUserPrompt(_ line: UnsafeRawBufferPointer) {
        guard let object = withNoCopyData(line, JSONCoding.decode),
              object["type"] as? String == "response_item",
              let payload = object["payload"] as? [String: Any],
              payload["type"] as? String == "message", payload["role"] as? String == "user",
              let content = payload["content"] as? [[String: Any]]
        else { return }
        let text = content.compactMap { $0["text"] as? String }.joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        // Tag-wrapped blocks such as <environment_context> are injected context, not what the user typed.
        guard !text.isEmpty, !text.hasPrefix("<") else { return }
        firstUserPrompt = String(text.prefix(80))
    }

    private mutating func readUsageRecord(_ line: UnsafeRawBufferPointer) {
        guard let object = withNoCopyData(line, JSONCoding.decode),
              object["type"] as? String == "token_usage_record",
              let payload = object["payload"] as? [String: Any],
              let tokens = ResponseTokens(payload["usage"] as? [String: Any] ?? [:])
        else { return }
        let date = (object["timestamp"] as? String).flatMap(DateParsing.parse) ?? .distantPast
        let id: String
        if let rawID = payload["response_id"] as? String {
            id = rawID
        } else {
            // Nothing to deduplicate on, so it is counted as its own response.
            anonymousResponses += 1
            id = "#\(anonymousResponses)"
        }
        responses.append(CachedCodexScan.Response(
            id: id, d: date.timeIntervalSince1970, i: tokens.input,
            c: tokens.cached > 0 ? tokens.cached : nil,
            w: tokens.cacheWrite > 0 ? tokens.cacheWrite : nil,
            o: tokens.output,
            r: tokens.reasoning > 0 ? tokens.reasoning : nil))
    }

    private mutating func readTokenEvent(_ line: UnsafeRawBufferPointer) {
        guard let object = withNoCopyData(line, JSONCoding.decode),
              let payload = object["payload"] as? [String: Any] else { return }
        let date = (object["timestamp"] as? String).flatMap(DateParsing.parse) ?? .distantPast
        if let limits = payload["rate_limits"] as? [String: Any] {
            lastRateLimits = limits
            rateLimitDate = date
        }
        guard let info = payload["info"] as? [String: Any],
              let total = (info["total_token_usage"] as? [String: Any])?["total_tokens"] as? NSNumber,
              let tokens = ResponseTokens(info["last_token_usage"] as? [String: Any] ?? [:])
        else { return }
        // Several events repeat the same response; it counts once, when the running total moves.
        guard total.intValue != previousTotal else { return }
        previousTotal = total.intValue
        tokenEvents.append(CachedCodexScan.TokenEvent(
            d: date.timeIntervalSince1970, i: tokens.input,
            c: tokens.cached > 0 ? tokens.cached : nil,
            w: tokens.cacheWrite > 0 ? tokens.cacheWrite : nil,
            o: tokens.output,
            r: tokens.reasoning > 0 ? tokens.reasoning : nil))
    }
}
