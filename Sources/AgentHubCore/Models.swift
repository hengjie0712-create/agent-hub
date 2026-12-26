import Foundation

public enum AgentID: String, CaseIterable, Sendable, Hashable {
    case qoder, workbuddy, zcode, minimax, antigravity, codex, claude

    /// Canonical 3-tier display order: control plane, active CLI/desktop engines, secondary tools.
    public static let displayOrder: [AgentID] = [.antigravity, .zcode, .workbuddy, .minimax, .codex, .claude, .qoder]
}

public struct AgentDescriptor: Sendable, Equatable, Hashable {
    public let id: AgentID
    public let name: String
    public let bundleID: String

    public init(id: AgentID, name: String, bundleID: String) {
        self.id = id
        self.name = name
        self.bundleID = bundleID
    }
}

public struct AgentSession: Identifiable, Sendable, Equatable, Hashable {
    public var id: String { "\(agent.rawValue):\(sessionID)" }

    public let agent: AgentID
    public let sessionID: String
    public let title: String
    public let project: String?
    public let updatedAt: Date
    public let isActive: Bool
    /// Reopens this exact session, when the app has a deep link for it. Nil means "switch to the app".
    public let openURL: URL?

    public init(agent: AgentID, sessionID: String, title: String, project: String?, updatedAt: Date,
                isActive: Bool, openURL: URL?) {
        self.agent = agent
        self.sessionID = sessionID
        self.title = title
        self.project = project
        self.updatedAt = updatedAt
        self.isActive = isActive
        self.openURL = openURL
    }
}

// MARK: - Usage

/// One model call, normalised across agents. The token fields mean the same thing everywhere:
/// `input` counts only tokens that were not served from a cache, `cached` and `cacheWrite` the
/// ones that were, and `output` what the model produced.
public struct UsageEvent: Sendable, Equatable {
    public let date: Date
    public var input: Int
    public var cached: Int
    public var cacheWrite: Int
    public var output: Int
    public var reasoning: Int
    /// Tokens the app reports only as a grand total, with no breakdown to split them by.
    public var unspecified: Int
    public var costUSD: Double
    public var credits: Double

    public init(date: Date, input: Int = 0, cached: Int = 0, cacheWrite: Int = 0, output: Int = 0, reasoning: Int = 0,
                unspecified: Int = 0, costUSD: Double = 0, credits: Double = 0) {
        self.date = date
        self.input = max(0, input)
        self.cached = max(0, cached)
        self.cacheWrite = max(0, cacheWrite)
        self.output = max(0, output)
        self.reasoning = max(0, reasoning)
        self.unspecified = max(0, unspecified)
        self.costUSD = max(0, costUSD)
        self.credits = max(0, credits)
    }

    /// Whether this event is a model call, as opposed to a record that only carries credits.
    public var isCall: Bool { input + cached + cacheWrite + output + unspecified > 0 }
}

public struct TokenTotals: Sendable, Equatable {
    public var calls = 0
    public var input = 0
    public var cached = 0
    public var cacheWrite = 0
    public var output = 0
    public var reasoning = 0
    public var unspecified = 0
    public var costUSD: Double = 0
    public var credits: Double = 0

    public init() {}

    public mutating func add(_ event: UsageEvent) {
        if event.isCall { calls += 1 }
        input += event.input
        cached += event.cached
        cacheWrite += event.cacheWrite
        output += event.output
        reasoning += event.reasoning
        unspecified += event.unspecified
        costUSD += event.costUSD
        credits += event.credits
    }

    public var isZero: Bool { calls == 0 && costUSD == 0 && credits == 0 }

    /// Every token the app counted. Reasoning is part of `output`, so it is not added again.
    public var total: Int { input + cached + cacheWrite + output + unspecified }

    /// Share of the input tokens that were served from a cache; nil when there was no input.
    /// Tokens written into the cache are not a hit, so they stay out of the numerator.
    public var cacheHitRate: Double? {
        let totalInput = input + cached + cacheWrite
        return totalInput > 0 ? Double(cached) / Double(totalInput) : nil
    }
}

public enum UsagePeriod: String, CaseIterable, Sendable, Identifiable {
    case today = "今日"
    case week = "近 7 天"
    case month = "近 30 天"
    case all = "累计"

    public var id: String { rawValue }
}

/// What one app recorded about its own usage, built from the model calls it kept on disk.
public struct UsageReport: Sendable, Equatable {
    public var fiveHour: TokenTotals
    public var today: TokenTotals
    public var week: TokenTotals
    public var month: TokenTotals
    public var calendarMonth: TokenTotals
    public var all: TokenTotals
    public var lastUsed: Date?
    public var windows: [QuotaWindow]
    /// How the numbers were obtained, wherever that affects how they should be read.
    public var notes: [String]

    /// `week` and `month` are rolling windows ending at `now`; `today` starts at local midnight;
    /// `fiveHour` is a rolling 5-hour window; `calendarMonth` starts at the 1st of the local month.
    public init(events: [UsageEvent] = [], windows: [QuotaWindow] = [], notes: [String] = [], now: Date = Date()) {
        let startOfFiveHours = now.addingTimeInterval(-5 * 3600)
        let startOfToday = Calendar.current.startOfDay(for: now)
        let startOfWeek = now.addingTimeInterval(-7 * 86400)
        let startOfMonth = now.addingTimeInterval(-30 * 86400)
        let startOfCalendarMonth = Calendar.current.date(from: Calendar.current.dateComponents([.year, .month], from: now)) ?? startOfMonth

        var fiveHour = TokenTotals(), today = TokenTotals(), week = TokenTotals(), month = TokenTotals(), calendarMonth = TokenTotals(), all = TokenTotals()
        for event in events {
            all.add(event)
            if event.date >= startOfMonth { month.add(event) }
            if event.date >= startOfCalendarMonth { calendarMonth.add(event) }
            if event.date >= startOfWeek { week.add(event) }
            if event.date >= startOfToday { today.add(event) }
            if event.date >= startOfFiveHours { fiveHour.add(event) }
        }
        self.fiveHour = fiveHour
        self.today = today
        self.week = week
        self.month = month
        self.calendarMonth = calendarMonth
        self.all = all
        lastUsed = events.map(\.date).max()
        self.windows = windows
        self.notes = notes
    }

    public func totals(for period: UsagePeriod) -> TokenTotals {
        switch period {
        case .today: return today
        case .week: return week
        case .month: return month
        case .all: return all
        }
    }

    /// Whether the app left any usage or quota information on this Mac at all.
    public var isAvailable: Bool { !all.isZero || !windows.isEmpty }

    public static let empty = UsageReport()
}

public struct QuotaWindow: Sendable, Equatable, Identifiable {
    public var id: String { label }

    public let label: String
    public let usedPercent: Double
    public let resetsAt: Date?

    public init(label: String, usedPercent: Double, resetsAt: Date?) {
        self.label = label
        self.usedPercent = usedPercent
        self.resetsAt = resetsAt
    }
}

/// What an adapter needs to provide for one agent app.
public protocol AgentProvider: Sendable {
    var descriptor: AgentDescriptor { get }
    /// Reads the most recent sessions from the app's local store. Read-only.
    func loadSessions(limit: Int) throws -> [AgentSession]
    /// Reads the model calls and quota the app recorded on disk. Never calls the vendor's servers.
    func loadUsage() throws -> UsageReport
}
