import AppKit
import Combine
import Foundation
import ServiceManagement

// MARK: - Companion Enums

enum CompanionTab: String, CaseIterable, Identifiable {
    case home = "此刻"
    case insights = "洞察"
    case chat = "对话"
    case settings = "设置"

    static let primaryCases: [CompanionTab] = [.home, .insights, .chat]

    var id: String { rawValue }
}

enum CompanionSendMode: String, CaseIterable, Identifiable {
    case auto
    case chat
    case background
    case loop

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: return "自动"
        case .chat: return "轻聊"
        case .background: return "后台慢跑"
        case .loop: return "循环"
        }
    }

    var hint: String {
        switch self {
        case .auto: return "自动判断轻聊还是后台慢跑"
        case .chat: return "快速回复，适合问答/润色"
        case .background: return "脱机后台运行，完成后冒泡提醒"
        case .loop: return "按轮次持续推进，自动守卫额度"
        }
    }
}

enum CompanionRoutingMode: String, CaseIterable, Identifiable {
    case economy
    case balanced
    case manual

    var id: String { rawValue }

    var label: String {
        switch self {
        case .economy: return "省钱自动"
        case .balanced: return "均衡推荐"
        case .manual: return "指定成员"
        }
    }
}

enum HotKeyPreset: String, CaseIterable, Identifiable {
    case optionSpace
    case optionShiftA
    case controlSpace
    case disabled

    var id: String { rawValue }

    var label: String {
        switch self {
        case .optionSpace: return "⌥Space"
        case .optionShiftA: return "⌥⇧A"
        case .controlSpace: return "⌃Space"
        case .disabled: return "关闭全局快捷键"
        }
    }

    var keySpec: (keyCode: UInt32, modifiers: UInt32)? {
        switch self {
        case .optionSpace: return (HotKey.space, HotKey.option)
        case .optionShiftA: return (0, HotKey.option | HotKey.shift) // kVK_ANSI_A = 0
        case .controlSpace: return (HotKey.space, 0x1000) // Carbon controlKey
        case .disabled: return nil
        }
    }
}

// MARK: - Companion / Memory / Proactive DTOs

struct CompanionConfigDTO: Codable, Equatable {
    var routing_mode: String
    var preferred_agent: String
    var preferred_model: String
    var daily_budget_usd: Double
    var min_quota_pct: Double
    var memory_enabled: Bool
    var memory_agents: [String]
    var memory_exclude_projects: [String]
    var proactive_enabled: Bool
    var proactive_interval_min: Int
    var proactive_max_per_day: Int
    var quiet_hours_start: Int
    var quiet_hours_end: Int

    static let `default` = CompanionConfigDTO(
        routing_mode: "economy",
        preferred_agent: "",
        preferred_model: "",
        daily_budget_usd: 0.50,
        min_quota_pct: 30.0,
        memory_enabled: true,
        memory_agents: ["antigravity", "claude", "codex", "workbuddy", "zcode", "minimax", "qoder", "hub"],
        memory_exclude_projects: [],
        proactive_enabled: true,
        proactive_interval_min: 180,
        proactive_max_per_day: 2,
        quiet_hours_start: 23,
        quiet_hours_end: 8
    )
}

struct EconomyPreviewDTO: Codable, Equatable {
    let agent_id: String?
    let model_spec: String?
    let display_name: String?
    let est_usd_per_1m: Double?
    let remaining_percent: Double?
    let reason: String?
    let today_spend_usd: Double?
    let daily_budget_usd: Double?
    let budget_exceeded: Bool?
}

struct CompanionMemoryRefDTO: Codable, Equatable, Identifiable {
    let id: String
    let agent: String?
    let project: String?
    let title: String?
}

struct CompanionMessageDTO: Codable, Equatable, Identifiable {
    let id: String
    let thread_id: String
    let role: String
    var content: String
    let mode: String?
    let agent_id: String?
    let model_spec: String?
    let run_id: String?
    var status: String?
    let est_cost_usd: Double?
    let memory_refs: [CompanionMemoryRefDTO]?
    let created_at: String?
}

