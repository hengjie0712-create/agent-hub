import AppKit
import Combine
import Foundation
import AgentHubCore

// MARK: - Hub HTTP DTOs (http://127.0.0.1:17890)

struct HubWatchdogTopAlertDTO: Decodable {
    let conversation_id: String
    let title: String?
    let project_name: String?
    let workspace_path: String?
    let alert_level: String?
    let context_tokens: Int?
    let avg_latency_sec: Double?
    let reasons: [String]?
    let handoff_ready: Bool?
    let handoff_path: String?
    let handoff_prompt: String?
    let last_alert_at: String?
}

struct HubWatchdogSummaryDTO: Decodable {
    let enabled: Bool?
    let redCount: Int?
    let yellowCount: Int?
    let trackedCount: Int?
    let notifyYellow: Bool?
    let compressorAgent: String?
    let compressorModel: String?
    let topAlert: HubWatchdogTopAlertDTO?
}

struct HubOverviewDTO: Decodable {
    let generatedAt: String?
    let nativeAvailable: Bool?
    let activeRunsCount: Int?
    let readyExternalCount: Int?
    let cooldownCount: Int?
    let lowestQuotaPercent: Double?
    let agents: [HubAgentDTO]?
    let recentRuns: [HubRunDTO]?
    let routing: HubRoutingDTO?
    let watchdog: HubWatchdogSummaryDTO?
}

struct HubRoutingDTO: Decodable {
    let recommended: [String]?
    let tips: [String]?
}

struct HubQuotaPresetDTO: Decodable, Identifiable {
    let id: String
    let label: String
    let metric: String?
    let limit: Double?
}

struct HubQuotaSummaryDTO: Decodable {
    let source: String?
    let sourceLabel: String?
    let remainingPercent: Double?
    let usedPercent: Double?
    let summary: String?
    let presetId: String?
    let presets: [HubQuotaPresetDTO]?
    let calibrated: Bool?
    let basisNote: String?
}

struct HubAgentDTO: Decodable, Identifiable {
    let id: String
    let name: String?
    let shortName: String?
    let bundleId: String?
    let color: String?
    let installed: Bool?
    let running: Bool?
    var tier: String?
    let installHint: String?
    let activeRunCount: Int?
    let activeSessions: Int?
    let sessionCount: Int?
    let cli: HubCLIDTO?
    var budget: HubBudgetDTO?
    var models: HubModelsDTO?
    let usage: HubUsageDTO?
    var quota: HubQuotaSummaryDTO?
    let health: HubHealthDTO?
}

struct HubCLIDTO: Decodable {
    let available: Bool?
    let path: String?
    let version: String?
    let needsSetup: Bool?
    let note: String?
}

struct HubBudgetDTO: Decodable {
    let agent_id: String?
    let daily_token_limit: Int?
    let weekly_token_limit: Int?
    let monthly_credit_limit: Double?
    let cooldown_until: String?
    let cooldown_reason: String?
    let cooldown_active: Bool?
    let default_model: String?
    let role_hint: String?
    let enabled: Bool?
    let dormant: Bool?
    let quota_preset: String?
}

struct HubModelsDTO: Decodable {
    let currentModel: String?
    let currentEffort: String?
    let currentContext: String?
    let currentAdvisor: String?
    let defaultAdvisor: String?
    let supportsAdvisor: Bool?
    let advisorOptions: [HubModelOptionDTO]?
    let currentSpec: String?
    let options: [HubModelOptionDTO]?
}

struct HubModelOptionDTO: Decodable, Identifiable {
    let id: String
    let label: String
    let efforts: [String]?
}

struct HubUsageDTO: Decodable {
    let windows: [HubQuotaWindowDTO]?
    let notes: [String]?
}

struct HubQuotaWindowDTO: Decodable {
    let label: String
    let usedPercent: Double
    let remainingPercent: Double?
    let resetsAt: String?
    let resetsAtText: String?
    let source: String?
}

struct HubHealthDTO: Decodable {
    let status: String?
    let score: Int?
    let reasons: [String]?
}

struct HubStepSummaryDTO: Decodable {
    let total: Int?
    let running: Int?
    let succeeded: Int?
    let failed: Int?
    let max_round: Int?
}

struct HubRunDTO: Decodable, Identifiable {
    let id: String
    let kind: String?
    let title: String?
    let prompt: String?
    let mode: String?
    let status: String
    let agents: [String]?
    let created_at: String?
    let updated_at: String?
    let finished_at: String?
    let step_summary: HubStepSummaryDTO?

    var isActive: Bool { status == "queued" || status == "running" }
}

private struct HubBudgetUpdateResponse: Decodable {
    let ok: Bool?
    let budget: HubBudgetDTO?
    let models: HubModelsDTO?
    let quota: HubQuotaSummaryDTO?
}

struct DisplayQuotaWindow: Identifiable {
    let id: String
    let label: String
    let usedPercent: Double
    let remainingPercent: Double
    let resetText: String
    let source: String?
}

// MARK: - AppModel

@MainActor
final class AppModel: ObservableObject {
    struct AgentState: Identifiable {
        let descriptor: AgentDescriptor
        var installed = false
        var running = false
        var appURL: URL?
        var icon: NSImage?
        /// True when the last read of this app's local data failed (often just "never launched").
        var loadFailed = false

        var id: AgentID { descriptor.id }
    }

    /// Preferred priority order inside the Active Fleet grid.
    static let activeFleetOrder: [AgentID] = [.zcode, .workbuddy, .minimax, .codex, .claude, .qoder]

    @Published private(set) var agents: [AgentState] = []
    @Published private(set) var sessions: [AgentSession] = []
    @Published private(set) var usage: [AgentID: UsageReport] = [:]
    @Published private(set) var isRefreshing = false
    @Published private(set) var lastRefreshed: Date?
    /// Short-lived message shown in the footer.
    @Published var notice: String?

    // Hub daemon control-plane state (127.0.0.1:17890).
    @Published private(set) var hubConnected = false
    @Published private(set) var activeRunsCount = 0
    @Published private(set) var readyExternalCount = 0
    @Published private(set) var cooldownCount = 0
    @Published private(set) var lowestQuotaPercent: Double?
    @Published private(set) var hubAgents: [String: HubAgentDTO] = [:]
    @Published private(set) var recentRuns: [HubRunDTO] = []
    @Published private(set) var routingRecommended: [String] = []
    @Published private(set) var routingTips: [String] = []
    @Published private(set) var modelSavingAgent: String?
    @Published private(set) var watchdogRedCount = 0
    @Published private(set) var watchdogYellowCount = 0
    @Published private(set) var watchdogNotifyYellow = false
    @Published private(set) var watchdogTopAlert: HubWatchdogTopAlertDTO?
    @Published private(set) var pendingNotificationAlert: HubWatchdogTopAlertDTO?

