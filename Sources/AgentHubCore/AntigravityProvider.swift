import Foundation

/// Antigravity (bundle `com.google.antigravity`).
///
/// Conversation titles live in `~/.gemini/antigravity/conversation_summaries.db`. Each conversation
/// also has a database of its own under `conversations/`, whose `steps` rows carry the token usage
/// of every model response in a protobuf blob. There is no deep link to a single conversation.
public struct AntigravityProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .antigravity, name: "Antigravity", bundleID: "com.google.antigravity")

    private let home: URL

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        self.home = home
    }

    private var database: URL {
        home.appendingPathComponent(".gemini/antigravity/conversation_summaries.db")
    }

    private var annotationsDir: URL {
        home.appendingPathComponent(".gemini/antigravity/annotations", isDirectory: true)
    }

    private var conversations: URL {
        home.appendingPathComponent(".gemini/antigravity/conversations", isDirectory: true)
    }

    private static let pbtxtQuotedRegex = try? NSRegularExpression(pattern: #""(?:\\.|[^"\\])*""#)
    private static let pbtxtArchivedRegex = try? NSRegularExpression(
        pattern: #"(?:^|\s)archived\s*:\s*(?:true|1)(?=\s|$)"#,
        options: [.caseInsensitive]
    )

    private func loadArchivedIDs(using reader: SQLiteReader) -> Set<String> {
        var seenAnn = Set<String>()
        var archived = Set<String>()
        let fm = FileManager.default
        if let files = try? fm.contentsOfDirectory(
            at: annotationsDir,
            includingPropertiesForKeys: nil,
            options: [.skipsHiddenFiles]
        ) {
            for file in files where file.pathExtension == "pbtxt" {
                let cid = file.deletingPathExtension().lastPathComponent
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !cid.isEmpty else { continue }
                seenAnn.insert(cid)
                guard let raw = try? String(contentsOf: file, encoding: .utf8) else { continue }
                let fullRange = NSRange(raw.startIndex..<raw.endIndex, in: raw)
                let stripped = Self.pbtxtQuotedRegex?.stringByReplacingMatches(
                    in: raw, options: [], range: fullRange, withTemplate: "\"\""
                ) ?? raw
                let strippedRange = NSRange(stripped.startIndex..<stripped.endIndex, in: stripped)
                if let match = Self.pbtxtArchivedRegex?.firstMatch(in: stripped, options: [], range: strippedRange),
                   match.range.location != NSNotFound {
                    archived.insert(cid)
                }
            }
        }

        var hasFTS = false
        try? reader.queryRows(
            "select 1 from sqlite_master where type = 'table' and name = 'conversations_fts' limit 1"
        ) { _ in hasFTS = true }
        if hasFTS {
            try? reader.queryRows(
                "select conversation_id from conversations_fts where chunk_index = -1 and archived = 1"
            ) { stmt in
                if let cid = SQLiteReader.columnString(stmt, 0)?.trimmingCharacters(in: .whitespacesAndNewlines),
                   !cid.isEmpty, !seenAnn.contains(cid) {
                    archived.insert(cid)
                }
            }
        }
        return archived
    }

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        let reader = try SQLiteReader.open(database.path)
        var columns = Set<String>()
        try? reader.queryRows("pragma table_info(conversation_summaries)") { stmt in
            if let name = SQLiteReader.columnString(stmt, 1) {
                columns.insert(name)
            }
        }
        var whereClauses = [
            "coalesce(parent_conversation_id, '') = ''",
            "coalesce(nesting_depth, 0) = 0"
        ]
        if columns.contains("killed") {
            whereClauses.append("coalesce(killed, 0) = 0")
        }
        if columns.contains("archived") {
            whereClauses.append("coalesce(archived, 0) = 0")
        }
        let archivedIDs = loadArchivedIDs(using: reader)
        let cap = max(limit, 1)
        var sessions: [AgentSession] = []
        try reader.queryRows("""
            select conversation_id, title, preview, last_modified_time, status, not_fully_idle, workspace_uris
            from conversation_summaries
            where \(whereClauses.joined(separator: " and "))
            order by last_modified_time desc
            """) { stmt in
            if sessions.count >= cap { return }
            guard let id = SQLiteReader.columnString(stmt, 0), !archivedIDs.contains(id) else { return }
            let title = nonEmpty(SQLiteReader.columnString(stmt, 1))
                ?? firstLine(of: SQLiteReader.columnString(stmt, 2) ?? "")
                ?? "无标题"
            let busy = SQLiteReader.columnInt(stmt, 5) == 1
            sessions.append(AgentSession(
                agent: .antigravity,
                sessionID: id,
                title: title,
                project: Self.workspace(SQLiteReader.columnString(stmt, 6)).map(basename),
                updatedAt: SQLiteReader.columnDate(stmt, 3) ?? .distantPast,
                isActive: busy || isActiveStatus(SQLiteReader.columnString(stmt, 4)),
                openURL: nil))
        }
        return sessions
    }

    public func loadUsage() throws -> UsageReport {
        var events: [UsageEvent] = []
        var livePaths = Set<String>()
        // Scan ALL conversation DBs (including child subagents/swarms) so usage totals stay complete.
        for file in try FileManager.default.contentsOfDirectory(at: conversations, includingPropertiesForKeys: nil)
        where file.pathExtension == "db" {
            livePaths.insert(file.path)
            events += ScanCache.shared.antigravityEvents(for: file, loader: Self.readConversation)
        }
        ScanCache.shared.pruneAntigravity(under: conversations.path, keeping: livePaths)
        ScanCache.shared.flushIfDirty()
        return UsageReport(events: events, notes: ["按每次模型响应记录", "额度与积分只保存在 Antigravity 的服务器端，本机没有"])
    }

    /// `workspace_uris` is a JSON array of `file://` URLs; the first one names the project folder.
    static func workspace(_ raw: String?) -> String? {
        guard let raw, let data = raw.data(using: .utf8),
              let urls = try? JSONSerialization.jsonObject(with: data) as? [String]
        else { return nil }
        for text in urls where text.hasPrefix("file://") {
            if let url = URL(string: text) { return url.path }
        }
        return nil
    }

    /// A step's metadata holds its start time in field 1 and the response's usage in field 9. Inside
    /// the usage, field 2 is the uncached input, field 5 the cached input, field 3 the output and
    /// field 10 the share of it spent on reasoning.
    private static func readConversation(_ url: URL, stamp: FileStamp) throws -> [UsageEvent] {
        let reader = try SQLiteReader.open(url.path)
        let fallbackDate = stamp.latestDate
        var events: [UsageEvent] = []
        try reader.queryRows("select metadata from steps") { stmt in
            guard let event = SQLiteReader.withColumnBlob(stmt, 0, { data -> UsageEvent? in
                guard let wanted = ProtobufFields.messages([1, 9], in: data),
                      let usage = wanted[9]?.first, let fields = ProtobufFields(usage),
                      let input = fields.first(2)?.int, let output = fields.first(3)?.int,
                      input + output > 0, input + output < 100_000_000
                else { return nil }
                return UsageEvent(
                    date: wanted[1]?.first.flatMap(timestamp) ?? fallbackDate,
                    input: input,
                    cached: fields.first(5)?.int ?? 0,
                    output: output,
                    reasoning: min(fields.first(10)?.int ?? 0, output))
            }).flatMap({ $0 }) else { return }
            events.append(event)
        }
        return events
    }

    /// A protobuf timestamp: field 1 the seconds, field 2 the nanoseconds.
    private static func timestamp(_ data: Data) -> Date? {
        guard let fields = ProtobufFields(data), let seconds = fields.first(1)?.int, seconds > 1_000_000_000 else { return nil }
        return Date(timeIntervalSince1970: Double(seconds) + Double(fields.first(2)?.int ?? 0) / 1e9)
    }
}
