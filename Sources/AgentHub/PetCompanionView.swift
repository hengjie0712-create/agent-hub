import AgentHubCore
import AppKit
import SwiftUI

/// Native frosted SwiftUI floating companion panel anchored beside the desktop pet.
/// Zero `@State` macros (Command Line Tools compatible); all state lives in `CompanionStore` / `AppModel`.
struct PetCompanionView: View {
    @ObservedObject var model: AppModel
    @ObservedObject var store: CompanionStore
    var onOpenStudio: () -> Void
    var onOpenMonitor: () -> Void
    var onClose: () -> Void
    var onDockBottomRight: () -> Void = {}

    static let panelSize = NSSize(width: 396, height: 560)

    var body: some View {
        VStack(spacing: 0) {
            headerBar
            Divider().opacity(0.6)
            if let banner = store.statusBanner, !banner.isEmpty {
                Text(banner)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Color(red: 0.14, green: 0.56, blue: 0.45))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color(red: 0.20, green: 0.62, blue: 0.52).opacity(0.14))
            }
            contentArea
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(width: Self.panelSize.width, height: Self.panelSize.height)
        .background(FrostedGlassBackground(material: .popover, blendingMode: .behindWindow))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.14), lineWidth: 1.0)
        )
    }

    // MARK: - Header & Tabs

    private var headerBar: some View {
        HStack(spacing: 6) {
            Picker("伴侣视图", selection: Binding(
                get: { store.activeTab == .settings ? .home : store.activeTab },
                set: { store.activeTab = $0 }
            )) {
                ForEach(CompanionTab.primaryCases) { tab in
                    if tab == .insights && store.unreadInsightCount > 0 {
                        Text("\(tab.rawValue) (\(store.unreadInsightCount))").tag(tab)
                    } else {
                        Text(tab.rawValue).tag(tab)
                    }
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 204)

            Spacer(minLength: 4)

            Button {
                store.isPinned.toggle()
            } label: {
                Image(systemName: store.isPinned ? "pin.fill" : "pin")
                    .font(.system(size: 11.5))
                    .foregroundStyle(store.isPinned ? Color.orange : .secondary)
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help(store.isPinned ? "已固定（点击取消固定，恢复边缘自动隐藏）" : "点击固定当前位置（也可直接拖动浮窗任意摆放）")

            Button(action: onOpenStudio) {
                Image(systemName: "macwindow")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help("打开双栏工作台")

            Button {
                store.activeTab = (store.activeTab == .settings) ? .home : .settings
            } label: {
                Image(systemName: store.activeTab == .settings ? "gearshape.fill" : "gearshape")
                    .font(.system(size: 11.5))
                    .foregroundStyle(store.activeTab == .settings ? Color.accentColor : .secondary)
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help("伴侣设置")

            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help("关闭 (Esc)")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
    }

    @ViewBuilder
    private var contentArea: some View {
        switch store.activeTab {
        case .home:
            homeTabView
        case .chat:
            chatTabView
        case .insights:
            insightsTabView
        case .settings:
            settingsTabView
        }
    }

    // MARK: - Tab 1: Home ("此刻" — Status, Usage, Top Insight, Quick Ask)

    private var homeTabView: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    if !store.hasCompletedOnboarding {
                        onboardingCard
                    }
                    homeStatusAlerts
                    homeUsageQuotaCard
                    homeTopInsightCard
                    homeContinueThreadCard
                }
                .padding(12)
            }
            Divider().opacity(0.5)
            homeQuickComposerBar
        }
    }

    @ViewBuilder
    private var homeStatusAlerts: some View {
        let showRed = model.watchdogRedCount > 0
        let showYellow = model.watchdogNotifyYellow && model.watchdogYellowCount > 0
        if (showRed || showYellow), let alert = model.watchdogTopAlert {
            let isRed = alert.alert_level == "red"
            let tint: Color = isRed ? Color(red: 0.90, green: 0.30, blue: 0.24) : .orange
            let tokK = Int((alert.context_tokens ?? 0) / 1000)
            HStack(spacing: 8) {
                Circle().fill(tint).frame(width: 7, height: 7)
                VStack(alignment: .leading, spacing: 1) {
                    Text("\(alert.project_name ?? "Antigravity") · 上下文\(isRed ? "红灯" : "偏高") \(tokK)K")
                        .font(.system(size: 11, weight: .semibold))
                        .lineLimit(1)
                    if let reason = alert.reasons?.first, !reason.isEmpty {
                        Text(reason)
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 4)
                Button("交接") {
                    model.launchHandoff(convId: alert.conversation_id, prompt: alert.handoff_prompt)
                }
                .buttonStyle(.borderedProminent)
                .tint(tint)
                .controlSize(.mini)
            }
            .padding(9)
            .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(tint.opacity(0.10)))
            .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(tint.opacity(0.28), lineWidth: 0.75))
        }

        if model.activeRunsCount > 0 {
            HStack(spacing: 7) {
                ProgressView().controlSize(.mini)
                Text("\(model.activeRunsCount) 个后台任务正在运行")
                    .font(.system(size: 11, weight: .medium))
                Spacer()
                Button("看工作台") { onOpenStudio() }
                    .buttonStyle(.borderless)
                    .font(.system(size: 10.5, weight: .semibold))
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.accentColor.opacity(0.10)))
        }
    }

    private var homeAgentRows: [(id: AgentID, name: String, quota: Double?, todayTokens: Int, statusColor: Color, running: Bool)] {
        let installed = model.agents.filter { $0.installed || (model.usage[$0.id]?.totals(for: .today).total ?? 0) > 0 || model.lowestRemainingQuota(for: $0.id) != nil }
        let rows = installed.map { ag -> (id: AgentID, name: String, quota: Double?, todayTokens: Int, statusColor: Color, running: Bool) in
            let dto = model.hubAgents[ag.id.rawValue]
            let healthStatus = dto?.health?.status
            let dot: Color = {
                if healthStatus == "cooldown" || healthStatus == "unavailable" { return .orange }
                if ag.running || healthStatus == "ready" || healthStatus == "budget_warn" { return Color(red: 0.20, green: 0.68, blue: 0.56) }
                return .secondary.opacity(0.45)
            }()
            let todayTok = model.usage[ag.id]?.totals(for: .today).total ?? 0
            return (ag.id, model.shortName(of: ag.id), model.lowestRemainingQuota(for: ag.id), todayTok, dot, ag.running)
        }
        return rows.sorted { lhs, rhs in
            if lhs.running != rhs.running { return lhs.running && !rhs.running }
            if lhs.todayTokens != rhs.todayTokens { return lhs.todayTokens > rhs.todayTokens }
            let lq = lhs.quota ?? 999
            let rq = rhs.quota ?? 999
            if lq != rq { return lq < rq }
            return lhs.name < rhs.name
        }
    }

    private static func formatCompactTokens(_ count: Int) -> String {
        if count <= 0 { return "—" }
        if count >= 1_000_000 { return String(format: "%.1fM", Double(count) / 1_000_000.0) }
        if count >= 1_000 { return String(format: "%.1fK", Double(count) / 1_000.0) }
        return "\(count)"
    }

    private var homeUsageQuotaCard: some View {
        let rows = Array(homeAgentRows.prefix(6))
        let totalTodayTokens = model.usage.values.reduce(0) { $0 + $1.totals(for: .today).total }
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "chart.bar.fill")
                    .font(.system(size: 10.5))
                    .foregroundStyle(Color(red: 0.20, green: 0.68, blue: 0.56))
                Text("用量与额度")
                    .font(.system(size: 11.5, weight: .semibold))
                Spacer()
                if let econ = store.economyPreview {
                    let spend = econ.today_spend_usd ?? 0
                    let cap = econ.daily_budget_usd ?? 0.5
                    Text(String(format: "$%.3f / $%.2f", spend, cap))
                        .font(.system(size: 10, weight: .medium).monospacedDigit())
                        .foregroundStyle((econ.budget_exceeded == true) ? Color.red : .secondary)
                } else if totalTodayTokens > 0 {
                    Text("今日 \(Self.formatCompactTokens(totalTodayTokens))")
                        .font(.system(size: 10).monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Button("详细") { onOpenMonitor() }
                    .buttonStyle(.borderless)
                    .font(.system(size: 10, weight: .semibold))
            }

            if rows.isEmpty {
                Text(model.hubConnected ? "暂无本地用量记录" : "正在连接本地数据…")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 6)
            } else {
                VStack(spacing: 6) {
                    ForEach(rows, id: \.id) { row in
                        HStack(spacing: 7) {
                            Circle()
                                .fill(row.statusColor)
                                .frame(width: 6, height: 6)
                            Text(row.name)
                                .font(.system(size: 11, weight: row.running ? .semibold : .regular))
                                .frame(width: 72, alignment: .leading)
                                .lineLimit(1)

                            if let q = row.quota {
                                let barColor: Color = q <= 20 ? Color(red: 0.90, green: 0.30, blue: 0.24) : (q <= 45 ? .orange : Color(red: 0.20, green: 0.68, blue: 0.56))
                                GeometryReader { geo in
                                    ZStack(alignment: .leading) {
                                        Capsule().fill(Color.primary.opacity(0.08))
                                        Capsule()
                                            .fill(barColor.opacity(0.85))
                                            .frame(width: max(2, geo.size.width * CGFloat(max(0, min(100, q)) / 100.0)))
                                    }
                                }
                                .frame(height: 5)
                                Text(String(format: "%.0f%%", q))
                                    .font(.system(size: 10).monospacedDigit())
                                    .foregroundStyle(.secondary)
                                    .frame(width: 30, alignment: .trailing)
                            } else {
                                Spacer()
                            }

                            Text(Self.formatCompactTokens(row.todayTokens))
                                .font(.system(size: 10).monospacedDigit())
                                .foregroundStyle(row.todayTokens > 0 ? .primary : .tertiary)
                                .frame(width: 46, alignment: .trailing)
                        }
                    }
                }
            }

            if totalTodayTokens > 0 || model.readyExternalCount > 0 {
                HStack(spacing: 8) {
                    Text("今日总 Token \(Self.formatCompactTokens(totalTodayTokens))")
                        .font(.system(size: 9.5).monospacedDigit())
                        .foregroundStyle(.tertiary)
                    Spacer()
                    if model.hubConnected {
                        Text("CLI 就绪 \(model.readyExternalCount)\(model.cooldownCount > 0 ? " · 冷却 \(model.cooldownCount)" : "")")
                            .font(.system(size: 9.5))
                            .foregroundStyle(.tertiary)
                    }
                }
            }
        }
        .padding(11)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color.primary.opacity(0.045)))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(Color.primary.opacity(0.07), lineWidth: 0.75))
    }

    @ViewBuilder
    private var homeTopInsightCard: some View {
        let top = store.insights.first(where: { $0.status == "unread" }) ?? store.insights.first
        if let ins = top {
            let tint: Color = {
                switch ins.category {
                case "forgotten_thread": return .orange
                case "recurring_pitfall": return Color(red: 0.90, green: 0.30, blue: 0.24)
                case "cost_efficiency": return Color(red: 0.20, green: 0.68, blue: 0.56)
                default: return Color(red: 0.26, green: 0.55, blue: 0.88)
                }
            }()
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Text(ins.categoryLabel)
                        .font(.system(size: 9.5, weight: .semibold))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(tint.opacity(0.16)))
                        .foregroundStyle(tint)
                    Text(ins.title)
                        .font(.system(size: 11.5, weight: .semibold))
                        .lineLimit(1)
                    Spacer(minLength: 2)
                    Button("全部 (\(store.insights.count))") {
                        store.activeTab = .insights
                    }
                    .buttonStyle(.borderless)
                    .font(.system(size: 10, weight: .medium))
                }
                Text(ins.body)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 8) {
                    Button("交给后台跑") {
                        Task { await store.actOnInsight(id: ins.id, action: "dispatch") }
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.mini)
                    Button("忽略") {
                        Task { await store.actOnInsight(id: ins.id, action: "dismiss") }
                    }
                    .buttonStyle(.borderless)
                    .font(.system(size: 10))
                    .foregroundStyle(.tertiary)
                    Spacer()
                }
            }
            .padding(11)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color.primary.opacity(0.04)))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(tint.opacity(0.24), lineWidth: 0.75))
        } else {
            HStack(spacing: 8) {
                Image(systemName: "lightbulb")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                Text("暂无新的主动洞察")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                Spacer()
                Button("立即复盘") {
                    store.activeTab = .insights
                    Task { await store.runReflectionNow() }
                }
                .controlSize(.mini)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 9)
            .background(RoundedRectangle(cornerRadius: 11, style: .continuous).fill(Color.primary.opacity(0.035)))
        }
    }

    @ViewBuilder
    private var homeContinueThreadCard: some View {
        if let last = store.threads.first {
            Button {
                Task { await store.openThread(last.id) }
            } label: {
                HStack(spacing: 7) {
                    Image(systemName: "clock.arrow.circlepath")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("继续上次对话")
                            .font(.system(size: 9.5))
                            .foregroundStyle(.tertiary)
                        Text(last.title)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(.primary)
                            .lineLimit(1)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(.tertiary)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
                .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Color.primary.opacity(0.035)))
            }
            .buttonStyle(.plain)
        }
    }

    private var homeQuickComposerBar: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                quickPill("复盘待办") {
                    Task { await store.sendMessage(overrideText: "复盘我最近一周跨工具遗漏的待办", overrideMode: .chat) }
                }
                quickPill("避坑清单") {
                    Task { await store.sendMessage(overrideText: "总结我最近反复踩过的报错，起草避坑清单", overrideMode: .background) }
                }
                Spacer()
                Button {
                    store.startNewThread()
                } label: {
                    Text("新对话")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
            }

            HStack(spacing: 8) {
                TextField("随口问一句，或丢个后台慢跑任务…", text: $store.composerText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(RoundedRectangle(cornerRadius: 9).fill(Color(nsColor: .controlBackgroundColor)))
                    .overlay(RoundedRectangle(cornerRadius: 9).stroke(Color.secondary.opacity(0.25), lineWidth: 0.75))
                    .onSubmit {
                        Task { await store.sendMessage() }
                    }

                Button {
                    Task { await store.sendMessage() }
                } label: {
                    if store.isSending {
                        ProgressView().controlSize(.small)
                            .frame(width: 26, height: 26)
                    } else {
                        Image(systemName: "arrow.up.circle.fill")
                            .font(.system(size: 23))
                            .foregroundStyle(store.composerText.trimmingCharacters(in: .whitespaces).isEmpty ? Color.secondary.opacity(0.4) : Color.accentColor)
                    }
                }
                .buttonStyle(.plain)
                .disabled(store.isSending)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
    }

    private func quickPill(_ label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(.secondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Capsule().fill(Color.primary.opacity(0.06)))
        }
        .buttonStyle(.plain)
    }

    // MARK: - Tab 1: Direct Chat & Economy Background Dispatch

    private var chatTabView: some View {
        VStack(spacing: 0) {
            chatMetaStrip
            Divider().opacity(0.4)

            if !store.hasCompletedOnboarding {
                onboardingCard
                    .padding(12)
            }

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        if store.messages.isEmpty {
                            emptyChatSuggestions
                        } else {
                            ForEach(store.messages) { msg in
                                messageBubble(msg)
                                    .id(msg.id)
                            }
                        }
                    }
                    .padding(12)
                }
                .onChange(of: store.messages.count) { _, _ in
                    if let lastId = store.messages.last?.id {
                        withAnimation(.easeOut(duration: 0.2)) {
                            proxy.scrollTo(lastId, anchor: .bottom)
                        }
                    }
                }
            }

            Divider().opacity(0.5)
            composerBar
        }
    }

    private var manualCandidateAgents: [HubAgentDTO] {
        model.hubAgents.values
            .filter { $0.id != "antigravity" && (($0.cli?.available == true) || ($0.installed == true)) }
            .sorted { lhs, rhs in
                let lr = (lhs.health?.status == "ready" || lhs.health?.status == "budget_warn") ? 0 : 1
                let rr = (rhs.health?.status == "ready" || rhs.health?.status == "budget_warn") ? 0 : 1
                if lr != rr { return lr < rr }
                return (lhs.shortName ?? lhs.id) < (rhs.shortName ?? rhs.id)
            }
    }

    private var chatMetaStrip: some View {
        HStack(spacing: 6) {
            Menu {
                Button {
                    store.config.routing_mode = CompanionRoutingMode.economy.rawValue
                    Task { await store.saveConfig() }
                } label: {
                    Text(store.config.routing_mode == "economy" ? "✓ 省钱自动" : "省钱自动")
                }
                Button {
                    store.config.routing_mode = CompanionRoutingMode.balanced.rawValue
                    Task { await store.saveConfig() }
                } label: {
                    Text(store.config.routing_mode == "balanced" ? "✓ 均衡推荐" : "均衡推荐")
                }
                Divider()
                Menu(store.config.routing_mode == "manual" ? "✓ 指定成员" : "指定成员") {
                    let candidates = manualCandidateAgents
                    if candidates.isEmpty {
                        Text("暂无已就绪外部 CLI")
                    } else {
                        ForEach(candidates) { ag in
                            let labelName = model.shortName(for: ag.id)
                            let opts = ag.models?.options ?? []
                            if opts.isEmpty {
                                Button {
                                    store.config.routing_mode = CompanionRoutingMode.manual.rawValue
                                    store.config.preferred_agent = ag.id
                                    store.config.preferred_model = ""
                                    Task { await store.saveConfig() }
                                } label: {
                                    let isSel = store.config.routing_mode == "manual" && store.config.preferred_agent == ag.id
                                    Text(isSel ? "✓ \(labelName)" : labelName)
                                }
                            } else {
                                Menu(store.config.routing_mode == "manual" && store.config.preferred_agent == ag.id ? "● \(labelName)" : labelName) {
                                    Button {
                                        store.config.routing_mode = CompanionRoutingMode.manual.rawValue
                                        store.config.preferred_agent = ag.id
                                        store.config.preferred_model = ""
                                        Task { await store.saveConfig() }
                                    } label: {
                                        let isSel = store.config.routing_mode == "manual" && store.config.preferred_agent == ag.id && store.config.preferred_model.isEmpty
                                        Text(isSel ? "✓ 默认模型" : "默认模型")
                                    }
                                    Divider()
                                    ForEach(opts) { opt in
                                        Button {
                                            store.config.routing_mode = CompanionRoutingMode.manual.rawValue
                                            store.config.preferred_agent = ag.id
                                            store.config.preferred_model = opt.id
                                            Task { await store.saveConfig() }
                                        } label: {
                                            let isSel = store.config.routing_mode == "manual" && store.config.preferred_agent == ag.id && store.config.preferred_model == opt.id
                                            Text(isSel ? "✓ \(opt.label)" : opt.label)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    Circle()
                        .fill(store.economyPreview?.budget_exceeded == true && store.config.routing_mode == "economy" ? Color.red : Color(red: 0.20, green: 0.68, blue: 0.56))
                        .frame(width: 6, height: 6)
                    Text(routeBadgeText)
                        .font(.system(size: 10.5, weight: .semibold))
                        .lineLimit(1)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3.5)
                .background(Capsule().fill(Color.primary.opacity(0.07)))
            }
            .menuStyle(.borderlessButton)
            .fixedSize()

            Menu {
                Button {
                    store.selectProject("")
                } label: {
                    Text(store.selectedProjectPath.isEmpty ? "✓ 无项目（纯对话）" : "无项目（纯对话）")
                }
                if !store.projects.isEmpty {
                    Divider()
                    Section("常用 / 活跃项目") {
                        ForEach(store.projects.prefix(12)) { proj in
                            Button {
                                store.selectProject(proj.path)
                            } label: {
                                var suffix = ""
                                if proj.activeInAntigravity == true { suffix += " · 活跃" }
                                if proj.pinned == true { suffix += " ★" }
                                let prefix = (store.selectedProjectPath == proj.path) ? "✓ " : ""
                                return Text("\(prefix)\(proj.name)\(suffix)")
                            }
                        }
                    }
                }
                Divider()
                Button("选择本地文件夹…") {
                    store.browseProjectFolder()
                }
            } label: {
                HStack(spacing: 3.5) {
                    Image(systemName: "folder")
                        .font(.system(size: 9.5))
                    Text(store.selectedProjectPath.isEmpty ? "纯对话" : URL(fileURLWithPath: store.selectedProjectPath).lastPathComponent)
                        .font(.system(size: 10, weight: store.selectedProjectPath.isEmpty ? .regular : .medium))
                        .lineLimit(1)
                }
                .padding(.horizontal, 7)
                .padding(.vertical, 3)
                .background(Capsule().fill(store.selectedProjectPath.isEmpty ? Color.primary.opacity(0.06) : Color.blue.opacity(0.13)))
                .foregroundStyle(store.selectedProjectPath.isEmpty ? .secondary : .primary)
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .help(store.selectedProjectPath.isEmpty ? "当前未绑定项目目录（点击选择）" : "关联目录：\(store.selectedProjectPath)（点击切换或清除）")

            Spacer(minLength: 2)

            if !store.threads.isEmpty {
                Menu {
                    Button("+ 新建对话") { store.startNewThread() }
                    Divider()
                    ForEach(store.threads.prefix(12)) { th in
                        Button {
                            Task { await store.loadThread(th.id) }
                        } label: {
                            Text(th.id == store.currentThreadId ? "✓ \(th.title)" : th.title)
                        }
                    }
                } label: {
                    Image(systemName: "clock.arrow.circlepath")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
                .help("切换历史对话")
            }

            Button {
                store.startNewThread()
            } label: {
                Image(systemName: "square.and.pencil")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            .help("新建对话")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
    }

    private var routeBadgeText: String {
        if store.config.routing_mode == "manual" && !store.config.preferred_agent.isEmpty {
            let shortAgent = model.shortName(for: store.config.preferred_agent)
            if !store.config.preferred_model.isEmpty {
                let shortModel = store.config.preferred_model.split(separator: "/").last.map(String.init) ?? store.config.preferred_model
                return "指定 · \(shortAgent) · \(shortModel)"
            }
            return "指定 · \(shortAgent)"
        }
        if store.config.routing_mode == "balanced" {
            return "均衡推荐"
        }
        if let disp = store.economyPreview?.display_name, !disp.isEmpty {
            return "省钱 · \(disp)"
        }
        return "省钱自动"
    }

    private var routeSubtitleText: String {
        switch store.config.routing_mode {
        case "balanced":
            let base = "均衡推荐 · 按健康分与任务类型自动挑选就绪 CLI"
            if let first = model.routingRecommended.first {
                return "\(base)（当前首选：\(model.shortName(for: first))）"
            }
            return base
        case "manual":
            if store.config.preferred_agent.isEmpty {
                return "指定成员 · 请在左上角下拉选择具体成员"
            }
            let shortAgent = model.shortName(for: store.config.preferred_agent)
            if store.config.preferred_model.isEmpty {
                return "指定成员 · 固定使用 \(shortAgent)（默认模型）"
            }
            let shortModel = store.config.preferred_model.split(separator: "/").last.map(String.init) ?? store.config.preferred_model
            return "指定成员 · 固定使用 \(shortAgent) / \(shortModel)"
        default:
            return store.economyPreview?.reason ?? "自动挑选最低成本且未冷却的 CLI 模型，不心疼主力额度。"
        }
    }

    private var onboardingCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Image(systemName: "sparkles")
                    .foregroundStyle(Color(red: 0.20, green: 0.68, blue: 0.56))
                Text("欢迎使用桌面精灵伴侣")
                    .font(.system(size: 12.5, weight: .semibold))
                Spacer()
            }
            Text("把不急的整理、调研和初稿直接丢给我用便宜模型后台慢跑；我也会在征得你同意后，只读脱敏分析各工具历史记录，定期给出主动提醒。")
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Toggle("启用跨工具记忆与主动反馈", isOn: $store.config.memory_enabled)
                    .font(.system(size: 11))
                    .toggleStyle(.checkbox)
                Spacer()
                Button("开始使用") {
                    store.completeOnboarding()
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
            }
        }
        .padding(11)
        .background(RoundedRectangle(cornerRadius: 11).fill(Color(red: 0.20, green: 0.68, blue: 0.56).opacity(0.10)))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(Color(red: 0.20, green: 0.68, blue: 0.56).opacity(0.30), lineWidth: 0.8))
    }

    private var emptyChatSuggestions: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("随口聊聊，或把杂活甩给便宜模型后台跑")
                .font(.system(size: 13, weight: .semibold))
            Text(routeSubtitleText)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 6) {
                suggestionChip("复盘我最近一周跨工具遗漏的待办", mode: .chat)
                suggestionChip("总结我最近反复踩过的报错，起草避坑清单", mode: .background)
                suggestionChip("后台调研某个方案的利弊，整理成简洁要点", mode: .background)
            }
            if let last = store.threads.first {
                Divider().opacity(0.45).padding(.top, 4)
                homeContinueThreadCard
                    .id("continue-\(last.id)")
            }
        }
        .padding(.vertical, 18)
        .padding(.horizontal, 6)
    }

    private func suggestionChip(_ text: String, mode: CompanionSendMode) -> some View {
        Button {
            Task { await store.sendMessage(overrideText: text, overrideMode: mode) }
        } label: {
            HStack(spacing: 6) {
                Text(mode == .background ? "后台" : "轻聊")
                    .font(.system(size: 9.5, weight: .semibold))
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1.5)
                    .background(Capsule().fill(mode == .background ? Color.orange.opacity(0.18) : Color.blue.opacity(0.15)))
                    .foregroundStyle(mode == .background ? Color.orange : Color.blue)
                Text(text)
                    .font(.system(size: 11.5))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer()
                Image(systemName: "arrow.up.right")
                    .font(.system(size: 9.5))
                    .foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(RoundedRectangle(cornerRadius: 9).fill(Color.primary.opacity(0.05)))
        }
        .buttonStyle(.plain)
    }

    private func markdownText(_ raw: String) -> Text {
        if let attr = try? AttributedString(
            markdown: raw,
            options: AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        ) {
            return Text(attr)
        }
        return Text(raw)
    }

    private func messageBubble(_ msg: CompanionMessageDTO) -> some View {
        let isUser = (msg.role == "user")
        return HStack {
            if isUser { Spacer(minLength: 44) }
            VStack(alignment: .leading, spacing: 5) {
                if isUser {
                    Text(msg.content)
                        .font(.system(size: 12))
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    MarkdownBlockView(content: msg.content)
                        .textSelection(.enabled)
                }

                if !isUser {
                    HStack(spacing: 6) {
                        if msg.status == "running" {
                            ProgressView().controlSize(.mini)
                        }
                        if let aid = msg.agent_id, !aid.isEmpty {
                            let ms = (msg.model_spec ?? "").split(separator: "/").last.map(String.init) ?? ""
                            Text(ms.isEmpty ? model.shortName(for: aid) : "\(model.shortName(for: aid)) · \(ms)")
                                .font(.system(size: 9.5))
                                .foregroundStyle(.secondary)
                        }
                        if let rid = msg.run_id, !rid.isEmpty {
                            Button("工作台") { onOpenStudio() }
                                .buttonStyle(.borderless)
                                .font(.system(size: 9.5, weight: .semibold))
                        }
                        if let refs = msg.memory_refs, !refs.isEmpty {
                            Text("参考 \(refs.count) 条记忆")
                                .font(.system(size: 9.5))
                                .foregroundStyle(Color(red: 0.20, green: 0.68, blue: 0.56))
                        }
                        Spacer(minLength: 0)
                        Button {
                            model.copyText(msg.content, notice: "已复制精灵回复")
                        } label: {
                            Image(systemName: "doc.on.doc")
                                .font(.system(size: 9.5))
                                .foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(isUser ? Color.accentColor.opacity(0.20) : Color.primary.opacity(0.06))
            )
            if !isUser { Spacer(minLength: 32) }
        }
    }

    private var composerBar: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                ForEach(CompanionSendMode.allCases) { m in
                    Button {
                        store.composerMode = m
                    } label: {
                        Text(m.label)
                            .font(.system(size: 10, weight: store.composerMode == m ? .semibold : .regular))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2.5)
                            .background(Capsule().fill(store.composerMode == m ? Color.accentColor.opacity(0.22) : Color.primary.opacity(0.05)))
                            .foregroundStyle(store.composerMode == m ? Color.accentColor : .secondary)
                    }
                    .buttonStyle(.plain)
                    .help(m.hint)
                }
                Spacer()
                if let econ = store.economyPreview {
                    let spend = econ.today_spend_usd ?? 0
                    let cap = econ.daily_budget_usd ?? 0.5
                    Text(String(format: "今日 $%.3f/$%.2f", spend, cap))
                        .font(.system(size: 9.5).monospacedDigit())
                        .foregroundStyle((econ.budget_exceeded == true) ? Color.red : .secondary)
                }
            }

            HStack(spacing: 8) {
                TextField("直接跟桌宠说，或丢一个后台慢跑任务…", text: $store.composerText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(RoundedRectangle(cornerRadius: 9).fill(Color(nsColor: .controlBackgroundColor)))
                    .overlay(RoundedRectangle(cornerRadius: 9).stroke(Color.secondary.opacity(0.25), lineWidth: 0.75))
                    .onSubmit {
                        Task { await store.sendMessage() }
                    }

                Button {
                    Task { await store.sendMessage() }
                } label: {
                    if store.isSending {
                        ProgressView().controlSize(.small)
                            .frame(width: 28, height: 28)
                    } else {
                        Image(systemName: "arrow.up.circle.fill")
                            .font(.system(size: 24))
                            .foregroundStyle(store.composerText.trimmingCharacters(in: .whitespaces).isEmpty ? Color.secondary.opacity(0.4) : Color.accentColor)
                    }
                }
                .buttonStyle(.plain)
                .disabled(store.isSending)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
    }

    // MARK: - Tab 2: Proactive Insights & Cross-Agent Memory

    private var insightsTabView: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Picker("子视图", selection: $store.insightSubTab) {
                    Text("主动反馈 (\(store.insights.count))").tag(0)
                    Text("本地记忆 (\(store.memoryTotalCount))").tag(1)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 220)

                Spacer()

                if store.insightSubTab == 0 {
                    Button {
                        Task { await store.runReflectionNow() }
                    } label: {
                        HStack(spacing: 4) {
                            if store.isReflecting { ProgressView().controlSize(.mini) }
                            Text("立即复盘")
                                .font(.system(size: 11, weight: .medium))
                        }
                    }
                    .controlSize(.small)
                    .disabled(store.isReflecting)
                } else {
                    Button {
                        Task { await store.reindexMemories() }
                    } label: {
                        HStack(spacing: 4) {
                            if store.isIndexingMemory { ProgressView().controlSize(.mini) }
                            Text("刷新索引")
                                .font(.system(size: 11, weight: .medium))
                        }
                    }
                    .controlSize(.small)
                    .disabled(store.isIndexingMemory)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            Divider().opacity(0.4)

            if store.insightSubTab == 0 {
                ScrollView {
                    LazyVStack(spacing: 8) {
                        if store.insights.isEmpty {
                            VStack(spacing: 8) {
                                Image(systemName: "lightbulb")
                                    .font(.system(size: 24))
                                    .foregroundStyle(.tertiary)
                                Text("还没有主动洞察。先点「立即复盘」扫描跨工具记录。")
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(.secondary)
                                    .multilineTextAlignment(.center)
                            }
                            .padding(.vertical, 48)
                        } else {
                            ForEach(store.insights) { ins in
                                insightCard(ins)
                            }
                        }
                    }
                    .padding(12)
                }
            } else {
                memoryBrowserView
            }
        }
    }

    private func insightCard(_ ins: ProactiveInsightDTO) -> some View {
        let tint: Color = {
            switch ins.category {
            case "forgotten_thread": return .orange
            case "recurring_pitfall": return Color(red: 0.90, green: 0.30, blue: 0.24)
            case "cost_efficiency": return Color(red: 0.20, green: 0.68, blue: 0.56)
            default: return Color(red: 0.26, green: 0.55, blue: 0.88)
            }
        }()
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Text(ins.categoryLabel)
                    .font(.system(size: 9.5, weight: .semibold))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Capsule().fill(tint.opacity(0.16)))
                    .foregroundStyle(tint)
                Text(ins.title)
                    .font(.system(size: 12, weight: .semibold))
                    .lineLimit(1)
                Spacer()
                if ins.status == "unread" {
                    Circle().fill(tint).frame(width: 6, height: 6)
                }
            }
            Text(ins.body)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 6) {
                Button("交给后台跑") {
                    Task { await store.actOnInsight(id: ins.id, action: "dispatch") }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.mini)
                Spacer()
                Button("👍") {
                    Task { await store.actOnInsight(id: ins.id, action: "helpful") }
                }
                .buttonStyle(.plain)
                .help("有用")
                Button("少推") {
                    Task { await store.actOnInsight(id: ins.id, action: "less_like_this") }
                }
                .buttonStyle(.borderless)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                Button("忽略") {
                    Task { await store.actOnInsight(id: ins.id, action: "dismiss") }
                }
                .buttonStyle(.borderless)
                .font(.system(size: 10))
                .foregroundStyle(.tertiary)
            }
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 11).fill(Color.primary.opacity(0.05)))
        .overlay(RoundedRectangle(cornerRadius: 11).stroke(tint.opacity(0.22), lineWidth: 0.75))
    }

    private var memoryBrowserView: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                TextField("搜索跨工具历史记忆…", text: $store.memoryQuery)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 11.5))
                    .onSubmit {
                        Task { await store.searchMemories() }
                    }
                Button("搜索") {
                    Task { await store.searchMemories() }
                }
                .controlSize(.small)
                Button("清空") {
                    Task { await store.clearAllMemories() }
                }
                .controlSize(.small)
                .foregroundStyle(.red)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)

            ScrollView {
                LazyVStack(spacing: 7) {
                    if store.memories.isEmpty {
                        Text("暂无已索引记忆（全部数据均先在本机脱敏存储）")
                            .font(.system(size: 11))
                            .foregroundStyle(.tertiary)
                            .padding(.vertical, 36)
                    } else {
                        ForEach(store.memories) { mem in
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 6) {
                                    Text(mem.source_agent)
                                        .font(.system(size: 9.5, weight: .semibold))
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 1.5)
                                        .background(Capsule().fill(Color.primary.opacity(0.08)))
                                    if let pn = mem.project_name, !pn.isEmpty {
                                        Text(pn)
                                            .font(.system(size: 9.5))
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    Button {
                                        Task { await store.deleteMemory(id: mem.id) }
                                    } label: {
                                        Image(systemName: "trash")
                                            .font(.system(size: 9.5))
                                            .foregroundStyle(.tertiary)
                                    }
                                    .buttonStyle(.plain)
                                }
                                Text(mem.title)
                                    .font(.system(size: 11.5, weight: .medium))
                                    .lineLimit(1)
                                if let sum = mem.summary_text, !sum.isEmpty {
                                    Text(sum)
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(.secondary)
                                        .lineLimit(2)
                                }
                            }
                            .padding(9)
                            .background(RoundedRectangle(cornerRadius: 9).fill(Color.primary.opacity(0.04)))
                        }
                    }
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 12)
            }
        }
    }

    // MARK: - Tab 3: Settings, Privacy & Diagnostics

    private var settingsTabView: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                settingSection("桌宠停靠与自动隐藏") {
                    Picker("边缘停靠模式", selection: Binding(
                        get: { model.petDockEdge },
                        set: { model.setPetDockEdge($0) }
                    )) {
                        ForEach(PetDockEdge.allCases) { edge in
                            Text(edge.label).tag(edge)
                        }
                    }
                    .font(.system(size: 11.5))

                    Toggle("鼠标靠近桌宠自动弹出浮窗（默认点击打开）", isOn: Binding(
                        get: { model.petHoverExpandCompanion },
                        set: { model.setPetHoverExpandCompanion($0) }
                    ))
                    .font(.system(size: 11.5))

                    Toggle("固定浮窗（不自动收起，支持拖动摆放）", isOn: $store.isPinned)
                        .font(.system(size: 11.5))

                    Button("一键贴右下角自动隐藏") {
                        onDockBottomRight()
                    }
                    .controlSize(.small)
                }

                settingSection("经济档与后台路由") {
                    Picker("路由策略", selection: $store.config.routing_mode) {
                        ForEach(CompanionRoutingMode.allCases) { rm in
                            Text(rm.label).tag(rm.rawValue)
                        }
                    }
                    .font(.system(size: 11.5))

                    HStack {
                        Text("每日预算上限 ($)")
                            .font(.system(size: 11.5))
                        Spacer()
                        TextField("0.50", value: $store.config.daily_budget_usd, format: .number)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 72)
                    }
                    HStack {
                        Text("最低额度保护 (%)")
                            .font(.system(size: 11.5))
                        Spacer()
                        TextField("30", value: $store.config.min_quota_pct, format: .number)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 72)
                    }
                }

                settingSection("主动反馈节奏") {
                    Toggle("启用定期主动反馈", isOn: $store.config.proactive_enabled)
                        .font(.system(size: 11.5))
                    HStack {
                        Text("反思间隔 (分钟)")
                            .font(.system(size: 11.5))
                        Spacer()
                        TextField("180", value: $store.config.proactive_interval_min, format: .number)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 72)
                    }
                    HStack {
                        Text("每日最多主动次数")
                            .font(.system(size: 11.5))
                        Spacer()
                        TextField("2", value: $store.config.proactive_max_per_day, format: .number)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 72)
                    }
                    HStack {
                        Text("勿扰时段 (时)")
                            .font(.system(size: 11.5))
                        Spacer()
                        TextField("23", value: $store.config.quiet_hours_start, format: .number)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 44)
                        Text("–").foregroundStyle(.secondary)
                        TextField("8", value: $store.config.quiet_hours_end, format: .number)
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 44)
                    }
                }

                settingSection("跨工具记忆隐私（先脱敏后入库）") {
                    Toggle("允许只读索引本地聊天记录", isOn: $store.config.memory_enabled)
                        .font(.system(size: 11.5))
                    LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], alignment: .leading, spacing: 4) {
                        ForEach(CompanionStore.availableMemoryAgents, id: \.id) { item in
                            Toggle(item.label, isOn: Binding(
                                get: { store.config.memory_agents.contains(item.id) },
                                set: { on in
                                    if on {
                                        if !store.config.memory_agents.contains(item.id) {
                                            store.config.memory_agents.append(item.id)
                                        }
                                    } else {
                                        store.config.memory_agents.removeAll { $0 == item.id }
                                    }
                                }
                            ))
                            .font(.system(size: 11))
                            .toggleStyle(.checkbox)
                        }
                    }
                }

                settingSection("系统与快捷键") {
                    Picker("全局呼出快捷键", selection: Binding(
                        get: { store.hotKeyPreset },
                        set: { store.setHotKeyPreset($0) }
                    )) {
                        ForEach(HotKeyPreset.allCases) { p in
                            Text(p.label).tag(p)
                        }
                    }
                    .font(.system(size: 11.5))

                    Toggle("登录 macOS 时自动启动", isOn: Binding(
                        get: { store.launchAtLogin },
                        set: { store.setLaunchAtLogin($0) }
                    ))
                    .font(.system(size: 11.5))

                    HStack(spacing: 8) {
                        Button("保存伴侣设置") {
                            Task { await store.saveConfig() }
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)

                        Button("导出脱敏诊断包") {
                            Task { _ = await store.exportDiagnostics() }
                        }
                        .controlSize(.small)
                    }
                    .padding(.top, 4)
                }
            }
            .padding(12)
        }
    }

    private func settingSection<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 7) {
                content()
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 10).fill(Color.primary.opacity(0.04)))
        }
    }
}