    // Floating Singularity Pet & Bubble state (persisted via UserDefaults).
    @Published private(set) var petEnabled: Bool
    @Published private(set) var petSkin: PetSkin
    @Published private(set) var petSize: PetSizePreset
    @Published private(set) var petDockEdge: PetDockEdge
    @Published private(set) var petHoverExpandCompanion: Bool
    @Published private(set) var petNotificationChannel: PetNotificationChannel
    @Published private(set) var petBubble: PetBubbleItem?
    @Published private(set) var petBubbleHovered = false
    @Published private(set) var petBubbleToast: String?
    @Published private(set) var petBubbleSnoozedUntil: Date?
    @Published private(set) var handoffInFlightIDs: Set<String> = []
    @Published private(set) var sseConnected = false
    @Published private(set) var petAlertPulseDate: Date?

    private var seenAlertKeys: [String] = []
    private var seenAlertKeySet: Set<String> = []
    private var hasSeededAlertBaseline = false
    private var lastAutoBubbleAt: Date?
    private var bubbleTimer: Timer?
    private var bubbleRemainingSec: TimeInterval = 0
    private var bubbleTimerStartedAt: Date?
    private var eventStream: HubEventStream?
    private var debouncedRefreshTask: Task<Void, Never>?
    private var notifiedRunIDs: Set<String> = []
    private var lastNotifiedAlertKey = ""

    // Interface state lives on the model: the Command Line Tools toolchain ships without the
    // SwiftUI `@State` macro plugin, so views bind to these through `@ObservedObject`.
    @Published var tab: HubTab = .overview
    @Published var query = ""
    @Published var hotKeyRegistered = false
    @Published var ecosystemExpanded = false
    /// Which time range the usage page adds up. Changed through `selectUsagePeriod`, which also keeps it.
    @Published var usagePeriod: UsagePeriod

    static let usagePeriodKey = "usagePeriod"
    static let petEnabledKey = "petEnabled"
    static let petSkinKey = "petSkin"
    static let petSkinNestSeededKey = "petSkinNestSeededV09"
    static let petSizeKey = "petSize"
    static let petDockEdgeKey = "petDockEdge"
    static let petHoverExpandKey = "petHoverExpandCompanion"
    static let petEdgeAutoHideSeededKey = "petEdgeAutoHideSeededV09"
    static let petClickToOpenSeededKey = "petClickToOpenSeededV091"
    static let petNotificationChannelKey = "petNotificationChannel"
    static let petSeenAlertKeysKey = "petSeenAlertKeys"

    private(set) var baseURL: URL
    private let session: URLSession
    var onCompanionMessageUpdate: ((CompanionMessageUpdateEventDTO) -> Void)?
    var onCompanionReply: ((CompanionReplyEventDTO) -> Void)?
    var onProactiveInsight: ((ProactiveInsightDTO) -> Void)?
    var onShouldSuppressProactiveBubble: (() -> Bool)?
    private var refreshInFlight = false
    private var hubRefreshInFlight = false

    private static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    private static let isoPlain = ISO8601DateFormatter()

    init(baseURL: URL = DaemonManager.baseURL) {
        self.baseURL = baseURL
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 6.0
        cfg.timeoutIntervalForResource = 10.0
        self.session = URLSession(configuration: cfg)

        // A week is the default: "today" reads as "no record" for every app not opened since midnight.
        let defaults = UserDefaults.standard
        let savedPeriod = defaults.string(forKey: Self.usagePeriodKey)
        usagePeriod = UsagePeriod(rawValue: savedPeriod ?? "") ?? .week

        if defaults.object(forKey: Self.petEnabledKey) == nil {
            petEnabled = true
        } else {
            petEnabled = defaults.bool(forKey: Self.petEnabledKey)
        }
        if !defaults.bool(forKey: Self.petSkinNestSeededKey) {
            defaults.set(true, forKey: Self.petSkinNestSeededKey)
            defaults.set(PetSkin.nest.rawValue, forKey: Self.petSkinKey)
            petSkin = .nest
        } else {
            petSkin = PetSkin(rawValue: defaults.string(forKey: Self.petSkinKey) ?? "") ?? .nest
        }
        petSize = PetSizePreset(rawValue: defaults.string(forKey: Self.petSizeKey) ?? "") ?? .standard
        if !defaults.bool(forKey: Self.petEdgeAutoHideSeededKey) {
            defaults.set(true, forKey: Self.petEdgeAutoHideSeededKey)
            defaults.set(PetDockEdge.right.rawValue, forKey: Self.petDockEdgeKey)
            defaults.set(false, forKey: Self.petHoverExpandKey)
            defaults.set(0.985, forKey: "petPosU")
            defaults.set(0.02, forKey: "petPosV")
            petDockEdge = .right
            petHoverExpandCompanion = false
        } else {
            petDockEdge = PetDockEdge(rawValue: defaults.string(forKey: Self.petDockEdgeKey) ?? "") ?? .right
            if defaults.object(forKey: Self.petHoverExpandKey) == nil {
                petHoverExpandCompanion = false
            } else {
                petHoverExpandCompanion = defaults.bool(forKey: Self.petHoverExpandKey)
            }
        }
        if !defaults.bool(forKey: Self.petClickToOpenSeededKey) {
            defaults.set(true, forKey: Self.petClickToOpenSeededKey)
            defaults.set(false, forKey: Self.petHoverExpandKey)
            petHoverExpandCompanion = false
        }
        petNotificationChannel = PetNotificationChannel(rawValue: defaults.string(forKey: Self.petNotificationChannelKey) ?? "") ?? .petBubbleOnly
        if let savedKeys = defaults.stringArray(forKey: Self.petSeenAlertKeysKey) {
            seenAlertKeys = savedKeys
            seenAlertKeySet = Set(savedKeys)
            hasSeededAlertBaseline = true
        }

        agents = AgentID.displayOrder.compactMap { AgentCatalog.all[$0] }.map { AgentState(descriptor: $0) }
        scanInstalledApps()
    }