struct CompanionThreadDTO: Codable, Equatable, Identifiable {
    let id: String
    let title: String
    let project_path: String?
    let routing_mode: String?
    let message_count: Int?
    let last_preview: String?
    let updated_at: String?
    var messages: [CompanionMessageDTO]?
}

struct MemoryEntryDTO: Codable, Equatable, Identifiable {
    let id: String
    let source_agent: String
    let source_session_id: String?
    let project_name: String?
    let project_path: String?
    let title: String
    let summary_text: String?
    let open_todos: [String]?
    let errors: [String]?
    let session_updated_at: String?
}

struct MemoryStatsDTO: Codable, Equatable {
    let total: Int
    let by_agent: [String: Int]?
    let fts5: Bool?
}

struct ProactiveSourceRefDTO: Codable, Equatable {
    let id: String?
    let agent: String?
    let title: String?
}

struct ProactiveInsightDTO: Codable, Equatable, Identifiable {
    let id: String
    let category: String
    let title: String
    let body: String
    let suggested_prompt: String?
    let suggested_project: String?
    let source_refs: [ProactiveSourceRefDTO]?
    var status: String
    var feedback: String?
    let model_used: String?
    let created_at: String?

    var categoryLabel: String {
        switch category {
        case "forgotten_thread": return "遗忘线头"
        case "recurring_pitfall": return "重复踩坑"
        case "cost_efficiency": return "成本优化"
        case "cross_agent_link": return "跨工具关联"
        default: return "主动洞察"
        }
    }
}

struct CompanionReplyEventDTO: Decodable {
    let thread_id: String
    let message_id: String
    let run_id: String?
    let agent_id: String?
    let status: String?
    let preview: String?
    let is_background: Bool?
}

struct CompanionMessageUpdateEventDTO: Decodable {
    let thread_id: String
    let message_id: String
    let status: String?
    let content: String?
    let run_id: String?
}

struct ProjectDirDTO: Decodable, Identifiable, Equatable {
    let path: String
    let name: String
    let shortPath: String?
    let isGit: Bool?
    let pinned: Bool?
    let activeInAntigravity: Bool?

    var id: String { path }
}

private struct ConfigWrapDTO: Decodable { let config: CompanionConfigDTO; let economy: EconomyPreviewDTO? }
private struct EconomyWrapDTO: Decodable { let economy: EconomyPreviewDTO }
private struct ThreadsWrapDTO: Decodable { let threads: [CompanionThreadDTO] }
private struct ThreadWrapDTO: Decodable { let thread: CompanionThreadDTO }
private struct MemoryListWrapDTO: Decodable { let items: [MemoryEntryDTO]; let stats: MemoryStatsDTO? }
private struct InsightsWrapDTO: Decodable { let insights: [ProactiveInsightDTO]; let unread_count: Int }
private struct ProjectsWrapDTO: Decodable { let projects: [ProjectDirDTO]; let activeAntigravityProject: String? }

// MARK: - CompanionStore

@MainActor
final class CompanionStore: ObservableObject {
    static let onboardingKey = "companionOnboardingCompleted"
    static let hotKeyPresetKey = "companionHotKeyPreset"
    static let availableMemoryAgents: [(id: String, label: String)] = [
        ("antigravity", "Antigravity"),
        ("claude", "Claude"),
        ("codex", "Codex"),
        ("workbuddy", "WorkBuddy"),
        ("zcode", "ZCode"),
        ("minimax", "MiniMax"),
        ("qoder", "Qoder"),
        ("hub", "Hub 任务"),
    ]

    @Published var activeTab: CompanionTab = .home
    @Published var threads: [CompanionThreadDTO] = []
    @Published var currentThreadId: String?
    @Published var messages: [CompanionMessageDTO] = []
    @Published var composerText: String = ""
    @Published var composerMode: CompanionSendMode = .auto
    @Published var selectedProjectPath: String = ""
    @Published var projects: [ProjectDirDTO] = []
    @Published var activeAntigravityProject: String = ""
    private(set) var userClearedProject: Bool = false
    @Published var isSending: Bool = false
    @Published var isPinned: Bool = false
    @Published var statusBanner: String?

