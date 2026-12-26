import Foundation

/// WorkBuddy (bundle `com.tencent.workbuddy.mac`).
///
/// Sessions are in `~/.workbuddy/workbuddy.db`; `workbuddy://chat/<id>` reopens one of them. Token
/// transcripts live under both `~/.workbuddy/projects` (desktop) and `~/.codebuddy/projects` (CLI).
/// Desktop credits are in `session_usage.credit_json` (keyed by UUIDv7 request IDs), and CLI
/// credits are parsed read-only from `~/.codebuddy/logs/**/*.log`.
public struct WorkBuddyProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .workbuddy, name: "WorkBuddy", bundleID: "com.tencent.workbuddy.mac")

    private let home: URL

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        self.home = home
    }

    private var database: URL { home.appendingPathComponent(".workbuddy/workbuddy.db") }
    private var transcripts: URL { home.appendingPathComponent(".workbuddy/projects", isDirectory: true) }
    private var cliTranscripts: URL { home.appendingPathComponent(".codebuddy/projects", isDirectory: true) }
    private var cliLogs: URL { home.appendingPathComponent(".codebuddy/logs", isDirectory: true) }

    private static let usageMarker = Array(#""usage""#.utf8)
    private static let creditLogMarker = Array("[SessionManager][credit]".utf8)
    private static let responseDoneMarker = Array("source=response_done".utf8)

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        let reader = try SQLiteReader.open(database.path)
        var sessions: [AgentSession] = []
        try reader.queryRows("""
            select id, custom_title, title, cwd, updated_at, status
            from sessions
            where deleted_at is null and coalesce(is_background_automation, 0) = 0
            order by updated_at desc
            limit \(max(limit, 1))
            """) { stmt in
            guard let id = SQLiteReader.columnString(stmt, 0),
                  let title = nonEmpty(SQLiteReader.columnString(stmt, 1))
                    ?? nonEmpty(SQLiteReader.columnString(stmt, 2)) else { return }
            sessions.append(AgentSession(
                agent: .workbuddy, sessionID: id, title: title,
                project: SQLiteReader.columnString(stmt, 3).map(basename),
                updatedAt: SQLiteReader.columnDate(stmt, 4) ?? .distantPast,
                isActive: isActiveStatus(SQLiteReader.columnString(stmt, 5)),
                openURL: URL(string: "workbuddy://chat/\(TextEncoding.pathComponent(id))")))
        }
        return sessions
    }

    public func loadUsage() throws -> UsageReport {
        var events: [UsageEvent] = []

        // Tokens: scan BOTH desktop (~/.workbuddy/projects) and CodeBuddy CLI (~/.codebuddy/projects).
        // WorkBuddy's `input_tokens` is the whole prompt, cached part included (`total_tokens` = input + output).
        for root in [transcripts, cliTranscripts] {
            var livePaths = Set<String>()
            if let enumerator = FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil) {
                for case let url as URL in enumerator where url.pathExtension == "jsonl" {
                    livePaths.insert(url.path)
                    events += ScanCache.shared.workBuddyEvents(for: url, loader: Self.readTranscript)
                }
            }
            ScanCache.shared.pruneWorkBuddy(under: root.path, keeping: livePaths)
        }

        // Desktop credits: keyed by UUIDv7 rootRequestId in `session_usage.credit_json`.
        var dbRequestIDs = Set<String>()
        if FileManager.default.fileExists(atPath: database.path) {
            let reader = try SQLiteReader.open(database.path)
            try reader.queryRows("""
                select s.updated_at, u.credit_json
                from session_usage u join sessions s on s.id = u.session_id
                where u.credit_json is not null
                """) { stmt in
                guard let raw = SQLiteReader.columnString(stmt, 1),
                      let ledger = JSONCoding.decode(Data(raw.utf8)) else { return }
                let fallbackDate = SQLiteReader.columnDate(stmt, 0) ?? .distantPast
                for (key, value) in ledger {
                    let rid = key.trimmingCharacters(in: .whitespaces).lowercased()
                    dbRequestIDs.insert(rid)
                    guard let credits = (value as? NSNumber)?.doubleValue, credits > 0 else { continue }
                    let date = Self.uuidv7Date(rid) ?? fallbackDate
                    events.append(UsageEvent(date: date, credits: credits))
                }
            }
        }

        // CLI credits: read-only scan of `~/.codebuddy/logs/**/*.log`, deduplicated against DB IDs & rotated logs.
        var liveLogPaths = Set<String>()
        var seenLogKeys = Set<String>()
        if let enumerator = FileManager.default.enumerator(at: cliLogs, includingPropertiesForKeys: nil) {
            for case let url as URL in enumerator where url.pathExtension == "log" {
                liveLogPaths.insert(url.path)
                let entries = ScanCache.shared.codeBuddyCredits(for: url, loader: Self.readCodeBuddyCreditLog)
                for entry in entries {
                    guard !entry.rid.isEmpty, entry.credit > 0, !dbRequestIDs.contains(entry.rid) else { continue }
                    let dedupKey = "\(entry.tsBracket)|\(entry.pid)|\(entry.rid)|\(entry.creditStr)"
                    guard seenLogKeys.insert(dedupKey).inserted else { continue }
                    let date = Self.uuidv7Date(entry.rid) ?? Date(timeIntervalSince1970: entry.fallbackDate)
                    events.append(UsageEvent(date: date, credits: entry.credit))
                }
            }
        }
        ScanCache.shared.pruneCodeBuddyLogs(under: cliLogs.path, keeping: liveLogPaths)
        ScanCache.shared.flushIfDirty()

        return UsageReport(events: events, notes: ["合并读取 WorkBuddy 桌面端与 CodeBuddy CLI 记录", "积分按请求 UUIDv7 时间戳归档（含桌面端库与 CLI 日志）"])
    }

    static func uuidv7Date(_ raw: String) -> Date? {
        let hex = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased().replacingOccurrences(of: "-", with: "")
        guard hex.count == 32 else { return nil }
        for byte in hex.utf8 {
            let isHex = (byte >= 0x30 && byte <= 0x39) || (byte >= 0x61 && byte <= 0x66)
            if !isHex { return nil }
        }
        let versionIndex = hex.index(hex.startIndex, offsetBy: 12)
        guard hex[versionIndex] == "7" else { return nil }
        let tsHex = String(hex.prefix(12))
        guard let ms = UInt64(tsHex, radix: 16),
              ms >= 1_577_836_800_000,
              ms < 4_102_444_800_000 else { return nil }
        return Date(timeIntervalSince1970: Double(ms) / 1000.0)
    }

    private static func valueAfter(_ prefix: String, in line: String, stopAt: Set<Character>) -> String? {
        guard let range = line.range(of: prefix) else { return nil }
        let tail = line[range.upperBound...]
        let end = tail.firstIndex(where: { stopAt.contains($0) }) ?? tail.endIndex
        let val = String(tail[..<end]).trimmingCharacters(in: .whitespaces)
        return val.isEmpty ? nil : val
    }

    private static func readCodeBuddyCreditLog(_ url: URL, stamp: FileStamp) throws -> [StoredCodeBuddyCredit] {
        var entries: [StoredCodeBuddyCredit] = []
        let stopCommaOrWS: Set<Character> = [",", " ", "\t", "\r", "\n"]
        let stopBracket: Set<Character> = ["]"]
        try MappedLineScanner.scan(url: url, byteLimit: 128 << 20) { line in
            guard rawBufferContains(line, creditLogMarker),
                  rawBufferContains(line, responseDoneMarker),
                  let text = String(bytes: line, encoding: .utf8)
            else { return true }
            let tsBracket: String
            if let open = text.firstIndex(of: "["),
               let close = text[text.index(after: open)...].firstIndex(of: "]") {
                tsBracket = text[text.index(after: open)..<close].trimmingCharacters(in: .whitespaces)
            } else {
                tsBracket = ""
            }
            let pid = valueAfter("[pid=", in: text, stopAt: stopBracket) ?? ""
            guard let ridRaw = valueAfter("rootRequestId=", in: text, stopAt: stopCommaOrWS),
                  let creditStr = valueAfter("credit=", in: text, stopAt: stopCommaOrWS),
                  let credit = Double(creditStr),
                  credit > 0
            else { return true }
            entries.append(StoredCodeBuddyCredit(
                tsBracket: tsBracket,
                pid: pid,
                rid: ridRaw.lowercased(),
                creditStr: creditStr,
                credit: credit,
                fallbackDate: stamp.mtimeSec
            ))
            return true
        }
        return entries
    }

    private static func readTranscript(_ url: URL) throws -> [UsageEvent] {
        var events: [UsageEvent] = []
        try MappedLineScanner.scan(url: url, byteLimit: 512 << 20) { line in
            guard rawBufferContains(line, usageMarker),
                  let object = withNoCopyData(line, JSONCoding.decode),
                  let usage = (object["message"] as? [String: Any])?["usage"] as? [String: Any]
            else { return true }
            func count(_ key: String) -> Int { (usage[key] as? NSNumber)?.intValue ?? 0 }
            let cached = count("cache_read_input_tokens"), output = count("output_tokens")
            let input = count("input_tokens") - cached
            guard input + output > 0 else { return true }
            let date = (object["timestamp"] as? NSNumber).map { DateParsing.epoch($0.int64Value) } ?? .distantPast
            events.append(UsageEvent(date: date, input: input, cached: cached, output: output))
            return true
        }
        return events
    }
}

