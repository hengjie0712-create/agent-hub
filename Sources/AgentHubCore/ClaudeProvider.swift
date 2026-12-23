import Foundation

/// Claude Code (bundle `com.anthropic.claudefordesktop`).
///
/// Transcripts live under `~/.claude/projects/**/*.jsonl`. Each assistant line may carry
/// `message.usage` (with uncached `input_tokens`, `cache_read_input_tokens`,
/// `cache_creation_input_tokens`, and `output_tokens`). Streaming chunks repeat the same
/// `message.id` / `requestId`, so usage entries are deduplicated by keeping the largest snapshot.
public struct ClaudeProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .claude, name: "Claude Code", bundleID: "com.anthropic.claudefordesktop")

    private let cache: ClaudeAnalysisCache

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        cache = ClaudeAnalysisCache(home: home)
    }

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        Array(try cache.analysis().sessions.prefix(max(limit, 0)))
    }

    public func loadUsage() throws -> UsageReport {
        try cache.analysis().usage
    }
}

final class ClaudeAnalysisCache: @unchecked Sendable {
    private let home: URL
    private let lock = NSLock()
    private var cached: Result<ClaudeAnalysis, Error>?

    init(home: URL) {
        self.home = home
    }

    func analysis() throws -> ClaudeAnalysis {
        lock.lock()
        defer { lock.unlock() }
        if let cached { return try cached.get() }
        let computed = Result { try ClaudeAnalysis.build(home: home) }
        cached = computed
        return try computed.get()
    }
}

struct ClaudeAnalysis {
    var sessions: [AgentSession] = []
    var usage: UsageReport = .empty

    /// A session counts as active if its latest non-ended event happened within this window.
    static let activeWindow: TimeInterval = 5 * 60

    static let usageNotes = [
        "Claude Code 在 ~/.claude/projects 本地记录每轮 token 用量",
        "按 message.id / requestId 去重，避免流式分片重复统计",
    ]

    static func build(home: URL) throws -> ClaudeAnalysis {
        let projectsDir = home.appendingPathComponent(".claude/projects", isDirectory: true)
        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: projectsDir.path, isDirectory: &isDirectory),
              isDirectory.boolValue
        else {
            return ClaudeAnalysis(sessions: [], usage: .empty)
        }

        let now = Date()
        var grouped: [String: [(scan: CachedClaudeScan, modified: Date)]] = [:]
        var livePaths = Set<String>()
        var keyedUsages: [String: CachedClaudeScan.Usage] = [:]
        var anonymousUsages: [CachedClaudeScan.Usage] = []

        let resolvedProjectsDir = projectsDir.resolvingSymlinksInPath().standardizedFileURL
        let projectsPath = resolvedProjectsDir.path
        if let enumerator = FileManager.default.enumerator(at: resolvedProjectsDir, includingPropertiesForKeys: nil) {
            for case let url as URL in enumerator where url.pathExtension == "jsonl" {
                let resolvedURL = url.resolvingSymlinksInPath().standardizedFileURL
                guard let stamp = FileStamp.of(resolvedURL.path) else { continue }
                livePaths.insert(resolvedURL.path)
                let modified = Date(timeIntervalSince1970: stamp.mtimeSec)
                let slug = Self.projectSlug(for: resolvedURL.path, under: projectsPath)
                guard let scan = ScanCache.shared.claudeScan(for: resolvedURL, stamp: stamp, loader: { fileURL in
                    ClaudeFileScanner.scan(url: fileURL, projectSlug: slug)
                }) else { continue }

                grouped[scan.sessionID, default: []].append((scan, modified))

                for item in scan.usages {
                    if let key = item.key {
                        if let existing = keyedUsages[key] {
                            if item.total > existing.total || (item.total == existing.total && item.d > existing.d) {
                                keyedUsages[key] = item
                            }
                        } else {
                            keyedUsages[key] = item
                        }
                    } else {
                        anonymousUsages.append(item)
                    }
                }
            }
        }