    @Published var config: CompanionConfigDTO = .default
    @Published var economyPreview: EconomyPreviewDTO?

    @Published var insights: [ProactiveInsightDTO] = []
    @Published var unreadInsightCount: Int = 0
    @Published var isReflecting: Bool = false

    @Published var memories: [MemoryEntryDTO] = []
    @Published var memoryQuery: String = ""
    @Published var memoryTotalCount: Int = 0
    @Published var isIndexingMemory: Bool = false
    @Published var insightSubTab: Int = 0 // 0 = insights, 1 = memory

    @Published var hasCompletedOnboarding: Bool
    @Published var launchAtLogin: Bool = false
    @Published var hotKeyPreset: HotKeyPreset

    private var baseURLProvider: () -> URL
    private let tokenProvider: () -> String?
    private let onHotKeyChanged: (HotKeyPreset) -> Void
    private let session: URLSession

    init(
        baseURLProvider: @escaping () -> URL,
        tokenProvider: @escaping () -> String?,
        onHotKeyChanged: @escaping (HotKeyPreset) -> Void = { _ in }
    ) {
        self.baseURLProvider = baseURLProvider
        self.tokenProvider = tokenProvider
        self.onHotKeyChanged = onHotKeyChanged

        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 10.0
        cfg.timeoutIntervalForResource = 20.0
        self.session = URLSession(configuration: cfg)

        let defaults = UserDefaults.standard
        self.hasCompletedOnboarding = defaults.bool(forKey: Self.onboardingKey)
        self.hotKeyPreset = HotKeyPreset(rawValue: defaults.string(forKey: Self.hotKeyPresetKey) ?? "") ?? .optionSpace
        if #available(macOS 13.0, *) {
            self.launchAtLogin = (SMAppService.mainApp.status == .enabled)
        }
    }

    private func makeRequest(_ path: String, method: String = "GET", body: [String: Any]? = nil) -> URLRequest {
        let base = baseURLProvider()
        let url = URL(string: path, relativeTo: base) ?? base.appendingPathComponent(path)
        var req = URLRequest(url: url)
        req.httpMethod = method
        if let tok = tokenProvider(), !tok.isEmpty {
            req.setValue(tok, forHTTPHeaderField: "X-AgentHub-Token")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        return req
    }

    func completeOnboarding() {
        hasCompletedOnboarding = true
        UserDefaults.standard.set(true, forKey: Self.onboardingKey)
        Task { await saveConfig() }
    }

    func setHotKeyPreset(_ preset: HotKeyPreset) {
        hotKeyPreset = preset
        UserDefaults.standard.set(preset.rawValue, forKey: Self.hotKeyPresetKey)
        onHotKeyChanged(preset)
        flashStatus("快捷键已更新为 \(preset.label)")
    }

    func setLaunchAtLogin(_ enabled: Bool) {
        guard Bundle.main.bundleURL.pathExtension == "app" else {
            launchAtLogin = enabled
            flashStatus("仅安装版 .app 支持开机自启")
            return
        }
        if #available(macOS 13.0, *) {
            do {
                if enabled {
                    try SMAppService.mainApp.register()
                } else {
                    try SMAppService.mainApp.unregister()
                }
                launchAtLogin = (SMAppService.mainApp.status == .enabled)
                flashStatus(launchAtLogin ? "已开启开机自启" : "已关闭开机自启")
            } catch {
                flashStatus("开机自启设置失败：\(error.localizedDescription)")
            }
        }
    }

    func flashStatus(_ text: String) {
        statusBanner = text
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if self?.statusBanner == text {
                self?.statusBanner = nil
            }
        }
    }

    func refreshAll() async {
        async let c: Void = loadConfigAndEconomy()
        async let t: Void = loadThreads()
        async let i: Void = loadInsights()
        async let m: Void = searchMemories()
        async let p: Void = loadProjects()
        _ = await (c, t, i, m, p)
    }

    func loadProjects() async {
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/projects"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let wrap = try? JSONDecoder().decode(ProjectsWrapDTO.self, from: data) else { return }
            projects = wrap.projects
            activeAntigravityProject = wrap.activeAntigravityProject ?? ""
        } catch {}
    }

    func selectProject(_ path: String) {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        selectedProjectPath = trimmed
        userClearedProject = trimmed.isEmpty
    }

    func browseProjectFolder() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        panel.prompt = "选择"
        panel.message = "选择本次对话关联的项目目录"
        if !selectedProjectPath.isEmpty {
            let url = URL(fileURLWithPath: selectedProjectPath, isDirectory: true)
            if FileManager.default.fileExists(atPath: url.path) {
                panel.directoryURL = url
            }
        }
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK, let url = panel.url {
            selectProject(url.path)
        }
    }

    func loadConfigAndEconomy() async {
        do {
            let (cd, cr) = try await session.data(for: makeRequest("api/companion/config"))
            if (cr as? HTTPURLResponse)?.statusCode == 200,
               let wrap = try? JSONDecoder().decode(ConfigWrapDTO.self, from: cd) {
                config = wrap.config
            }
        } catch {}
        do {
            let (ed, er) = try await session.data(for: makeRequest("api/companion/economy_preview"))
            if (er as? HTTPURLResponse)?.statusCode == 200,
               let wrap = try? JSONDecoder().decode(EconomyWrapDTO.self, from: ed) {
                economyPreview = wrap.economy
            }
        } catch {}
    }

    func saveConfig() async {
        let payload: [String: Any] = [
            "routing_mode": config.routing_mode,
            "preferred_agent": config.preferred_agent,
            "preferred_model": config.preferred_model,
            "daily_budget_usd": config.daily_budget_usd,
            "min_quota_pct": config.min_quota_pct,
            "memory_enabled": config.memory_enabled,
            "memory_agents": config.memory_agents,
            "memory_exclude_projects": config.memory_exclude_projects,
            "proactive_enabled": config.proactive_enabled,
            "proactive_interval_min": config.proactive_interval_min,
            "proactive_max_per_day": config.proactive_max_per_day,
            "quiet_hours_start": config.quiet_hours_start,
            "quiet_hours_end": config.quiet_hours_end,
        ]
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/companion/config", method: "POST", body: payload))
            if (resp as? HTTPURLResponse)?.statusCode == 200,
               let wrap = try? JSONDecoder().decode(ConfigWrapDTO.self, from: data) {
                config = wrap.config
                if let econ = wrap.economy {
                    economyPreview = econ
                }
                flashStatus("已保存伴侣设置")
            } else {
                flashStatus("保存设置失败")
            }
        } catch {
            flashStatus("保存设置失败")
        }
    }

    func loadThreads() async {
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/companion/threads?limit=25"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let wrap = try? JSONDecoder().decode(ThreadsWrapDTO.self, from: data) else { return }
            threads = wrap.threads
        } catch {}
    }

    func openThread(_ threadId: String) async {
        await loadThread(threadId)
        activeTab = .chat
    }

    func loadThread(_ threadId: String) async {
        currentThreadId = threadId
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/companion/threads/\(threadId)"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let wrap = try? JSONDecoder().decode(ThreadWrapDTO.self, from: data) else { return }
            messages = wrap.thread.messages ?? []
            if let proj = wrap.thread.project_path, !proj.isEmpty, selectedProjectPath.isEmpty {
                selectedProjectPath = proj
            }
        } catch {}
    }

    func startNewThread() {
        currentThreadId = nil
        messages = []
        composerText = ""
        activeTab = .chat
    }

    func deleteThread(_ threadId: String) async {
        do {
            let (_, resp) = try await session.data(for: makeRequest("api/companion/threads/\(threadId)", method: "DELETE"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else { return }
            threads.removeAll { $0.id == threadId }
            if currentThreadId == threadId {
                startNewThread()
            }
        } catch {}
    }

    func sendMessage(overrideText: String? = nil, overrideMode: CompanionSendMode? = nil) async {
        let text = (overrideText ?? composerText).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isSending else { return }
        if overrideText == nil { composerText = "" }
        isSending = true
        defer { isSending = false }

        let sendMode = overrideMode ?? composerMode
        var body: [String: Any] = [
            "message": text,
            "mode": sendMode.rawValue,
            "routing_mode": config.routing_mode,
        ]
        if let tid = currentThreadId, !tid.isEmpty {
            body["thread_id"] = tid
        }
        if !selectedProjectPath.isEmpty {
            body["project_path"] = selectedProjectPath
        }
        if config.routing_mode == "manual", !config.preferred_agent.isEmpty {
            body["agent_id"] = config.preferred_agent
            if !config.preferred_model.isEmpty {
                body["model_spec"] = config.preferred_model
            }
        }

        do {
            let (data, resp) = try await session.data(for: makeRequest("api/companion/send", method: "POST", body: body))
            let statusCode = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let json = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if statusCode == 200, let tid = json["thread_id"] as? String {
                await loadThread(tid)
                await loadThreads()
                await loadConfigAndEconomy()
                activeTab = .chat
            } else {
                let errMsg = (json["error"] as? String) ?? "发送失败，请检查后台服务"
                flashStatus(errMsg)
            }
        } catch {
            flashStatus("发送失败：\(error.localizedDescription)")
        }
    }

    func loadInsights() async {
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/proactive/insights?limit=25"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let wrap = try? JSONDecoder().decode(InsightsWrapDTO.self, from: data) else { return }
            insights = wrap.insights
            unreadInsightCount = wrap.unread_count
        } catch {}
    }

    func runReflectionNow() async {
        guard !isReflecting else { return }
        isReflecting = true
        defer { isReflecting = false }
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/proactive/run", method: "POST", body: ["use_llm": true]))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                flashStatus("主动复盘失败")
                return
            }
            let json = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            let created = (json["created"] as? [[String: Any]]) ?? []
            await loadInsights()
            flashStatus(created.isEmpty ? "暂无新的主动洞察" : "生成了 \(created.count) 条新洞察")
        } catch {
            flashStatus("主动复盘出错")
        }
    }

    func actOnInsight(id: String, action: String) async {
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/proactive/insights/\(id)/action", method: "POST", body: ["action": action]))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                flashStatus("操作失败")
                return
            }
            await loadInsights()
            if action == "dispatch" {
                let json = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                if let comp = json["companion"] as? [String: Any], let tid = comp["thread_id"] as? String {
                    await loadThread(tid)
                    activeTab = .chat
                }
                flashStatus("已交给省钱模型后台执行")
            }
        } catch {
            flashStatus("操作失败")
        }
    }

    func searchMemories() async {
        let q = memoryQuery.trimmingCharacters(in: .whitespacesAndNewlines)
            .addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/memory/list?limit=30&q=\(q)"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let wrap = try? JSONDecoder().decode(MemoryListWrapDTO.self, from: data) else { return }
            memories = wrap.items
            memoryTotalCount = wrap.stats?.total ?? wrap.items.count
        } catch {}
    }

    func reindexMemories() async {
        guard !isIndexingMemory else { return }
        isIndexingMemory = true
        defer { isIndexingMemory = false }
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/memory/index", method: "POST", body: ["limit_per_agent": 25]))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                flashStatus("记忆刷新失败")
                return
            }
            let json = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            let count = (json["indexed"] as? Int) ?? 0
            await searchMemories()
            flashStatus("增量索引完成（更新 \(count) 条）")
        } catch {
            flashStatus("记忆刷新失败")
        }
    }

    func deleteMemory(id: String) async {
        do {
            let (_, resp) = try await session.data(for: makeRequest("api/memory/\(id)", method: "DELETE"))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else { return }
            memories.removeAll { $0.id == id }
            memoryTotalCount = max(0, memoryTotalCount - 1)
        } catch {}
    }

    func clearAllMemories() async {
        do {
            let (_, resp) = try await session.data(for: makeRequest("api/memory/clear", method: "POST", body: [:]))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else { return }
            memories = []
            memoryTotalCount = 0
            flashStatus("已清空全部本地记忆")
        } catch {}
    }

    func exportDiagnostics() async -> String? {
        do {
            let (data, resp) = try await session.data(for: makeRequest("api/diagnostics/export", method: "POST", body: [:]))
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                flashStatus("导出诊断包失败")
                return nil
            }
            let json = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            let path = json["path"] as? String
            if let path {
                let pb = NSPasteboard.general
                pb.clearContents()
                pb.setString(path, forType: .string)
                flashStatus("诊断包已导出并复制路径")
            }
            return path
        } catch {
            flashStatus("导出诊断包失败")
            return nil
        }
    }

    // MARK: - SSE Event Handling

    func handleMessageUpdate(_ dto: CompanionMessageUpdateEventDTO) {
        guard currentThreadId == dto.thread_id else { return }
        if let idx = messages.firstIndex(where: { $0.id == dto.message_id }) {
            if let content = dto.content { messages[idx].content = content }
            if let st = dto.status { messages[idx].status = st }
        }
    }

    func handleReply(_ dto: CompanionReplyEventDTO) {
        if currentThreadId == dto.thread_id {
            Task { await loadThread(dto.thread_id) }
        }
        Task {
            await loadThreads()
            await loadConfigAndEconomy()
        }
    }

    func handleProactiveInsight(_ dto: ProactiveInsightDTO) {
        if !insights.contains(where: { $0.id == dto.id }) {
            insights.insert(dto, at: 0)
            if dto.status == "unread" {
                unreadInsightCount += 1
            }
        }
    }

    // MARK: - Snapshot Demo Helper

    func applySnapshotDemo() {
        hasCompletedOnboarding = true
        activeTab = .chat
        selectedProjectPath = "/Users/demo/workspace/my-project"
        projects = [
            ProjectDirDTO(path: "/Users/demo/workspace/my-project", name: "my-project", shortPath: "~/workspace/my-project", isGit: true, pinned: true, activeInAntigravity: true),
            ProjectDirDTO(path: "/Users/demo/workspace/notes", name: "notes", shortPath: "~/workspace/notes", isGit: false, pinned: false, activeInAntigravity: false),
        ]
        activeAntigravityProject = "/Users/demo/workspace/my-project"
        economyPreview = EconomyPreviewDTO(
            agent_id: "minimax",
            model_spec: "minimax/MiniMax-M3.1-Flash",
            display_name: "MiniMax · M3.1-Flash",
            est_usd_per_1m: 0.25,
            remaining_percent: 82.0,
            reason: "省钱自动 · MiniMax / M3.1-Flash (~$0.25/1M) · 剩 82%",
            today_spend_usd: 0.018,
            daily_budget_usd: 0.50,
            budget_exceeded: false
        )
        messages = [
            CompanionMessageDTO(
                id: "m1", thread_id: "t1", role: "user",
                content: "帮我后台慢慢整理一下这周在 Codex 和 Claude 里的未完待办",
                mode: "background", agent_id: "", model_spec: "", run_id: nil,
                status: "done", est_cost_usd: 0, memory_refs: [], created_at: "2026-12-26T10:00:00Z"
            ),
            CompanionMessageDTO(
                id: "m2", thread_id: "t1", role: "assistant",
                content: "已交给 **MiniMax · M3.1-Flash** 在后台慢跑执行（`run_demo123`），结合了 2 条跨工具脱敏记忆，完成后我会冒泡提醒你。",
                mode: "background", agent_id: "minimax", model_spec: "minimax/MiniMax-M3.1-Flash",
                run_id: "run_demo123", status: "running", est_cost_usd: 0.002,
                memory_refs: [
                    CompanionMemoryRefDTO(id: "mem1", agent: "codex", project: "my-project", title: "修复超时重连测试"),
                    CompanionMemoryRefDTO(id: "mem2", agent: "claude", project: "my-project", title: "重构日志轮转"),
                ],
                created_at: "2026-12-26T10:00:02Z"
            ),
        ]
        unreadInsightCount = 2
    }
}