/// Qoder CN (bundle `com.qodercn.app`).
///
/// Chat sessions are in the app's `main.sqlite`, which also keeps the tokens and credits of each
/// turn. No deep link to a conversation is known, so sessions reopen by switching to the app.
public struct QoderProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .qoder, name: "Qoder CN", bundleID: "com.qodercn.app")

    private let home: URL

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        self.home = home
    }

    private var database: URL {
        home.appendingPathComponent("Library/Application Support/com.qodercn.app.stable/main.sqlite")
    }

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        let reader = try SQLiteReader.open(database.path)
        var sessions: [AgentSession] = []
        try reader.queryRows("""
            select s.session_id, s.title, s.cwd, s.updated_at, s.created_at,
                   exists(select 1 from chat_session_active_turns t where t.session_id = s.session_id) as active
            from chat_sessions s
            where s.deleted_at is null and s.archived = 0 and s.session_kind = 'standard'
            order by s.updated_at desc
            limit \(max(limit, 1))
            """) { stmt in
            guard let id = SQLiteReader.columnString(stmt, 0) else { return }
            sessions.append(AgentSession(
                agent: .qoder, sessionID: id,
                title: nonEmpty(SQLiteReader.columnString(stmt, 1)) ?? "无标题",
                project: SQLiteReader.columnString(stmt, 2).map(basename),
                updatedAt: SQLiteReader.columnDate(stmt, 3) ?? SQLiteReader.columnDate(stmt, 4) ?? .distantPast,
                isActive: SQLiteReader.columnInt(stmt, 5) == 1,
                openURL: nil))
        }
        return sessions
    }

    public func loadUsage() throws -> UsageReport {
        let reader = try SQLiteReader.open(database.path)
        var events: [UsageEvent] = []
        // Every message of a turn repeats the turn's totals, so collapse each turn to its largest value.
        try reader.queryRows("""
            select coalesce(turn_id, message_id) as turn,
                   max(turn_total_tokens) as tokens, max(turn_credits) as credits,
                   max(coalesce(turn_started_at, created_at)) as at
            from chat_session_messages
            where turn_total_tokens is not null or turn_credits is not null
            group by turn
            """) { stmt in
            let tokens = Int(SQLiteReader.columnInt(stmt, 1) ?? 0)
            let credits = SQLiteReader.columnDouble(stmt, 2) ?? 0
            guard tokens > 0 || credits > 0 else { return }
            events.append(UsageEvent(date: SQLiteReader.columnDate(stmt, 3) ?? .distantPast, unspecified: tokens, credits: credits))
        }
        return UsageReport(events: events, notes: ["Qoder 只记录每轮的 token 总量，不区分输入和输出"])
    }
}