// MARK: - Block-level Markdown Renderer (Headings, Lists, Tables, Code, Quotes)

private enum CompanionMarkdownBlock: Identifiable {
    case heading(id: Int, level: Int, text: String)
    case paragraph(id: Int, text: String)
    case bullet(id: Int, text: String)
    case numbered(id: Int, index: String, text: String)
    case quote(id: Int, text: String)
    case code(id: Int, text: String)
    case table(id: Int, headers: [String], rows: [[String]])
    case divider(id: Int)

    var id: Int {
        switch self {
        case .heading(let id, _, _),
             .paragraph(let id, _),
             .bullet(let id, _),
             .numbered(let id, _, _),
             .quote(let id, _),
             .code(let id, _),
             .table(let id, _, _),
             .divider(let id):
            return id
        }
    }
}

private struct MarkdownBlockView: View {
    let content: String

    private var blocks: [CompanionMarkdownBlock] {
        Self.parse(content)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(blocks) { block in
                switch block {
                case .heading(_, let level, let text):
                    inlineText(text)
                        .font(.system(size: level <= 2 ? 12.5 : 12, weight: .semibold))
                        .foregroundStyle(.primary)
                        .padding(.top, level <= 2 ? 4 : 2)
                        .fixedSize(horizontal: false, vertical: true)

                case .paragraph(_, let text):
                    inlineText(text)
                        .font(.system(size: 11.8))
                        .fixedSize(horizontal: false, vertical: true)

                case .bullet(_, let text):
                    HStack(alignment: .top, spacing: 6) {
                        Text("•")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                        inlineText(text)
                            .font(.system(size: 11.6))
                            .fixedSize(horizontal: false, vertical: true)
                    }

                case .numbered(_, let index, let text):
                    HStack(alignment: .top, spacing: 5) {
                        Text("\(index).")
                            .font(.system(size: 11, weight: .medium).monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(minWidth: 16, alignment: .trailing)
                        inlineText(text)
                            .font(.system(size: 11.6))
                            .fixedSize(horizontal: false, vertical: true)
                    }

                case .quote(_, let text):
                    HStack(alignment: .top, spacing: 7) {
                        RoundedRectangle(cornerRadius: 1)
                            .fill(Color.accentColor.opacity(0.55))
                            .frame(width: 2.5)
                        inlineText(text)
                            .font(.system(size: 11.2))
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.vertical, 2)

                case .code(_, let text):
                    ScrollView(.horizontal, showsIndicators: false) {
                        Text(text)
                            .font(.system(size: 10.5, design: .monospaced))
                            .padding(8)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.06)))

                case .table(_, let headers, let rows):
                    VStack(alignment: .leading, spacing: 0) {
                        if !headers.isEmpty {
                            HStack(alignment: .top, spacing: 6) {
                                ForEach(Array(headers.enumerated()), id: \.offset) { col in
                                    inlineText(col.element)
                                        .font(.system(size: 10, weight: .semibold))
                                        .foregroundStyle(.secondary)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                            .padding(.horizontal, 7)
                            .padding(.vertical, 5)
                            .background(Color.primary.opacity(0.06))
                        }
                        ForEach(Array(rows.enumerated()), id: \.offset) { rowItem in
                            Divider().opacity(0.35)
                            HStack(alignment: .top, spacing: 6) {
                                ForEach(Array(0..<max(headers.count, rowItem.element.count)), id: \.self) { idx in
                                    let cell = idx < rowItem.element.count ? rowItem.element[idx] : ""
                                    inlineText(cell)
                                        .font(.system(size: 10.6))
                                        .fixedSize(horizontal: false, vertical: true)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                            .padding(.horizontal, 7)
                            .padding(.vertical, 5)
                        }
                    }
                    .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color.primary.opacity(0.03)))
                    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(Color.primary.opacity(0.09), lineWidth: 0.7))

                case .divider:
                    Divider().opacity(0.45).padding(.vertical, 2)
                }
            }
        }
    }

    private func inlineText(_ raw: String) -> Text {
        if let attr = try? AttributedString(
            markdown: raw,
            options: AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        ) {
            return Text(attr)
        }
        return Text(raw)
    }

    private static func isTableRow(_ line: String) -> Bool {
        let t = line.trimmingCharacters(in: .whitespaces)
        return t.hasPrefix("|") && t.contains("|") && t.dropFirst().contains("|")
    }

    private static func isTableSeparator(_ line: String) -> Bool {
        let t = line.trimmingCharacters(in: .whitespaces)
        guard t.contains("-") && t.contains("|") else { return false }
        let allowed = CharacterSet(charactersIn: "|-: ")
        return t.unicodeScalars.allSatisfy { allowed.contains($0) }
    }

    private static func splitTableRow(_ line: String) -> [String] {
        var t = line.trimmingCharacters(in: .whitespaces)
        if t.hasPrefix("|") { t.removeFirst() }
        if t.hasSuffix("|") { t.removeLast() }
        return t.split(separator: "|", omittingEmptySubsequences: false)
            .map { $0.trimmingCharacters(in: .whitespaces) }
    }

    private static func parse(_ raw: String) -> [CompanionMarkdownBlock] {
        let lines = raw.components(separatedBy: .newlines)
        var out: [CompanionMarkdownBlock] = []
        var nextId = 0
        var i = 0

        func bump() -> Int {
            defer { nextId += 1 }
            return nextId
        }

        while i < lines.count {
            let line = lines[i]
            let trimmed = line.trimmingCharacters(in: .whitespaces)

            if trimmed.isEmpty {
                i += 1
                continue
            }

            // Fenced code block
            if trimmed.hasPrefix("```") {
                var codeLines: [String] = []
                i += 1
                while i < lines.count && !lines[i].trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                    codeLines.append(lines[i])
                    i += 1
                }
                if i < lines.count { i += 1 }
                out.append(.code(id: bump(), text: codeLines.joined(separator: "\n")))
                continue
            }

            // Horizontal rule
            if trimmed == "---" || trimmed == "***" || trimmed == "___" {
                out.append(.divider(id: bump()))
                i += 1
                continue
            }

            // Table
            if isTableRow(trimmed) {
                var headerCells: [String] = []
                var rows: [[String]] = []
                if i + 1 < lines.count && isTableSeparator(lines[i + 1]) {
                    headerCells = splitTableRow(trimmed)
                    i += 2
                }
                while i < lines.count && isTableRow(lines[i]) {
                    if !isTableSeparator(lines[i]) {
                        rows.append(splitTableRow(lines[i]))
                    }
                    i += 1
                }
                out.append(.table(id: bump(), headers: headerCells, rows: rows))
                continue
            }

            // Heading (# / ## / ### / ####)
            if trimmed.hasPrefix("#") {
                let level = trimmed.prefix { $0 == "#" }.count
                let after = trimmed.dropFirst(level)
                if level <= 6 && (after.isEmpty || after.hasPrefix(" ")) {
                    let text = after.trimmingCharacters(in: .whitespaces)
                    out.append(.heading(id: bump(), level: level, text: text))
                    i += 1
                    continue
                }
            }

            // Blockquote
            if trimmed.hasPrefix("> ") || trimmed == ">" {
                var quoteLines: [String] = []
                while i < lines.count {
                    let qt = lines[i].trimmingCharacters(in: .whitespaces)
                    if qt.hasPrefix("> ") {
                        quoteLines.append(String(qt.dropFirst(2)))
                        i += 1
                    } else if qt == ">" {
                        quoteLines.append("")
                        i += 1
                    } else {
                        break
                    }
                }
                out.append(.quote(id: bump(), text: quoteLines.joined(separator: "\n")))
                continue
            }

            // Bullet list
            if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("• ") {
                out.append(.bullet(id: bump(), text: String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)))
                i += 1
                continue
            }

            // Numbered list
            if let dotIdx = trimmed.firstIndex(of: ".") {
                let prefix = String(trimmed[..<dotIdx])
                let after = trimmed[trimmed.index(after: dotIdx)...]
                if !prefix.isEmpty && prefix.count <= 3 && prefix.allSatisfy(\.isNumber) && after.hasPrefix(" ") {
                    out.append(.numbered(id: bump(), index: prefix, text: after.trimmingCharacters(in: .whitespaces)))
                    i += 1
                    continue
                }
            }

            // Paragraph
            var paraLines: [String] = [trimmed]
            i += 1
            while i < lines.count {
                let nt = lines[i].trimmingCharacters(in: .whitespaces)
                if nt.isEmpty || nt.hasPrefix("#") || nt.hasPrefix("```") || nt.hasPrefix("- ") || nt.hasPrefix("* ") || nt.hasPrefix("• ") || nt.hasPrefix("> ") || isTableRow(nt) || nt == "---" {
                    break
                }
                paraLines.append(nt)
                i += 1
            }
            out.append(.paragraph(id: bump(), text: paraLines.joined(separator: "\n")))
        }
        return out
    }
}