        ScanCache.shared.pruneClaude(under: projectsPath, keeping: livePaths)
        ScanCache.shared.flushIfDirty()

        var events: [UsageEvent] = []
        events.reserveCapacity(keyedUsages.count + anonymousUsages.count)
        for item in keyedUsages.values {
            events.append(Self.event(from: item))
        }
        for item in anonymousUsages {
            events.append(Self.event(from: item))
        }

        var sessions: [AgentSession] = []
        for (sessionID, parts) in grouped {
            let mainParts = parts.filter { !$0.scan.isSidechainOnly }
            let primaryParts = mainParts.isEmpty ? parts : mainParts
            let hasConversation = parts.contains { $0.scan.hasConversation || !$0.scan.usages.isEmpty }
            guard hasConversation else { continue }

            let orderedPrimary = primaryParts.sorted {
                Self.latestDate(of: $0) < Self.latestDate(of: $1)
            }
            guard let newestPrimary = orderedPrimary.last else { continue }

            let cwd = orderedPrimary.reversed().lazy.compactMap { nonEmpty($0.scan.cwd) }.first
                ?? parts.lazy.compactMap { nonEmpty($0.scan.cwd) }.first
            let slug = orderedPrimary.reversed().lazy.compactMap { nonEmpty($0.scan.projectSlug) }.first
                ?? parts.lazy.compactMap { nonEmpty($0.scan.projectSlug) }.first
            let project = cwd.map(basename) ?? slug.flatMap { Self.decodeProjectSlug($0, home: home) }

            let firstPrompt = orderedPrimary.lazy.compactMap { nonEmpty($0.scan.firstUserPrompt) }.first
                ?? parts.lazy.compactMap { nonEmpty($0.scan.firstUserPrompt) }.first
            let title = firstPrompt ?? project ?? "Claude 会话"

            let updatedAt = parts.map(Self.latestDate(of:)).max() ?? .distantPast
            let primaryLatestDate = Self.latestDate(of: newestPrimary)
            let isEnded = newestPrimary.scan.lastTurnEnded == true
            let isActive = now.timeIntervalSince(primaryLatestDate) < activeWindow && !isEnded

            sessions.append(AgentSession(
                agent: .claude,
                sessionID: sessionID,
                title: title,
                project: project,
                updatedAt: updatedAt,
                isActive: isActive,
                openURL: nil))
        }

        sessions.sort { $0.updatedAt > $1.updatedAt }
        return ClaudeAnalysis(sessions: sessions, usage: UsageReport(events: events, notes: usageNotes))
    }

    private static func latestDate(of part: (scan: CachedClaudeScan, modified: Date)) -> Date {
        if let ts = part.scan.lastEventDate {
            return Date(timeIntervalSince1970: ts)
        }
        return part.modified
    }

    private static func event(from usage: CachedClaudeScan.Usage) -> UsageEvent {
        UsageEvent(
            date: Date(timeIntervalSince1970: usage.d),
            input: usage.i,
            cached: usage.c ?? 0,
            cacheWrite: usage.w ?? 0,
            output: usage.o)
    }

    private static func projectSlug(for filePath: String, under projectsRoot: String) -> String? {
        let prefix = projectsRoot.hasSuffix("/") ? projectsRoot : projectsRoot + "/"
        guard filePath.hasPrefix(prefix) else { return nil }
        let relative = filePath.dropFirst(prefix.count)
        guard let slash = relative.firstIndex(of: "/") else { return nil }
        return nonEmpty(String(relative[..<slash]))
    }

    /// Converts a Claude Code directory slug (e.g. `-Users-alice-Desktop-Agent-Hub`) into a
    /// readable project name without breaking hyphens inside the project folder itself.
    static func decodeProjectSlug(_ slug: String, home: URL) -> String? {
        var text = slug
        while text.hasPrefix("-") {
            text.removeFirst()
        }
        guard !text.isEmpty else { return nil }

        let homeSlug = home.path
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            .replacingOccurrences(of: "/", with: "-")
        if !homeSlug.isEmpty {
            if text == homeSlug {
                return basename(home.path)
            }
            if text.hasPrefix(homeSlug + "-") {
                text = String(text.dropFirst(homeSlug.count + 1))
            }
        }

        for folder in ["Desktop-", "Documents-", "Projects-", "Developer-", "Work-", "src-", "code-", "repos-"] {
            if text.hasPrefix(folder), text.count > folder.count {
                text = String(text.dropFirst(folder.count))
                break
            }
        }
        return nonEmpty(text)
    }
}