/// MiniMax Code (bundle `com.minimax.agent.cn`).
///
/// Sessions and per-request token usage (with model cost) are in `~/.minimax/v2/sqlite/runtime-state.sqlite`.
public struct MiniMaxProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .minimax, name: "MiniMax Code", bundleID: "com.minimax.agent.cn")

    private let home: URL

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        self.home = home
    }

    private var database: URL { home.appendingPathComponent(".minimax/v2/sqlite/runtime-state.sqlite") }

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        let reader = try SQLiteReader.open(database.path)
        var sessions: [AgentSession] = []
        try reader.queryRows("""
            select session_id, title, status, workspace_dir, updated_at_ms, created_at_ms
            from local_runtime_sessions
            where archived = 0 and visibility = 'visible' and session_kind = 'conversation'
            order by updated_at_ms desc
            limit \(max(limit, 1))
            """) { stmt in
            guard let id = SQLiteReader.columnString(stmt, 0) else { return }
            sessions.append(AgentSession(
                agent: .minimax, sessionID: id,
                title: Self.normalizeTitle(SQLiteReader.columnString(stmt, 1)),
                project: SQLiteReader.columnString(stmt, 3).map(basename),
                updatedAt: SQLiteReader.columnDate(stmt, 4) ?? SQLiteReader.columnDate(stmt, 5) ?? .distantPast,
                isActive: isActiveStatus(SQLiteReader.columnString(stmt, 2)),
                openURL: nil))
        }
        return sessions
    }

    /// Cleans verbose boilerplate on delegated review sessions so list rows stay distinguishable.
    static func normalizeTitle(_ raw: String?) -> String {
        guard let title = nonEmpty(raw) else { return "无标题" }
        let prefix = "你现在作为独立复核专家"
        guard title.hasPrefix(prefix) else { return title }
        for marker in ["审核重点：", "审核重点:"] {
            if let range = title.range(of: marker) {
                let focus = trimmed(String(title[range.upperBound...]))
                if !focus.isEmpty {
                    return focus.hasPrefix("独立复核")
                        ? String(focus.prefix(60))
                        : "独立复核 · " + String(focus.prefix(54))
                }
            }
        }
        if let start = title.range(of: "（类型："), let end = title[start.upperBound...].range(of: "）") {
            let kind = trimmed(String(title[start.upperBound..<end.lowerBound]))
            if !kind.isEmpty { return "独立复核 · \(kind)" }
        }
        let rest = trimmed(String(title.dropFirst(prefix.count)))
        return rest.isEmpty ? "独立复核" : "独立复核 · " + String(rest.prefix(54))
    }

    public func loadUsage() throws -> UsageReport {
        let reader = try SQLiteReader.open(database.path)
        var events: [UsageEvent] = []
        try reader.queryRows("""
            select ts, input_tokens, output_tokens, reasoning_tokens, cache_read_tokens, cache_write_tokens, cost_usd
            from local_runtime_token_usage
            """) { stmt in
            guard let date = SQLiteReader.columnDate(stmt, 0) else { return }
            events.append(UsageEvent(
                date: date,
                input: Int(SQLiteReader.columnInt(stmt, 1) ?? 0),
                cached: Int(SQLiteReader.columnInt(stmt, 4) ?? 0),
                cacheWrite: Int(SQLiteReader.columnInt(stmt, 5) ?? 0),
                output: Int(SQLiteReader.columnInt(stmt, 2) ?? 0),
                reasoning: Int(SQLiteReader.columnInt(stmt, 3) ?? 0),
                costUSD: SQLiteReader.columnDouble(stmt, 6) ?? 0))
        }
        return UsageReport(events: events, notes: ["按每次模型请求记录；一轮对话结束后才入库"])
    }
}
