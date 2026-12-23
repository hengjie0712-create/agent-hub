import Foundation

/// ZCode desktop app (bundle `dev.zcode.app`).
///
/// The sidebar's task list is `~/.zcode/v2/tasks-index.sqlite`. The agent runtime keeps
/// `~/.zcode/cli/db/db.sqlite` (per-request token usage, live session ownership) and writes a
/// per-session `~/.zcode/cli/rollout/model-io-<session>.jsonl` while it talks to a model. ZCode's
/// URL scheme only opens workspaces, so sessions are reopened by switching to the app.
public struct ZCodeProvider: AgentProvider {
    public let descriptor = AgentDescriptor(id: .zcode, name: "ZCode", bundleID: "dev.zcode.app")

    private let home: URL

    public init(home: URL = FileManager.default.homeDirectoryForCurrentUser) {
        self.home = home
    }

    private var tasksDatabase: URL { home.appendingPathComponent(".zcode/v2/tasks-index.sqlite") }
    private var runtimeDatabase: URL { home.appendingPathComponent(".zcode/cli/db/db.sqlite") }
    private var modelLogs: URL { home.appendingPathComponent(".zcode/cli/rollout", isDirectory: true) }

    /// A session that owns a runtime counts as running while its model log is this fresh.
    static let activeWindow: TimeInterval = 5 * 60

    public func loadSessions(limit: Int) throws -> [AgentSession] {
        let runtime = try? SQLiteReader.open(runtimeDatabase.path)
        let active = runtime.flatMap { try? activeSessions(using: $0) } ?? []
        let fetched = max(limit, 1)

        if FileManager.default.fileExists(atPath: tasksDatabase.path),
           let sessions = try? loadTasks(limit: fetched, active: active), !sessions.isEmpty {
            return sessions
        }
        // Older layouts only have the runtime's session table.
        let database = try runtime ?? SQLiteReader.open(runtimeDatabase.path)
        var sessions: [AgentSession] = []
        try database.queryRows("""
            select id, title, directory, time_updated
            from session
            where time_deleted is null and parent_id is null and task_type = 'interactive'
            order by time_updated desc
            limit \(fetched)
            """) { stmt in
            guard let id = SQLiteReader.columnString(stmt, 0),
                  let title = nonEmpty(SQLiteReader.columnString(stmt, 1)) else { return }
            sessions.append(AgentSession(
                agent: .zcode, sessionID: id, title: title,
                project: SQLiteReader.columnString(stmt, 2).map(basename),
                updatedAt: SQLiteReader.columnDate(stmt, 3) ?? .distantPast,
                isActive: active.contains(id), openURL: nil))
        }
        return sessions
    }

    private func loadTasks(limit: Int, active: Set<String>) throws -> [AgentSession] {
        let database = try SQLiteReader.open(tasksDatabase.path)
        var sessions: [AgentSession] = []
        try database.queryRows("""
            select t.task_id, t.title, t.cli_title, t.workspace_path, t.task_status, t.updated_at, t.pinned,
                   coalesce(p.name, '') as project_name
            from tasks t
            left join projects p on p.project_id = t.project_id
            where t.deleted = 0 and t.archived = 0
            order by t.pinned desc, t.updated_at desc
            limit \(limit * 4)
            """) { stmt in
            if sessions.count >= limit { return }
            // Rows without any title are bookkeeping stubs, not conversations.
            guard let id = SQLiteReader.columnString(stmt, 0),
                  let title = nonEmpty(SQLiteReader.columnString(stmt, 1))
                    ?? nonEmpty(SQLiteReader.columnString(stmt, 2)) else { return }
            let project = nonEmpty(SQLiteReader.columnString(stmt, 7)).map(Self.readableProject)
                ?? SQLiteReader.columnString(stmt, 3).map(basename).map(Self.readableProject)
            sessions.append(AgentSession(
                agent: .zcode, sessionID: id, title: title, project: project,
                updatedAt: SQLiteReader.columnDate(stmt, 5) ?? .distantPast,
                isActive: active.contains(id) || isActiveStatus(SQLiteReader.columnString(stmt, 4)),
                openURL: nil))
        }
        return sessions
    }

    /// Sessions that have a live runtime owner and talked to a model recently. Turn usage rows are
    /// only written when a turn ends, so they cannot show a turn in progress.
    private func activeSessions(using database: SQLiteReader) throws -> Set<String> {
        let now = Date()
        var active = Set<String>()
        try database.queryRows("select session_id from session_runtime_presence") { stmt in
            guard let id = SQLiteReader.columnString(stmt, 0) else { return }
            let log = modelLogs.appendingPathComponent("model-io-\(id).jsonl")
            guard let modified = try? log.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate else {
                active.insert(id)
                return
            }
            if now.timeIntervalSince(modified) <= Self.activeWindow {
                active.insert(id)
            }
        }
        try database.queryRows("select distinct session_id from turn_usage where status = 'running'") { stmt in
            if let id = SQLiteReader.columnString(stmt, 0) {
                active.insert(id)
            }
        }
        return active
    }

    /// Ad-hoc session workspaces are named "<timestamp>-<uuid>"; a readable label is clearer.
    static func readableProject(_ name: String) -> String {
        let parts = name.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
        if parts.count == 2, parts[0].allSatisfy(\.isNumber), parts[0].count >= 13, parts[1].count >= 32 {
            return "临时工作区"
        }
        return name
    }

    /// Every model request is one `model_usage` row, written once the request completes. ZCode's
    /// `input_tokens` includes the cached part, so it is split back out here.
    public func loadUsage() throws -> UsageReport {
        let database = try SQLiteReader.open(runtimeDatabase.path)
        var events: [UsageEvent] = []
        try database.queryRows("""
            select started_at, input_tokens, output_tokens, reasoning_tokens, cache_creation_input_tokens, cache_read_input_tokens
            from model_usage
            where status = 'completed'
            """) { stmt in
            guard let date = SQLiteReader.columnDate(stmt, 0) else { return }
            let cached = Int(SQLiteReader.columnInt(stmt, 5) ?? 0)
            let cacheWrite = Int(SQLiteReader.columnInt(stmt, 4) ?? 0)
            events.append(UsageEvent(
                date: date,
                input: Int(SQLiteReader.columnInt(stmt, 1) ?? 0) - cached - cacheWrite,
                cached: cached,
                cacheWrite: cacheWrite,
                output: Int(SQLiteReader.columnInt(stmt, 2) ?? 0),
                reasoning: Int(SQLiteReader.columnInt(stmt, 3) ?? 0)))
        }
        return UsageReport(events: events, notes: ["按每次模型请求记录；请求结束后才入库"])
    }
}