    // MARK: - Pet Computed State & Preferences

    var petBaseState: PetBaseState {
        if watchdogRedCount > 0 { return .alertRed(watchdogRedCount) }
        if watchdogNotifyYellow && watchdogYellowCount > 0 { return .alertYellow(watchdogYellowCount) }
        if activeRunsCount > 0 { return .active(activeRunsCount) }
        return .idle
    }

    var activeSatelliteAgentIDs: Set<String> {
        var out = Set<String>()
        for (id, dto) in hubAgents where (dto.activeRunCount ?? 0) > 0 {
            out.insert(id)
        }
        return out
    }

    var cooldownSatelliteAgentIDs: Set<String> {
        var out = Set<String>()
        for (id, dto) in hubAgents where dto.budget?.cooldown_active == true {
            out.insert(id)
        }
        return out
    }

    var installedSatelliteAgentIDs: Set<String> {
        var out = Set(agents.filter(\.installed).map { $0.id.rawValue })
        for (id, dto) in hubAgents where dto.installed == true {
            out.insert(id)
        }
        return out
    }

    var isPetBubbleSnoozed: Bool {
        guard let until = petBubbleSnoozedUntil else { return false }
        return until > Date()
    }

    func setPetEnabled(_ enabled: Bool) {
        petEnabled = enabled
        UserDefaults.standard.set(enabled, forKey: Self.petEnabledKey)
        if !enabled {
            dismissPetBubble()
        }
    }

    func setPetSkin(_ skin: PetSkin) {
        petSkin = skin
        UserDefaults.standard.set(skin.rawValue, forKey: Self.petSkinKey)
    }

    func setPetSize(_ size: PetSizePreset) {
        petSize = size
        UserDefaults.standard.set(size.rawValue, forKey: Self.petSizeKey)
    }

    func setPetDockEdge(_ edge: PetDockEdge) {
        petDockEdge = edge
        UserDefaults.standard.set(edge.rawValue, forKey: Self.petDockEdgeKey)
    }

    func setPetHoverExpandCompanion(_ enabled: Bool) {
        petHoverExpandCompanion = enabled
        UserDefaults.standard.set(enabled, forKey: Self.petHoverExpandKey)
    }

    func setPetNotificationChannel(_ channel: PetNotificationChannel) {
        petNotificationChannel = channel
        UserDefaults.standard.set(channel.rawValue, forKey: Self.petNotificationChannelKey)
        if channel == .systemBannerOnly {
            dismissPetBubble()
        }
    }

    func snoozePetBubble(minutes: Int) {
        petBubbleSnoozedUntil = Date().addingTimeInterval(TimeInterval(max(1, minutes) * 60))
        dismissPetBubble()
        showNotice("桌宠气泡已暂停 \(minutes) 分钟")
    }

    func clearPetBubbleSnooze() {
        petBubbleSnoozedUntil = nil
        showNotice("已恢复桌宠气泡提醒")
    }

    func triggerPetAlertPulse() {
        petAlertPulseDate = Date()
    }

    /// Configures demo/snapshot state for offscreen rendering verification.
    func applyPetSnapshotDemo(state: String, skin: PetSkin) {
        petEnabled = true
        petSkin = skin
        hubConnected = true
        switch state {
        case "active":
            activeRunsCount = 2
            watchdogRedCount = 0
            watchdogYellowCount = 0
            watchdogNotifyYellow = false
            petBubble = nil
            petDockEdge = .none
            var updated = hubAgents
            for id in ["codex", "workbuddy"] {
                updated[id] = HubAgentDTO(
                    id: id, name: id, shortName: id, bundleId: nil, color: nil,
                    installed: true, running: true, tier: "active", installHint: nil,
                    activeRunCount: 1, activeSessions: 1, sessionCount: 1,
                    cli: nil, budget: nil, models: nil, usage: nil, quota: nil, health: nil
                )
            }
            hubAgents = updated
        case "alert":
            activeRunsCount = 0
            watchdogRedCount = 3
            watchdogYellowCount = 0
            watchdogNotifyYellow = false
            petDockEdge = .none
            petAlertPulseDate = Date()
            petBubble = PetBubbleItem(
                id: "snapshot-alert",
                kind: .watchdogAlert(
                    convId: "demo-conv",
                    title: "review_quant_strategy_alpha",
                    projectName: "AgentHub Demo",
                    level: "red",
                    tokens: 415000,
                    reason: "上下文达 415K tokens（红灯线 400K），增量交接单已就绪。",
                    handoffReady: true,
                    handoffPrompt: nil,
                    alertAt: "2026-12-26T06:40:00Z",
                    extraRedCount: 2
                ),
                createdAt: Date(),
                autoHideSeconds: 60
            )
        case "docked":
            activeRunsCount = 0
            watchdogRedCount = 1
            watchdogYellowCount = 0
            petDockEdge = .right
            petBubble = nil
        default: // idle
            activeRunsCount = 0
            watchdogRedCount = 0
            watchdogYellowCount = 0
            petDockEdge = .none
            petBubble = nil
        }
    }

    // MARK: - SSE Real-time Event Stream

    func startEventStream() {
        if eventStream != nil { return }
        let stream = HubEventStream(
            baseURL: baseURL,
            tokenProvider: { [weak self] in self?.hubAuthToken() },
            onEvent: { [weak self] eventName, data, _ in
                self?.handleSSEEvent(name: eventName, data: data)
            },
            onConnectionChange: { [weak self] connected in
                self?.sseConnected = connected
            }
        )
        eventStream = stream
        stream.start()
    }

    func stopEventStream() {
        eventStream?.stop()
        eventStream = nil
        debouncedRefreshTask?.cancel()
        debouncedRefreshTask = nil
        invalidateBubbleTimer()
    }