/// Zero-copy JSONL scanner for a single Claude Code transcript file.
private struct ClaudeFileScanner {
    private static let usageMarker = Array(#""usage""#.utf8)
    private static let userMarker = Array(#""user""#.utf8)
    private static let assistantMarker = Array(#""assistant""#.utf8)
    private static let systemMarker = Array(#""system""#.utf8)
    private static let resultMarker = Array(#""result""#.utf8)
    private static let stopReasonMarker = Array(#""stop_reason""#.utf8)
    private static let sessionIDMarker = Array(#""sessionId""#.utf8)

    private static let skippedTitlePrefixes = [
        "<command-name",
        "<local-command",
        "<command-message",
        "<system-reminder",
        "<user-prompt-submit-hook",
        "<environment_context",
        "[Request interrupted",
    ]

    private var sessionID: String?
    private var cwd: String?
    private var firstUserPrompt: String?
    private var hasConversation = false
    private var isSidechainOnly = true
    private var lastEventDate: Double?
    private var lastTurnEnded: Bool?
    private var usages: [CachedClaudeScan.Usage] = []
    private var usageIndexByKey: [String: Int] = [:]

    static func scan(url: URL, projectSlug: String?) -> CachedClaudeScan? {
        var scanner = ClaudeFileScanner()
        var hadAnyLine = false

        do {
            try MappedLineScanner.scan(url: url, byteLimit: 512 << 20) { line in
                guard !line.isEmpty else { return true }
                hadAnyLine = true
                scanner.process(line)
                return true
            }
        } catch {
            return nil
        }

        guard hadAnyLine else { return nil }
        let resolvedID = scanner.sessionID ?? url.deletingPathExtension().lastPathComponent
        return CachedClaudeScan(
            sessionID: resolvedID,
            cwd: scanner.cwd,
            projectSlug: projectSlug,
            firstUserPrompt: scanner.firstUserPrompt,
            hasConversation: scanner.hasConversation,
            isSidechainOnly: scanner.isSidechainOnly,
            lastEventDate: scanner.lastEventDate,
            lastTurnEnded: scanner.lastTurnEnded,
            usages: scanner.usages)
    }

    private mutating func process(_ line: UnsafeRawBufferPointer) {
        let needsMeta = sessionID == nil || cwd == nil
        let hasUsage = rawBufferContains(line, Self.usageMarker)
        let hasRole = rawBufferContains(line, Self.userMarker) || rawBufferContains(line, Self.assistantMarker)
        let hasEnd = rawBufferContains(line, Self.systemMarker)
            || rawBufferContains(line, Self.resultMarker)
            || rawBufferContains(line, Self.stopReasonMarker)
        let hasSessionID = needsMeta && rawBufferContains(line, Self.sessionIDMarker)

        guard hasUsage || hasRole || hasEnd || hasSessionID else { return }
        guard let object = withNoCopyData(line, JSONCoding.decode) else { return }

        if sessionID == nil, let id = nonEmpty(object["sessionId"] as? String) {
            sessionID = id
        }
        if cwd == nil, let path = nonEmpty(object["cwd"] as? String) {
            cwd = path
        }

        let type = object["type"] as? String
        let isSidechain = (object["isSidechain"] as? Bool) == true
        let isMeta = (object["isMeta"] as? Bool) == true
        let eventDate = Self.parseTimestamp(object["timestamp"])

        if let type, type == "user" || type == "assistant" {
            hasConversation = true
            if !isSidechain {
                isSidechainOnly = false
            }
        }

        var turnEnded: Bool?
        if type == "user" {
            if !isMeta {
                turnEnded = false
            }
            if firstUserPrompt == nil, !isMeta, !isSidechain, (object["isCompactSummary"] as? Bool) != true,
               let prompt = Self.extractUserTitle(from: object) {
                firstUserPrompt = prompt
            }
        } else if type == "assistant" {
            let message = object["message"] as? [String: Any]
            let stopReason = nonEmpty(message?["stop_reason"] as? String)
            if stopReason == "end_turn" || stopReason == "stop_sequence" {
                turnEnded = true
            } else {
                turnEnded = false
            }

            if (object["isApiErrorMessage"] as? Bool) != true,
               let usage = message?["usage"] as? [String: Any] {
                recordUsage(usage, message: message, object: object, date: eventDate)
            }
        } else if type == "system" {
            let subtype = object["subtype"] as? String
            if subtype == "turn_duration" || subtype == "stop_hook_summary" {
                turnEnded = true
            }
        } else if type == "result" {
            turnEnded = true
        }

        if let eventDate {
            let ts = eventDate.timeIntervalSince1970
            if lastEventDate == nil || ts >= lastEventDate! {
                lastEventDate = ts
                if let turnEnded {
                    lastTurnEnded = turnEnded
                }
            }
        } else if let turnEnded, lastEventDate == nil {
            lastTurnEnded = turnEnded
        }
    }

    private mutating func recordUsage(_ usage: [String: Any], message: [String: Any]?, object: [String: Any], date: Date?) {
        func count(_ key: String) -> Int { max(0, (usage[key] as? NSNumber)?.intValue ?? 0) }
        let input = count("input_tokens")
        let cached = count("cache_read_input_tokens")
        let cacheWrite = count("cache_creation_input_tokens")
        let output = count("output_tokens")
        guard input + cached + cacheWrite + output > 0 else { return }

        let key = nonEmpty(message?["id"] as? String) ?? nonEmpty(object["requestId"] as? String)
        let entry = CachedClaudeScan.Usage(
            key: key,
            d: (date ?? .distantPast).timeIntervalSince1970,
            i: input,
            c: cached > 0 ? cached : nil,
            w: cacheWrite > 0 ? cacheWrite : nil,
            o: output)

        if let key, let existingIndex = usageIndexByKey[key] {
            let existing = usages[existingIndex]
            if entry.total > existing.total || (entry.total == existing.total && entry.d > existing.d) {
                usages[existingIndex] = entry
            }
        } else {
            if let key {
                usageIndexByKey[key] = usages.count
            }
            usages.append(entry)
        }
    }

    private static func parseTimestamp(_ value: Any?) -> Date? {
        if let string = value as? String {
            return DateParsing.parse(string)
        }
        if let number = value as? NSNumber {
            return DateParsing.epoch(number.int64Value)
        }
        return nil
    }

    private static func extractUserTitle(from object: [String: Any]) -> String? {
        guard let message = object["message"] as? [String: Any] else { return nil }
        if let role = message["role"] as? String, role != "user" { return nil }

        if let text = message["content"] as? String {
            return cleanUserTitle(text)
        }
        guard let blocks = message["content"] as? [[String: Any]] else { return nil }
        for block in blocks {
            guard block["type"] as? String == "text",
                  let text = block["text"] as? String,
                  let title = cleanUserTitle(text)
            else { continue }
            return title
        }
        return nil
    }

    private static func cleanUserTitle(_ raw: String) -> String? {
        let text = trimmed(raw)
        guard !text.isEmpty else { return nil }
        for prefix in skippedTitlePrefixes where text.hasPrefix(prefix) {
            return nil
        }
        return firstLine(of: text, limit: 60)
    }
}