    private func scheduleDebouncedHubRefresh(delayMs: UInt64 = 800) {
        debouncedRefreshTask?.cancel()
        debouncedRefreshTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: delayMs * 1_000_000)
            guard !Task.isCancelled else { return }
            await self?.refreshHubState()
        }
    }

    private func handleSSEEvent(name: String, data: Data) {
        switch name {
        case "watchdog_alert":
            guard let dto = try? JSONDecoder().decode(HubWatchdogAlertEventDTO.self, from: data) else {
                scheduleDebouncedHubRefresh(delayMs: 300)
                return
            }
            let lvl = dto.alert_level ?? "yellow"
            let alertAt = dto.last_alert_at ?? ""
            let tok = dto.context_tokens ?? 0
            let reason = dto.reasons?.first ?? "上下文水位偏高"
            // Ignore stale replayed alerts older than 5 minutes.
            if let dt = Self.parseISO(alertAt), Date().timeIntervalSince(dt) > 300 {
                scheduleDebouncedHubRefresh(delayMs: 500)
                return
            }
            routeWatchdogAlert(
                convId: dto.conversation_id,
                title: dto.title ?? String(dto.conversation_id.prefix(8)),
                projectName: dto.project_name ?? "",
                level: lvl,
                tokens: tok,
                reason: reason,
                handoffReady: dto.handoff_ready == true,
                handoffPrompt: dto.prompt,
                alertAt: alertAt,
                fromPolling: false
            )
            scheduleDebouncedHubRefresh(delayMs: 500)

        case "run_update":
            if let dto = try? JSONDecoder().decode(HubRunUpdateEventDTO.self, from: data) {
                let rid = dto.resolvedId
                let st = (dto.status ?? "").lowercased()
                if !rid.isEmpty && (st == "succeeded" || st == "failed") && !notifiedRunIDs.contains(rid) {
                    notifiedRunIDs.insert(rid)
                    if notifiedRunIDs.count > 120 {
                        notifiedRunIDs.removeFirst()
                    }
                    let succeeded = st == "succeeded"
                    let canShowRunBubble = petEnabled
                        && petNotificationChannel != .systemBannerOnly
                        && !isPetBubbleSnoozed
                        && (petBubble == nil || petBubble?.isRedAlert != true)
                    if canShowRunBubble {
                        let agList = dto.agents ?? []
                        let agText = agList.isEmpty ? "外部 CLI" : agList.map { shortName(for: $0) }.joined(separator: "、")
                        let item = PetBubbleItem(
                            id: "run|\(rid)|\(st)",
                            kind: .runFinished(
                                runId: rid,
                                title: (dto.title?.isEmpty == false ? dto.title! : "后台编排任务"),
                                agents: agList,
                                succeeded: succeeded,
                                summary: succeeded ? "\(agText) 执行完成" : "\(agText) 执行失败，请打开工作台查看详情"
                            ),
                            createdAt: Date(),
                            autoHideSeconds: succeeded ? 5.0 : 10.0
                        )
                        presentPetBubble(item)
                    }
                }
            }
            scheduleDebouncedHubRefresh(delayMs: 800)

        case "watchdog_update":
            scheduleDebouncedHubRefresh(delayMs: 800)

        case "companion_message_update":
            if let dto = try? JSONDecoder().decode(CompanionMessageUpdateEventDTO.self, from: data) {
                onCompanionMessageUpdate?(dto)
            }

        case "companion_reply":
            if let dto = try? JSONDecoder().decode(CompanionReplyEventDTO.self, from: data) {
                onCompanionReply?(dto)
                let suppressed = onShouldSuppressProactiveBubble?() ?? false
                let canShow = petEnabled
                    && !suppressed
                    && petNotificationChannel != .systemBannerOnly
                    && !isPetBubbleSnoozed
                    && (petBubble == nil || petBubble?.isRedAlert != true)
                if canShow && (dto.is_background == true) {
                    let agName = dto.agent_id.flatMap { $0.isEmpty ? nil : shortName(for: $0) } ?? ""
                    let item = PetBubbleItem(
                        id: "comp|\(dto.message_id)",
                        kind: .companionReply(
                            threadId: dto.thread_id,
                            title: dto.status == "failed" ? "后台慢跑失败" : "后台慢跑完成",
                            preview: dto.preview ?? "",
                            agentName: agName,
                            isBackground: true
                        ),
                        createdAt: Date(),
                        autoHideSeconds: 9.0
                    )
                    presentPetBubble(item)
                }
            }

        case "proactive_insight":
            if let dto = try? JSONDecoder().decode(ProactiveInsightDTO.self, from: data) {
                onProactiveInsight?(dto)
                let suppressed = onShouldSuppressProactiveBubble?() ?? false
                let canShow = petEnabled
                    && !suppressed
                    && petNotificationChannel != .systemBannerOnly
                    && !isPetBubbleSnoozed
                    && (petBubble == nil || petBubble?.isRedAlert != true)
                if canShow && dto.status == "unread" {
                    let item = PetBubbleItem(
                        id: "insight|\(dto.id)",
                        kind: .proactiveInsight(
                            insightId: dto.id,
                            category: dto.category,
                            title: dto.title,
                            body: dto.body,
                            suggestedPrompt: dto.suggested_prompt ?? ""
                        ),
                        createdAt: Date(),
                        autoHideSeconds: 11.0
                    )
                    presentPetBubble(item)
                }
            }

        default:
            break
        }
    }

    // MARK: - Single-Channel Notification Router & Bubble Lifecycle

    private func recordSeenAlertKey(_ key: String) {
        if seenAlertKeySet.contains(key) { return }
        seenAlertKeySet.insert(key)
        seenAlertKeys.append(key)
        if seenAlertKeys.count > 100 {
            let removed = seenAlertKeys.removeFirst()
            seenAlertKeySet.remove(removed)
        }
        UserDefaults.standard.set(seenAlertKeys, forKey: Self.petSeenAlertKeysKey)
    }

    private func routeWatchdogAlert(
        convId: String,
        title: String,
        projectName: String,
        level: String,
        tokens: Int,
        reason: String,
        handoffReady: Bool,
        handoffPrompt: String?,
        alertAt: String,
        fromPolling: Bool
    ) {
        guard level == "red" || (level == "yellow" && watchdogNotifyYellow) else { return }
        let key = "\(convId)|\(level)|\(alertAt)"
        guard !alertAt.isEmpty, key != lastNotifiedAlertKey, !seenAlertKeySet.contains(key) else { return }

        // On very first polling pass with no persisted history, seed baseline silently without popping stale alerts.
        if fromPolling && !hasSeededAlertBaseline {
            hasSeededAlertBaseline = true
            recordSeenAlertKey(key)
            lastNotifiedAlertKey = key
            return
        }
        hasSeededAlertBaseline = true
        lastNotifiedAlertKey = key
        recordSeenAlertKey(key)

        // Pulse the floating pet briefly for attention.
        if level == "red" || level == "yellow" {
            petAlertPulseDate = Date()
        }

        let usePetBubble = petEnabled && petNotificationChannel != .systemBannerOnly
        let useSystemBanner = !petEnabled || petNotificationChannel != .petBubbleOnly

        if usePetBubble && !isPetBubbleSnoozed {
            let isEscalation = level == "red" && (petBubble?.isRedAlert != true)
            let now = Date()
            let withinThrottle = lastAutoBubbleAt.map { now.timeIntervalSince($0) < 15.0 } ?? false
            if petBubble == nil || isEscalation || !withinThrottle {
                lastAutoBubbleAt = now
                let extra = max(0, (level == "red" ? watchdogRedCount - 1 : 0))
                let item = PetBubbleItem(
                    id: key,
                    kind: .watchdogAlert(
                        convId: convId,
                        title: title,
                        projectName: projectName,
                        level: level,
                        tokens: tokens,
                        reason: reason,
                        handoffReady: handoffReady,
                        handoffPrompt: handoffPrompt,
                        alertAt: alertAt,
                        extraRedCount: extra
                    ),
                    createdAt: now,
                    autoHideSeconds: level == "red" ? 14.0 : 8.0
                )
                presentPetBubble(item)
            }
        }

        if useSystemBanner {
            pendingNotificationAlert = HubWatchdogTopAlertDTO(
                conversation_id: convId,
                title: title,
                project_name: projectName,
                workspace_path: nil,
                alert_level: level,
                context_tokens: tokens,
                avg_latency_sec: nil,
                reasons: [reason],
                handoff_ready: handoffReady,
                handoff_path: nil,
                handoff_prompt: handoffPrompt,
                last_alert_at: alertAt
            )
        }
    }

    func presentPetBubble(_ item: PetBubbleItem) {
        petBubbleToast = nil
        petBubble = item
        petBubbleHovered = false
        startBubbleTimer(seconds: item.autoHideSeconds)
    }

    func dismissPetBubble() {
        invalidateBubbleTimer()
        petBubbleHovered = false
        petBubbleToast = nil
        petBubble = nil
    }

    func setPetBubbleHovered(_ hovered: Bool) {
        guard petBubbleHovered != hovered else { return }
        petBubbleHovered = hovered
        guard petBubble != nil else { return }
        if hovered {
            if let started = bubbleTimerStartedAt {
                bubbleRemainingSec = max(3.0, bubbleRemainingSec - Date().timeIntervalSince(started))
            }
            invalidateBubbleTimer()
        } else {
            let resumeSec = max(3.0, bubbleRemainingSec > 0 ? bubbleRemainingSec : 6.0)
            startBubbleTimer(seconds: resumeSec)
        }
    }

    private func startBubbleTimer(seconds: TimeInterval) {
        invalidateBubbleTimer()
        bubbleRemainingSec = seconds
        bubbleTimerStartedAt = Date()
        let timer = Timer(timeInterval: seconds, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self, !self.petBubbleHovered else { return }
                self.dismissPetBubble()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        bubbleTimer = timer
    }

    private func invalidateBubbleTimer() {
        bubbleTimer?.invalidate()
        bubbleTimer = nil
        bubbleTimerStartedAt = nil
    }

    private static func parseISO(_ raw: String) -> Date? {
        guard !raw.isEmpty else { return nil }
        return isoFractional.date(from: raw) ?? isoPlain.date(from: raw)
    }

    var installedAgents: [AgentState] { agents.filter(\.installed) }

    var antigravityState: AgentState? {
        agents.first { $0.id == .antigravity }
    }

    func tier(of id: AgentID) -> String {
        if let t = hubAgents[id.rawValue]?.tier, !t.isEmpty {
            return t
        }
        if id == .antigravity { return "core" }
        let isInstalled = agents.first(where: { $0.id == id })?.installed ?? false
        if !isInstalled { return "uninstalled" }
        if id == .qoder { return "dormant" }
        return "active"
    }

    func isDormant(id: AgentID) -> Bool {
        if let b = hubAgents[id.rawValue]?.budget?.dormant { return b }
        return tier(of: id) == "dormant"
    }

    func isInstalledForFleet(_ state: AgentState) -> Bool {
        if state.installed { return true }
        if let hub = hubAgents[state.id.rawValue] {
            if hub.installed == true || hub.cli?.available == true { return true }
        }
        return false
    }

    /// Installed non-dormant external agents, `Working` first, then ZCode → WorkBuddy → MiniMax → Codex → Claude.
    var activeFleetAgents: [AgentState] {
        let external = agents.filter { state in
            guard state.id != .antigravity else { return false }
            let t = tier(of: state.id)
            if t == "dormant" || t == "uninstalled" { return false }
            return isInstalledForFleet(state)
        }
        return external.sorted { lhs, rhs in
            let la = hubAgents[lhs.id.rawValue]?.activeRunCount ?? 0
            let ra = hubAgents[rhs.id.rawValue]?.activeRunCount ?? 0
            if (la > 0) != (ra > 0) { return la > 0 }
            let li = Self.activeFleetOrder.firstIndex(of: lhs.id) ?? 99
            let ri = Self.activeFleetOrder.firstIndex(of: rhs.id) ?? 99
            return li < ri
        }
    }

    /// Dormant or uninstalled external agents tucked in the collapsible bottom drawer.
    var ecosystemAgents: [AgentState] {
        agents.filter { state in
            guard state.id != .antigravity else { return false }
            let t = tier(of: state.id)
            return t == "dormant" || t == "uninstalled" || !isInstalledForFleet(state)
        }.sorted { lhs, rhs in
            let lt = isInstalledForFleet(lhs) ? 0 : 1
            let rt = isInstalledForFleet(rhs) ? 0 : 1
            if lt != rt { return lt < rt }
            let li = Self.activeFleetOrder.firstIndex(of: lhs.id) ?? 99
            let ri = Self.activeFleetOrder.firstIndex(of: rhs.id) ?? 99
            return li < ri
        }
    }

    /// The usage page's period picker lands here, so the choice survives a relaunch.
    func selectUsagePeriod(_ period: UsagePeriod) {
        usagePeriod = period
        UserDefaults.standard.set(period.rawValue, forKey: Self.usagePeriodKey)
    }

    func name(of id: AgentID) -> String {
        agents.first { $0.id == id }?.descriptor.name ?? id.rawValue
    }

    func shortName(of id: AgentID) -> String {
        if let sn = hubAgents[id.rawValue]?.shortName, !sn.isEmpty { return sn }
        switch id {
        case .antigravity: return "Antigravity"
        case .workbuddy: return "WorkBuddy"
        case .zcode: return "ZCode"
        case .minimax: return "MiniMax"
        case .codex: return "Codex"
        case .claude: return "Claude"
        case .qoder: return "Qoder"
        }
    }

    func shortName(for rawID: String) -> String {
        if let id = AgentID(rawValue: rawID) { return shortName(of: id) }
        return rawID
    }

    func icon(for id: AgentID) -> NSImage? {
        agents.first { $0.id == id }?.icon
    }

    func hubAgent(for id: AgentID) -> HubAgentDTO? {
        hubAgents[id.rawValue]
    }

    func quotaSummary(for id: AgentID) -> HubQuotaSummaryDTO? {
        hubAgents[id.rawValue]?.quota
    }

    func sessionCount(of id: AgentID) -> Int {
        sessions.filter { $0.agent == id }.count
    }

    func activeCount(of id: AgentID) -> Int {
        sessions.filter { $0.agent == id && $0.isActive }.count
    }

    /// Returns merged quota windows, preferring live daemon windows (covers Antigravity & Codex).
    func quotaWindows(for id: AgentID) -> [DisplayQuotaWindow] {
        if let live = hubAgents[id.rawValue]?.usage?.windows, !live.isEmpty {
            return live.map { w in
                let used = max(0, min(100, w.usedPercent))
                let remaining = max(0, min(100, w.remainingPercent ?? (100 - used)))
                let reset = Self.formatResetText(resetsAtText: w.resetsAtText, resetsAt: w.resetsAt)
                return DisplayQuotaWindow(
                    id: "\(id.rawValue):\(w.label)",
                    label: w.label,
                    usedPercent: used,
                    remainingPercent: remaining,
                    resetText: reset,
                    source: w.source
                )
            }
        }
        guard let local = usage[id]?.windows, !local.isEmpty else { return [] }
        return local.map { w in
            let used = max(0, min(100, w.usedPercent))
            let reset = w.resetsAt.map { "\(RelativeTime.absolute($0)) 重置" } ?? "重置时间未知"
            return DisplayQuotaWindow(
                id: "\(id.rawValue):\(w.label)",
                label: w.label,
                usedPercent: used,
                remainingPercent: max(0, 100 - used),
                resetText: reset,
                source: "local"
            )
        }
    }

    func lowestRemainingQuota(for id: AgentID) -> Double? {
        if let rem = hubAgents[id.rawValue]?.quota?.remainingPercent {
            return max(0, min(100, rem))
        }
        return quotaWindows(for: id).map(\.remainingPercent).min()
    }

    /// Finds installed apps and picks up their real icons.
    func scanInstalledApps() {
        for index in agents.indices {
            let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: agents[index].descriptor.bundleID)
            agents[index].appURL = url
            agents[index].installed = url != nil
            if let url {
                let icon = NSWorkspace.shared.icon(forFile: url.path)
                icon.size = NSSize(width: 64, height: 64)
                agents[index].icon = icon
            }
        }
        StatusJSON.exportAppIcons()
        refreshRunningState()
    }

    func refreshRunningState() {
        for index in agents.indices {
            let bundleID = agents[index].descriptor.bundleID
            agents[index].running = !NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).isEmpty
        }
    }

    /// Refreshes both local AgentHubCore data and the Hub HTTP control plane concurrently.
    func refreshAll(force: Bool = false) async {
        async let local: Void = refresh()
        async let hub: Void = refreshHubState(force: force)
        _ = await (local, hub)
    }

    /// Reads every installed agent's local sessions and usage concurrently via AgentHubCore,
    /// and atomically writes the shared `~/.agenthub/native-snapshot.json` for Python's <1ms fast-path.
    func refresh() async {
        guard !refreshInFlight else { return }
        refreshInFlight = true
        isRefreshing = true
        defer {
            refreshInFlight = false
            isRefreshing = false
        }

        let home = FileManager.default.homeDirectoryForCurrentUser
        typealias Loaded = (id: AgentID, result: Result<([AgentSession], UsageReport), Error>)
        var loaded: [Loaded] = []

        await withTaskGroup(of: Loaded.self) { group in
            for id in installedAgents.map(\.id) {
                group.addTask {
                    let provider = AgentCatalog.provider(for: id, home: home)
                    do {
                        return (id, .success((try provider.loadSessions(limit: 300), try provider.loadUsage())))
                    } catch {
                        return (id, .failure(error))
                    }
                }
            }
            for await result in group {
                loaded.append(result)
            }
        }

        var newSessions: [AgentSession] = []
        var newUsage: [AgentID: UsageReport] = [:]
        var sessionsByAgent: [AgentID: [AgentSession]] = [:]
        for entry in loaded {
            let index = agents.firstIndex { $0.id == entry.id }
            switch entry.result {
            case .failure:
                if let index { agents[index].loadFailed = true }
            case .success(let (agentSessions, agentUsage)):
                if let index { agents[index].loadFailed = false }
                newSessions += agentSessions
                sessionsByAgent[entry.id] = agentSessions
                newUsage[entry.id] = agentUsage
            }
        }
        sessions = newSessions.sorted { $0.updatedAt > $1.updatedAt }
        usage = newUsage
        lastRefreshed = Date()

        // Atomically write the shared native snapshot using the exact StatusJSON.Payload schema.
        let snapshotAgents: [StatusJSON.AgentDTO] = agents.map { state in
            StatusJSON.makeAgentDTO(
                id: state.id,
                desc: state.descriptor,
                installed: state.installed,
                running: state.running,
                loadFailed: state.loadFailed,
                sessions: sessionsByAgent[state.id] ?? [],
                usageReport: newUsage[state.id] ?? .empty
            )
        }
        let payload = StatusJSON.makePayload(agents: snapshotAgents)
        Task.detached(priority: .utility) {
            StatusJSON.writeNativeSnapshot(payload: payload)
        }
    }

    func setBaseURL(_ url: URL) {
        guard url != baseURL else { return }
        baseURL = url
        if eventStream != nil {
            stopEventStream()
            startEventStream()
        }
    }

    func hubAuthToken() -> String? {
        let envDir = ProcessInfo.processInfo.environment["AGENTHUB_DATA_DIR"]
        let baseDir: URL
        if let envDir, !envDir.isEmpty {
            baseDir = URL(fileURLWithPath: (envDir as NSString).expandingTildeInPath)
        } else {
            baseDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".agenthub")
        }
        let tokenURL = baseDir.appendingPathComponent("auth.token")
        guard let raw = try? String(contentsOf: tokenURL, encoding: .utf8) else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    private func applyHubAuth(_ req: inout URLRequest, jsonPost: Bool = false) {
        if let token = hubAuthToken() {
            req.setValue(token, forHTTPHeaderField: "X-AgentHub-Token")
        }
        if jsonPost {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
    }

    /// Fetches `/api/overview` from the local Hub daemon (127.0.0.1:17890).
    func refreshHubState(force: Bool = false) async {
        guard !hubRefreshInFlight else { return }
        hubRefreshInFlight = true
        defer { hubRefreshInFlight = false }

        let path = force ? "api/overview?force=1" : "api/overview"
        let url = URL(string: path, relativeTo: baseURL) ?? baseURL.appendingPathComponent("api/overview")
        var req = URLRequest(url: url)
        applyHubAuth(&req)
        req.timeoutInterval = force ? 8.0 : 4.0

        do {
            let (data, resp) = try await session.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                hubConnected = false
                return
            }
            let overview = try JSONDecoder().decode(HubOverviewDTO.self, from: data)
            hubConnected = true
            activeRunsCount = overview.activeRunsCount ?? (overview.recentRuns?.filter(\.isActive).count ?? 0)
            cooldownCount = overview.cooldownCount ?? 0
            lowestQuotaPercent = overview.lowestQuotaPercent
            var map: [String: HubAgentDTO] = [:]
            for agent in overview.agents ?? [] {
                map[agent.id] = agent
            }
            hubAgents = map
            if let ready = overview.readyExternalCount {
                readyExternalCount = ready
            } else {
                readyExternalCount = map.values.filter {
                    let t = $0.tier ?? (($0.id == "qoder") ? "dormant" : "active")
                    return $0.id != "antigravity" && t == "active" && ($0.cli?.available == true) && ($0.cli?.needsSetup != true)
                }.count
            }
            recentRuns = overview.recentRuns ?? []
            routingRecommended = overview.routing?.recommended ?? []
            routingTips = overview.routing?.tips ?? []
            if let wd = overview.watchdog {
                watchdogRedCount = wd.redCount ?? 0
                watchdogYellowCount = wd.yellowCount ?? 0
                watchdogNotifyYellow = wd.notifyYellow ?? false
                watchdogTopAlert = wd.topAlert
                if let top = wd.topAlert, let lvl = top.alert_level, lvl == "red" || (lvl == "yellow" && watchdogNotifyYellow) {
                    routeWatchdogAlert(
                        convId: top.conversation_id,
                        title: top.title ?? String(top.conversation_id.prefix(8)),
                        projectName: top.project_name ?? "",
                        level: lvl,
                        tokens: top.context_tokens ?? 0,
                        reason: top.reasons?.first ?? "上下文水位偏高",
                        handoffReady: top.handoff_ready == true,
                        handoffPrompt: top.handoff_prompt,
                        alertAt: top.last_alert_at ?? "",
                        fromPolling: true
                    )
                } else {
                    hasSeededAlertBaseline = true
                }
            } else {
                watchdogRedCount = 0
                watchdogYellowCount = 0
                watchdogNotifyYellow = false
                watchdogTopAlert = nil
                hasSeededAlertBaseline = true
            }
        } catch {
            hubConnected = false
        }
    }

    // MARK: Actions

    /// Brings the app to front, launching it first if needed.
    func activate(_ id: AgentID) {
        let appName = name(of: id)
        guard let url = agents.first(where: { $0.id == id })?.appURL else {
            showNotice("没有找到 \(appName)")
            return
        }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        NSWorkspace.shared.openApplication(at: url, configuration: configuration) { [weak self] _, error in
            guard let error else { return }
            Task { @MainActor in self?.showNotice("打开 \(appName) 失败：\(error.localizedDescription)") }
        }
    }

    /// Reopens the exact session when the app has a deep link for it, otherwise switches to the app.
    func open(_ session: AgentSession) {
        if let url = session.openURL {
            NSWorkspace.shared.open(url)
        } else {
            activate(session.agent)
        }
    }

    func copyText(_ text: String, notice label: String = "已复制到剪贴板") {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        showNotice(label)
    }

    func consumePendingNotification() {
        pendingNotificationAlert = nil
    }

    /// Triggers one-click handoff (copies 2-line prompt + switches to Antigravity).
    func launchHandoff(convId: String, prompt: String?) {
        guard !handoffInFlightIDs.contains(convId) else { return }
        handoffInFlightIDs.insert(convId)

        if let prompt, !prompt.isEmpty {
            let pb = NSPasteboard.general
            pb.clearContents()
            pb.setString(prompt, forType: .string)
        }
        Task {
            defer { handoffInFlightIDs.remove(convId) }
            let url = baseURL.appendingPathComponent("api/watchdog/sessions/\(convId)/launch_handoff")
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            applyHubAuth(&req, jsonPost: true)
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["open_app": true, "copy_prompt": true])
            let fallbackTip = "已复制交接指令并切到 Antigravity；⌘N 新窗 → ⌘V 粘贴或输 /handoff"
            var resolvedTip = fallbackTip
            do {
                let (data, resp) = try await session.data(for: req)
                if (resp as? HTTPURLResponse)?.statusCode == 200 {
                    let tip = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["tip"] as? String
                    resolvedTip = (tip?.isEmpty == false) ? tip! : fallbackTip
                } else {
                    activate(.antigravity)
                }
            } catch {
                activate(.antigravity)
            }
            showNotice(resolvedTip)
            if case .watchdogAlert(let activeCid, _, _, _, _, _, _, _, _, _) = petBubble?.kind, activeCid == convId {
                petBubbleToast = "✓ 已复制交接指令并切到 Antigravity"
                let bubbleId = petBubble?.id
                Task {
                    try? await Task.sleep(nanoseconds: 1_600_000_000)
                    guard self.petBubble?.id == bubbleId else { return }
                    self.dismissPetBubble()
                }
            }
        }
    }

    /// Mutes a watchdog session via `POST /api/watchdog/sessions/<convId>/mute`.
    func muteWatchdogSession(convId: String, minutes: Int = 120, untilCheckpoint: Bool = false, unmute: Bool = false) async {
        let url = baseURL.appendingPathComponent("api/watchdog/sessions/\(convId)/mute")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        applyHubAuth(&req, jsonPost: true)
        let payload: [String: Any] = [
            "minutes": max(1, min(1440, minutes)),
            "until_checkpoint": untilCheckpoint,
            "unmute": unmute,
        ]
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        do {
            let (_, resp) = try await session.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                showNotice("静默操作失败")
                return
            }
            let msg = unmute ? "已取消静默" : (untilCheckpoint ? "✓ 已静默至下个检查点" : "✓ 已静默 \(minutes >= 60 ? "\(minutes / 60) 小时" : "\(minutes) 分钟")")
            showNotice(msg)
            if case .watchdogAlert(let activeCid, _, _, _, _, _, _, _, _, _) = petBubble?.kind, activeCid == convId {
                petBubbleToast = msg
                let bubbleId = petBubble?.id
                Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 1_200_000_000)
                    guard let self, self.petBubble?.id == bubbleId else { return }
                    self.dismissPetBubble()
                }
            }
            await refreshHubState()
        } catch {
            showNotice("静默操作失败：\(error.localizedDescription)")
        }
    }

    /// Switches model, reasoning effort, and/or advisor model for an external CLI agent via the Hub daemon.
    func setAgentModel(agentId: String, model: String?, effort: String?, advisor: String? = nil) async {
        guard modelSavingAgent == nil else { return }
        modelSavingAgent = agentId
        defer { modelSavingAgent = nil }

        var body: [String: Any] = [:]
        if let model {
            body["model"] = model
        }
        if let effort, !effort.isEmpty {
            body["effort"] = effort
        }
        if let advisor {
            body["advisor"] = advisor
        }
        guard let decoded = await postBudgetUpdate(agentId: agentId, body: body) else {
            showNotice("切换 \(shortName(for: agentId)) 模型失败")
            return
        }
        let spec = decoded.models?.currentSpec ?? (model ?? "")
        showNotice("\(shortName(for: agentId)) 已切换至 \(spec)")
        await refreshHubState()
    }

    /// Moves an external agent between Active Fleet and Dormant ecosystem.
    func setDormant(agentId: String, dormant: Bool) async {
        guard modelSavingAgent == nil else { return }
        modelSavingAgent = agentId
        defer { modelSavingAgent = nil }

        guard await postBudgetUpdate(agentId: agentId, body: ["dormant": dormant]) != nil else {
            showNotice("更新 \(shortName(for: agentId)) 休眠状态失败")
            return
        }
        if var existing = hubAgents[agentId] {
            existing.tier = dormant ? "dormant" : "active"
            hubAgents[agentId] = existing
        }
        showNotice(dormant ? "\(shortName(for: agentId)) 已移至休眠" : "\(shortName(for: agentId)) 已唤醒至主力舰队")
        await refreshHubState()
    }

    /// Updates the plan budget quota preset for an agent via `POST /api/budgets/<agent_id>`.
    func setQuotaPreset(agentId: String, presetId: String) async {
        guard modelSavingAgent == nil else { return }
        modelSavingAgent = agentId
        defer { modelSavingAgent = nil }

        guard await postBudgetUpdate(agentId: agentId, body: ["quota_preset": presetId]) != nil else {
            showNotice("更新 \(shortName(for: agentId)) 套餐预设失败")
            return
        }
        showNotice("\(shortName(for: agentId)) 已切换套餐预设")
        await refreshHubState()
    }

    private func postBudgetUpdate(agentId: String, body: [String: Any]) async -> HubBudgetUpdateResponse? {
        let url = baseURL.appendingPathComponent("api/budgets/\(agentId)")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        applyHubAuth(&req, jsonPost: true)
        guard let encoded = try? JSONSerialization.data(withJSONObject: body) else { return nil }
        req.httpBody = encoded

        do {
            let (data, resp) = try await session.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else { return nil }
            let decoded = try JSONDecoder().decode(HubBudgetUpdateResponse.self, from: data)
            if var existing = hubAgents[agentId] {
                if let b = decoded.budget { existing.budget = b }
                if let m = decoded.models { existing.models = m }
                if let q = decoded.quota { existing.quota = q }
                hubAgents[agentId] = existing
            }
            return decoded
        } catch {
            return nil
        }
    }

    /// Clears cooldown on an agent via `POST /api/budgets/<agent_id>/clear_cooldown`.
    func clearCooldown(agentId: String) async {
        let url = baseURL.appendingPathComponent("api/budgets/\(agentId)/clear_cooldown")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        applyHubAuth(&req, jsonPost: true)
        do {
            let (_, resp) = try await session.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                showNotice("解除 \(shortName(for: agentId)) 冷却失败")
                return
            }
            showNotice("已解除 \(shortName(for: agentId)) 冷却")
            await refreshHubState()
        } catch {
            showNotice("解除冷却失败：\(error.localizedDescription)")
        }
    }

    /// Cancels a running/queued Hub orchestration run.
    func cancelRun(runId: String) async {
        let url = baseURL.appendingPathComponent("api/runs/\(runId)/cancel")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        applyHubAuth(&req, jsonPost: true)
        do {
            let (_, resp) = try await session.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                showNotice("取消任务失败")
                return
            }
            showNotice("已发送取消信号")
            await refreshHubState()
        } catch {
            showNotice("取消任务失败：\(error.localizedDescription)")
        }
    }

    func showNotice(_ text: String) {
        notice = text
        Task {
            try? await Task.sleep(nanoseconds: 3_500_000_000)
            if notice == text { notice = nil }
        }
    }

    private static func formatResetText(resetsAtText: String?, resetsAt: String?) -> String {
        for candidate in [resetsAt, resetsAtText].compactMap({ $0 }) {
            if let d = isoFractional.date(from: candidate) ?? isoPlain.date(from: candidate) {
                return "\(RelativeTime.absolute(d)) 重置"
            }
        }
        if let text = resetsAtText?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty {
            return text.contains("重置") ? text : "\(text) 重置"
        }
        return "重置时间未知"
    }
}
