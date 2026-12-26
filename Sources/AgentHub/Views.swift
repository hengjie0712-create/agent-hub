import AppKit
import SwiftUI
import AgentHubCore

enum HubTab: String, CaseIterable, Identifiable {
    case overview = "总览"
    case sessions = "会话"
    case usage = "用量"
    var id: String { rawValue }
}

private enum QuotaPalette {
    static func barColor(usedPercent: Double) -> Color {
        if usedPercent < 65 {
            return Color(red: 0.08, green: 0.72, blue: 0.65)
        } else if usedPercent < 85 {
            return .orange
        } else {
            return .red
        }
    }

    static func remainingColor(remainingPercent: Double) -> Color {
        barColor(usedPercent: 100 - remainingPercent)
    }

    static let coreAccent = Color(red: 0.04, green: 0.60, blue: 0.80)
    static let officialBadge = Color(red: 0.08, green: 0.72, blue: 0.65)
    static let planBadge = Color(red: 0.44, green: 0.46, blue: 0.90)
}

struct RootView: View {
    @ObservedObject var model: AppModel
    var close: () -> Void = {}
    var openStudio: (() -> Void)? = nil

    static let panelSize = NSSize(width: 440, height: 660)
    private static let recentSessionLimit = 8
    private static let recentRunLimit = 4

    var body: some View {
        VStack(spacing: 0) {
            header
            if model.tab == .sessions { searchField }
            Divider()
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            Divider()
            footer
        }
        .frame(width: Self.panelSize.width, height: Self.panelSize.height)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    // MARK: Header, search, footer

    private var header: some View {
        HStack(spacing: 8) {
            Picker("视图", selection: $model.tab) {
                ForEach(HubTab.allCases) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            .frame(width: 210)
            .labelsHidden()

            Spacer()

            if let openStudio {
                Button {
                    openStudio()
                } label: {
                    Image(systemName: "macwindow")
                }
                .buttonStyle(.borderless)
                .help("打开工作台窗口 (⌘O)")
            }

            Button {
                Task { await model.refreshAll(force: true) }
            } label: {
                if model.isRefreshing {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "arrow.clockwise")
                }
            }
            .buttonStyle(.borderless)
            .help("刷新全部状态 (⌘R)")

            Button {
                close()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.borderless)
            .help("关闭 (Esc / ⌘W)")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
    }

    private var searchField: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
            TextField("搜索会话标题、项目或应用", text: $model.query)
                .textFieldStyle(.plain)
                .font(.system(size: 12))
            if !model.query.isEmpty {
                Button {
                    model.query = ""
                } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .controlBackgroundColor)))
        .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.secondary.opacity(0.25)))
        .padding(.horizontal, 12)
        .padding(.bottom, 8)
    }

    private var footer: some View {
        HStack(spacing: 6) {
            if let notice = model.notice {
                Text(notice).lineLimit(1)
            } else if let date = model.lastRefreshed {
                Text("更新于\(RelativeTime.string(from: date))")
            } else {
                Text(model.isRefreshing ? "读取中…" : " ")
            }
            Spacer()
            Text(model.hotKeyRegistered ? "⌥Space 呼出 · Esc / ⌘W 关闭" : "Esc / ⌘W 关闭")
        }
        .font(.system(size: 10))
        .foregroundStyle(.secondary)
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
    }

    // MARK: Content

    @ViewBuilder private var content: some View {
        switch model.tab {
        case .overview:
            ScrollView {
                VStack(alignment: .leading, spacing: 11) {
                    // Tier 1: Antigravity Command Core Banner
                    if let core = model.antigravityState {
                        CommandCoreBanner(
                            model: model,
                            state: core,
                            hub: model.hubAgent(for: .antigravity),
                            onOpenStudio: openStudio
                        )
                    }

                    // Tier 2: Active Fleet (2-column grid, Working first)
                    HStack(spacing: 6) {
                        Text("主力舰队").sectionTitle()
                        Text("\(model.activeFleetAgents.count)")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(Color.primary.opacity(0.07)))
                        Spacer()
                        if model.hubConnected {
                            Text("CLI 就绪 \(model.readyExternalCount)")
                                .font(.system(size: 9.5, weight: .medium))
                                .foregroundStyle(QuotaPalette.officialBadge)
                        }
                        if model.cooldownCount > 0 {
                            PillBadge(text: "冷却 \(model.cooldownCount)", color: .red)
                        }
                    }

                    if model.activeFleetAgents.isEmpty {
                        EmptyHint(text: "主力舰队为空，可在下方生态抽屉唤醒已安装 Agent")
                    } else {
                        LazyVGrid(columns: [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)], spacing: 8) {
                            ForEach(model.activeFleetAgents) { state in
                                FleetAgentCard(
                                    model: model,
                                    state: state,
                                    hub: model.hubAgent(for: state.id)
                                )
                            }
                        }
                    }

                    // Recent Hub Orchestration Runs
                    if !model.recentRuns.isEmpty {
                        HStack {
                            Text("调度任务").sectionTitle()
                            Spacer()
                            if let openStudio {
                                Button("指挥舱检视") { openStudio() }
                                    .buttonStyle(.borderless)
                                    .font(.system(size: 10))
                            }
                        }
                        VStack(spacing: 5) {
                            ForEach(model.recentRuns.prefix(Self.recentRunLimit)) { run in
                                RunRow(
                                    run: run,
                                    model: model,
                                    onOpenStudio: openStudio ?? {}
                                )
                            }
                        }
                    }

                    // Tier 3: Collapsible Dormant / Uninstalled Ecosystem Drawer
                    if !model.ecosystemAgents.isEmpty {
                        ecosystemDrawer
                    }

                    // Recent clickable sessions
                    HStack {
                        Text("最近会话").sectionTitle()
                        Spacer()
                        if model.sessions.count > Self.recentSessionLimit {
                            Button("查看全部 \(model.sessions.count) 条") { model.tab = .sessions }
                                .buttonStyle(.borderless)
                                .font(.system(size: 10))
                        }
                    }

                    if model.sessions.isEmpty {
                        EmptyHint(text: hintForNoSessions)
                    } else {
                        VStack(spacing: 0) {
                            ForEach(model.sessions.prefix(Self.recentSessionLimit)) { sessionRow($0) }
                        }
                    }
                }
                .padding(12)
            }
        case .sessions:
            ScrollView {
                if filteredSessions.isEmpty {
                    EmptyHint(text: hintForNoSessions)
                } else {
                    VStack(spacing: 0) {
                        ForEach(filteredSessions) { sessionRow($0) }
                    }
                    .padding(.vertical, 4)
                }
            }
        case .usage:
            ScrollView {
                UsageListView(model: model).padding(12)
            }
        }
    }

    private var ecosystemDrawer: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                model.ecosystemExpanded.toggle()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: model.ecosystemExpanded ? "chevron.down" : "chevron.right")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(.secondary)
                    Text("休眠 / 未安装生态").sectionTitle()
                    Text("\(model.ecosystemAgents.count)")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.primary.opacity(0.06)))
                    Spacer()
                    Text(model.ecosystemExpanded ? "收起" : "展开")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                }
                .padding(.vertical, 3)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if model.ecosystemExpanded {
                VStack(spacing: 5) {
                    ForEach(model.ecosystemAgents) { state in
                        EcosystemRow(
                            model: model,
                            state: state,
                            hub: model.hubAgent(for: state.id)
                        )
                    }
                }
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.025)))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.secondary.opacity(0.14), lineWidth: 0.75))
    }

    private func sessionRow(_ session: AgentSession) -> some View {
        SessionRow(session: session, agentName: model.name(of: session.agent), icon: model.icon(for: session.agent)) {
            model.open(session)
        }
    }

    private var filteredSessions: [AgentSession] {
        let keyword = model.query.trimmingCharacters(in: .whitespaces)
        guard !keyword.isEmpty else { return model.sessions }
        return model.sessions.filter {
            $0.title.localizedCaseInsensitiveContains(keyword)
                || ($0.project ?? "").localizedCaseInsensitiveContains(keyword)
                || model.name(of: $0.agent).localizedCaseInsensitiveContains(keyword)
        }
    }

    private var hintForNoSessions: String {
        if !model.query.isEmpty { return "没有匹配「\(model.query)」的会话" }
        if model.isRefreshing { return "读取中…" }
        return "还没有读到任何会话。各应用要在本机用过一次之后才会留下记录"
    }
}

// MARK: - Tier 1: Antigravity Command Core Banner

struct CommandCoreBanner: View {
    @ObservedObject var model: AppModel
    let state: AppModel.AgentState
    let hub: HubAgentDTO?
    let onOpenStudio: (() -> Void)?

    private var remaining: Double? { model.lowestRemainingQuota(for: .antigravity) }
    private var quotaLabel: String {
        if let label = hub?.quota?.sourceLabel, !label.isEmpty { return label }
        return "官方实时"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 9) {
                Button {
                    model.activate(.antigravity)
                } label: {
                    AgentIcon(icon: state.icon, agent: .antigravity, size: 30)
                }
                .buttonStyle(.plain)
                .help("切换到 Antigravity")

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text("Antigravity")
                            .font(.system(size: 13, weight: .semibold))
                        PillBadge(
                            text: model.hubConnected ? "主控在线" : (state.running ? "桌面运行" : "待连接"),
                            color: model.hubConnected ? QuotaPalette.coreAccent : (state.running ? .green : .secondary)
                        )
                        if model.activeRunsCount > 0 {
                            PillBadge(text: "⚡\(model.activeRunsCount) 执行中", color: .orange)
                        }
                    }
                    HStack(spacing: 6) {
                        Text("Command Core")
                            .font(.system(size: 9.5, weight: .medium))
                            .foregroundStyle(.secondary)
                        if let q = remaining {
                            Text("·")
                                .foregroundStyle(.tertiary)
                            Text("最低剩 \(NumberFormatting.percent(q))")
                                .font(.system(size: 9.5, weight: .semibold))
                                .foregroundStyle(QuotaPalette.remainingColor(remainingPercent: q))
                                .monospacedDigit()
                            MicroTag(text: quotaLabel == "官方实时" ? "官方" : quotaLabel, color: QuotaPalette.officialBadge)
                        }
                    }
                }

                Spacer(minLength: 4)

                if let onOpenStudio {
                    Button {
                        onOpenStudio()
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "square.grid.2x2")
                                .font(.system(size: 9.5))
                            Text("指挥舱")
                                .font(.system(size: 10.5, weight: .semibold))
                        }
                        .padding(.horizontal, 9)
                        .padding(.vertical, 5)
                        .background(RoundedRectangle(cornerRadius: 6).fill(QuotaPalette.coreAccent.opacity(0.16)))
                        .foregroundStyle(QuotaPalette.coreAccent)
                    }
                    .buttonStyle(.plain)
                    .help("打开双栏指挥舱窗口 (⌘O)")
                }
            }

            if let q = remaining {
                Bar(
                    fraction: max(0, min(1, q / 100.0)),
                    color: QuotaPalette.remainingColor(remainingPercent: q)
                )
            }

            if let alert = model.watchdogTopAlert, alert.alert_level == "red" || (alert.alert_level == "yellow" && model.watchdogNotifyYellow) {
                let isRed = alert.alert_level == "red"
                let tint: Color = isRed ? .red : .orange
                let tokK = Int((alert.context_tokens ?? 0) / 1000)
                HStack(spacing: 6) {
                    Circle().fill(tint).frame(width: 7, height: 7)
                    Text("\(isRed ? "红灯" : "黄灯") \(tokK)K · \((alert.project_name ?? "").isEmpty ? "" : "\(alert.project_name!)/")\(alert.title ?? "")")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(tint)
                        .lineLimit(1)
                    Spacer(minLength: 2)
                    Button("一键交接") {
                        model.launchHandoff(convId: alert.conversation_id, prompt: alert.handoff_prompt)
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(tint))
                    if let onOpenStudio {
                        Button("查看") { onOpenStudio() }
                            .buttonStyle(.plain)
                            .font(.system(size: 9.5, weight: .medium))
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.horizontal, 7)
                .padding(.vertical, 5)
                .background(RoundedRectangle(cornerRadius: 7).fill(tint.opacity(0.11)))
                .overlay(RoundedRectangle(cornerRadius: 7).stroke(tint.opacity(0.32), lineWidth: 0.75))
            }
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 10)
                .fill(QuotaPalette.coreAccent.opacity(0.065))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(QuotaPalette.coreAccent.opacity(0.28), lineWidth: 1)
        )
    }
}

// MARK: - Tier 2: Active Fleet 2-Column Card

struct FleetAgentCard: View {
    @ObservedObject var model: AppModel
    let state: AppModel.AgentState
    let hub: HubAgentDTO?

    private var activeRunCount: Int { hub?.activeRunCount ?? 0 }
    private var cooldownActive: Bool { hub?.budget?.cooldown_active == true }
    private var cliAvailable: Bool { hub?.cli?.available == true }
    private var cliNeedsSetup: Bool { hub?.cli?.needsSetup == true }

    private var borderColor: Color {
        if activeRunCount > 0 { return Color.orange.opacity(0.65) }
        if cooldownActive { return Color.red.opacity(0.55) }
        if cliAvailable && !cliNeedsSetup { return QuotaPalette.officialBadge.opacity(0.28) }
        return Color.secondary.opacity(0.14)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            // Top row: icon + name + GUI dot + subtle hibernate trigger
            HStack(spacing: 6) {
                Button {
                    model.activate(state.id)
                } label: {
                    HStack(spacing: 6) {
                        AgentIcon(icon: state.icon, agent: state.id, size: 22)
                        Text(model.shortName(of: state.id))
                            .font(.system(size: 11.5, weight: .semibold))
                            .lineLimit(1)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(state.installed ? "切换到 \(state.descriptor.name)" : state.descriptor.name)

                Spacer(minLength: 2)

                Circle()
                    .fill(state.running ? Color.green : Color.secondary.opacity(0.24))
                    .frame(width: 5.5, height: 5.5)
                    .help(state.running ? "桌面应用运行中" : "桌面应用未启动")

                if model.hubConnected {
                    Button {
                        Task { await model.setDormant(agentId: state.id.rawValue, dormant: true) }
                    } label: {
                        Image(systemName: "moon.zzz")
                            .font(.system(size: 9))
                            .foregroundStyle(.tertiary)
                    }
                    .buttonStyle(.plain)
                    .help("移至休眠生态")
                }
            }

            // Status pill row (+ clear cooldown action when cooling down)
            HStack(spacing: 4) {
                statusPill
                if cooldownActive {
                    Button {
                        Task { await model.clearCooldown(agentId: state.id.rawValue) }
                    } label: {
                        Text("解除")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(.red)
                    }
                    .buttonStyle(.plain)
                    .help(hub?.budget?.cooldown_reason ?? "解除冷却")
                }
                Spacer(minLength: 0)
            }

            // Inline Model + Effort Menu
            modelControl

            // Compact Quota Remaining bar with micro source tag
            quotaStrip
        }
        .padding(9)
        .frame(maxWidth: .infinity, minHeight: 112, alignment: .topLeading)
        .background(RoundedRectangle(cornerRadius: 9).fill(Color.primary.opacity(0.04)))
        .overlay(
            RoundedRectangle(cornerRadius: 9)
                .stroke(borderColor, lineWidth: 1)
        )
    }

    @ViewBuilder private var statusPill: some View {
        if activeRunCount > 0 {
            PillBadge(text: "执行中 · \(activeRunCount)", color: .orange)
        } else if cooldownActive {
            PillBadge(text: "冷却中", color: .red)
        } else if cliNeedsSetup {
            PillBadge(text: "未配置", color: .orange)
        } else if cliAvailable {
            PillBadge(text: "CLI 就绪", color: QuotaPalette.officialBadge)
        } else if state.running {
            PillBadge(text: "桌面运行", color: .green)
        } else {
            PillBadge(text: "未启动", color: .secondary)
        }
    }

    @ViewBuilder private var quotaStrip: some View {
        let q = model.quotaSummary(for: state.id)
        let rem = q?.remainingPercent.map { max(0, min(100, $0)) } ?? model.lowestRemainingQuota(for: state.id)
        let src = q?.source ?? (rem != nil ? "official" : "none")
        let microText: String = {
            switch src {
            case "official": return "官方"
            case "calibrated": return "已校准"
            case "observed_limit": return "触限"
            case "custom": return "自定义"
            case "estimated", "plan_budget": return "估算"
            default: return ""
            }
        }()
        let microColor: Color = {
            switch src {
            case "official": return QuotaPalette.officialBadge
            case "calibrated": return QuotaPalette.coreAccent
            case "observed_limit": return .red
            default: return QuotaPalette.planBadge
            }
        }()
        let helpTip = q?.summary ?? q?.basisNote ?? "额度状态"

        if let rem {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 4) {
                    Text("剩 \(NumberFormatting.percent(rem))")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(QuotaPalette.remainingColor(remainingPercent: rem))
                        .monospacedDigit()
                    if !microText.isEmpty {
                        if let presets = q?.presets, !presets.isEmpty, src != "official" {
                            Menu {
                                Section("套餐额度预设") {
                                    ForEach(presets) { preset in
                                        Button {
                                            Task { await model.setQuotaPreset(agentId: state.id.rawValue, presetId: preset.id) }
                                        } label: {
                                            Text(preset.id == q?.presetId ? "✓ \(preset.label)" : preset.label)
                                        }
                                    }
                                }
                            } label: {
                                MicroTag(text: "\(microText) ▾", color: microColor)
                            }
                            .menuStyle(.borderlessButton)
                            .menuIndicator(.hidden)
                            .fixedSize()
                            .help("切换 \(model.shortName(of: state.id)) 套餐额度预设")
                        } else {
                            MicroTag(text: microText, color: microColor)
                        }
                    }
                    Spacer(minLength: 0)
                }
                Bar(fraction: rem / 100.0, color: QuotaPalette.remainingColor(remainingPercent: rem))
            }
            .help(helpTip)
        } else {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 4) {
                    Text(model.hubConnected ? "未接入配额" : "连接中…")
                        .font(.system(size: 9.5))
                        .foregroundStyle(.tertiary)
                    Spacer(minLength: 0)
                }
                Bar(fraction: 0, color: Color.secondary.opacity(0.2))
                    .opacity(0.45)
            }
        }
    }

    @ViewBuilder private var modelControl: some View {
        let options = hub?.models?.options ?? []
        let currentModel = hub?.models?.currentModel ?? ""
        let currentEffort = hub?.models?.currentEffort ?? ""
        let supportsAdvisor = hub?.models?.supportsAdvisor ?? false
        let currentAdvisor = hub?.models?.currentAdvisor ?? ""
        let defaultAdvisor = hub?.models?.defaultAdvisor ?? ""
        let advisorOptions = hub?.models?.advisorOptions ?? options
        let isSaving = model.modelSavingAgent == state.id.rawValue
        let labelText = compactModelLabel(
            currentModel: currentModel,
            currentEffort: currentEffort,
            supportsAdvisor: supportsAdvisor,
            currentAdvisor: currentAdvisor,
            defaultAdvisor: defaultAdvisor
        )

        if options.isEmpty {
            Text(labelText.isEmpty ? (model.hubConnected ? "默认模型" : "—") : labelText)
                .font(.system(size: 9.5))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .padding(.vertical, 2.5)
        } else {
            HStack(spacing: 4) {
                Menu {
                    if supportsAdvisor {
                        let effAdv = currentAdvisor.isEmpty ? defaultAdvisor : currentAdvisor
                        let advLbl = effAdv == "off" ? "已关闭" : (effAdv.isEmpty ? "默认" : shortAdvisorName(effAdv))
                        let isDsM4 = (currentModel == "minimax/DeepSeek-Flash" && effAdv == "minimax/MiniMax-M4")
                        Section("顾问模式 (规划模型)") {
                            Button {
                                Task {
                                    await model.setAgentModel(
                                        agentId: state.id.rawValue,
                                        model: "minimax/DeepSeek-Flash",
                                        effort: "xhigh",
                                        advisor: "minimax/MiniMax-M4"
                                    )
                                }
                            } label: {
                                Text(isDsM4 ? "✓ DS 执行 + M4 规划" : "✦ DS 执行 + M4 规划")
                            }
                            Menu("规划顾问: \(advLbl)") {
                                Button {
                                    Task { await model.setAgentModel(agentId: state.id.rawValue, model: nil, effort: nil, advisor: "") }
                                } label: {
                                    Text(currentAdvisor.isEmpty ? "✓ 跟随 CLI 默认" : "跟随 CLI 默认")
                                }
                                Button {
                                    Task { await model.setAgentModel(agentId: state.id.rawValue, model: nil, effort: nil, advisor: "off") }
                                } label: {
                                    Text(currentAdvisor == "off" ? "✓ 关闭顾问模式" : "关闭顾问模式")
                                }
                                Divider()
                                ForEach(advisorOptions) { aopt in
                                    Button {
                                        Task { await model.setAgentModel(agentId: state.id.rawValue, model: nil, effort: nil, advisor: aopt.id) }
                                    } label: {
                                        Text(currentAdvisor == aopt.id ? "✓ \(aopt.label)" : aopt.label)
                                    }
                                }
                            }
                        }
                        Divider()
                    }
                    if let activeOption = options.first(where: { $0.id == currentModel }),
                       let efforts = activeOption.efforts, !efforts.isEmpty {
                        Section("推理强度 (\(activeOption.label))") {
                            ForEach(efforts, id: \.self) { eff in
                                Button {
                                    Task { await model.setAgentModel(agentId: state.id.rawValue, model: activeOption.id, effort: eff) }
                                } label: {
                                    Text(eff == currentEffort ? "✓ \(eff)" : eff)
                                }
                            }
                        }
                        Divider()
                    }

                    ForEach(options) { opt in
                        let efforts = opt.efforts ?? []
                        if efforts.isEmpty {
                            Button {
                                Task { await model.setAgentModel(agentId: state.id.rawValue, model: opt.id, effort: nil) }
                            } label: {
                                Text(opt.id == currentModel ? "✓ \(opt.label)" : opt.label)
                            }
                        } else {
                            Menu(opt.id == currentModel ? "● \(opt.label)" : opt.label) {
                                ForEach(efforts, id: \.self) { eff in
                                    Button {
                                        Task { await model.setAgentModel(agentId: state.id.rawValue, model: opt.id, effort: eff) }
                                    } label: {
                                        let selected = (opt.id == currentModel && eff == currentEffort)
                                        Text(selected ? "✓ \(eff)" : eff)
                                    }
                                }
                            }
                        }
                    }
                } label: {
                    Text(isSaving ? "切换中…" : (labelText.isEmpty ? "默认模型" : labelText))
                        .font(.system(size: 9.5, weight: .medium))
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .disabled(isSaving)
                Spacer(minLength: 0)
                Image(systemName: "chevron.up.chevron.down")
                    .font(.system(size: 7.5, weight: .medium))
                    .foregroundStyle(.secondary)
                    .allowsHitTesting(false)
            }
            .padding(.horizontal, 6)
            .padding(.vertical, 3)
            .frame(maxWidth: .infinity)
            .background(RoundedRectangle(cornerRadius: 5).fill(Color(nsColor: .controlBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 5).stroke(Color.secondary.opacity(0.24), lineWidth: 0.75))
            .help("切换 \(model.shortName(of: state.id)) 默认模型与推理强度")
        }
    }

    private func shortAdvisorName(_ raw: String) -> String {
        let tail = raw.split(separator: "/").last.map(String.init) ?? raw
        return tail.replacingOccurrences(of: "MiniMax-", with: "")
    }

    private func compactModelLabel(
        currentModel: String,
        currentEffort: String,
        supportsAdvisor: Bool = false,
        currentAdvisor: String = "",
        defaultAdvisor: String = ""
    ) -> String {
        let base = currentModel.trimmingCharacters(in: .whitespaces)
        guard !base.isEmpty else { return "" }
        let stripped = base
            .split(separator: "/").last.map(String.init) ?? base
        let shortened = stripped
            .replacingOccurrences(of: "-individual-coding-plan", with: "")
            .replacingOccurrences(of: "kimi-", with: "Kimi ")
        var text = (currentEffort.isEmpty || currentEffort == "default") ? shortened : "\(shortened) · \(currentEffort)"
        if supportsAdvisor {
            let effAdv = currentAdvisor.isEmpty ? defaultAdvisor : currentAdvisor
            if !effAdv.isEmpty && effAdv != "off" {
                text += " + 顾问 \(shortAdvisorName(effAdv))"
            }
        }
        return text
    }
}

// MARK: - Tier 3: Dormant / Uninstalled Ecosystem Row

struct EcosystemRow: View {
    @ObservedObject var model: AppModel
    let state: AppModel.AgentState
    let hub: HubAgentDTO?

    private var installed: Bool { model.isInstalledForFleet(state) }
    private var installHint: String {
        let hint = hub?.installHint?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !hint.isEmpty { return hint }
        switch state.id {
        case .claude: return "npm install -g @anthropic-ai/claude-code"
        default: return ""
        }
    }

    var body: some View {
        HStack(spacing: 8) {
            AgentIcon(icon: state.icon, agent: state.id, size: 18)
                .opacity(installed ? 0.85 : 0.45)

            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 5) {
                    Text(model.shortName(of: state.id))
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(installed ? .primary : .secondary)
                    PillBadge(
                        text: installed ? "按需休眠" : "未安装",
                        color: installed ? .secondary : Color.secondary.opacity(0.75)
                    )
                }
                if !installed && !installHint.isEmpty {
                    Text(installHint)
                        .font(.system(size: 9, design: .monospaced))
                        .foregroundStyle(.tertiary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }

            Spacer(minLength: 4)

            if installed {
                if model.hubConnected {
                    Button("唤醒") {
                        Task { await model.setDormant(agentId: state.id.rawValue, dormant: false) }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .help("唤醒至主力舰队")
                } else {
                    Button("打开") { model.activate(state.id) }
                        .buttonStyle(.bordered)
                        .controlSize(.mini)
                }
            } else if !installHint.isEmpty {
                Button("复制命令") {
                    model.copyText(installHint, notice: "已复制 \(model.shortName(of: state.id)) 安装命令")
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .help(installHint)
            }
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 5)
        .background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.03)))
    }
}

// MARK: - Shared Badges & Rows

struct PillBadge: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(.system(size: 9.2, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 5.5)
            .padding(.vertical, 2)
            .background(Capsule().fill(color.opacity(0.14)))
            .lineLimit(1)
    }
}

struct MicroTag: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(.system(size: 8.2, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 3.8)
            .padding(.vertical, 1)
            .background(RoundedRectangle(cornerRadius: 3).fill(color.opacity(0.14)))
            .lineLimit(1)
    }
}

struct AgentIcon: View {
    let icon: NSImage?
    let agent: AgentID
    let size: CGFloat

    var body: some View {
        Group {
            if let icon {
                Image(nsImage: icon).resizable().aspectRatio(contentMode: .fit)
            } else {
                ZStack {
                    RoundedRectangle(cornerRadius: size * 0.22).fill(Color.accentColor.opacity(0.22))
                    Text(String(agent.rawValue.prefix(1)).uppercased())
                        .font(.system(size: size * 0.5, weight: .semibold))
                }
            }
        }
        .frame(width: size, height: size)
    }
}

struct RunRow: View {
    let run: HubRunDTO
    @ObservedObject var model: AppModel
    let onOpenStudio: () -> Void

    private var statusColor: Color {
        switch run.status {
        case "running", "queued": return .orange
        case "succeeded": return QuotaPalette.officialBadge
        case "failed": return .red
        default: return .secondary
        }
    }

    private var statusLabel: String {
        switch run.status {
        case "queued": return "排队"
        case "running": return "运行中"
        case "succeeded": return "完成"
        case "failed": return "失败"
        case "cancelled": return "已取消"
        default: return run.status
        }
    }

    var body: some View {
        HStack(spacing: 8) {
            Button(action: onOpenStudio) {
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(displayTitle)
                            .font(.system(size: 11.5, weight: .medium))
                            .lineLimit(1)
                        HStack(spacing: 4) {
                            if let agents = run.agents, !agents.isEmpty {
                                Text(agents.map { model.shortName(for: $0) }.joined(separator: " · "))
                                    .lineLimit(1)
                            }
                            if let sum = run.step_summary, let total = sum.total, total > 0 {
                                Text("· \((sum.succeeded ?? 0) + (sum.failed ?? 0))/\(total)")
                                    .monospacedDigit()
                            }
                        }
                        .font(.system(size: 9.5))
                        .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 4)
                    PillBadge(text: statusLabel, color: statusColor)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("在指挥舱中查看详情")

            if run.isActive {
                Button {
                    Task { await model.cancelRun(runId: run.id) }
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 13))
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .help("取消此任务")
            }
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color.primary.opacity(0.04)))
    }

    private var displayTitle: String {
        if let t = run.title?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty {
            return t
        }
        if let p = run.prompt?.trimmingCharacters(in: .whitespacesAndNewlines), !p.isEmpty {
            return String(p.prefix(40))
        }
        return run.kind ?? run.id
    }
}

struct SessionRow: View {
    let session: AgentSession
    let agentName: String
    let icon: NSImage?
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                AgentIcon(icon: icon, agent: session.agent, size: 22)
                VStack(alignment: .leading, spacing: 2) {
                    Text(cleanedTitle)
                        .font(.system(size: 12))
                        .lineLimit(1)
                    HStack(spacing: 4) {
                        Text(agentName)
                        if let project = session.project {
                            Text("·")
                            Text(project)
                        }
                    }
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                }
                Spacer(minLength: 8)
                if session.isActive {
                    HStack(spacing: 3) {
                        Circle().fill(Color.orange).frame(width: 6, height: 6)
                        Text("运行中")
                    }
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.orange)
                } else if session.openURL == nil {
                    Image(systemName: "arrow.up.forward.app")
                        .font(.system(size: 9))
                        .foregroundStyle(.tertiary)
                }
                Text(RelativeTime.string(from: session.updatedAt))
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
                    .frame(width: 78, alignment: .trailing)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(session.openURL == nil ? "该应用不支持直达单条会话，只会切换到应用" : "在 \(agentName) 中打开这条会话")
    }

    private var cleanedTitle: String {
        session.title
            .replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

// MARK: - Usage Tab

struct UsageListView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Picker("时段", selection: Binding(get: { model.usagePeriod }, set: { model.selectUsagePeriod($0) })) {
                ForEach(UsagePeriod.allCases) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()

            ForEach(model.installedAgents) { state in
                UsageCard(
                    state: state,
                    report: model.usage[state.id],
                    quotaWindows: model.quotaWindows(for: state.id),
                    period: model.usagePeriod,
                    loading: model.isRefreshing
                )
            }

            Text("总量包含缓存命中的 token；实时配额来自本地守护服务与本机记录。")
                .font(.system(size: 10))
                .foregroundStyle(.tertiary)
                .padding(.top, 2)
        }
    }
}

/// One app's usage over the selected period, merged with live daemon quota windows when available.
struct UsageCard: View {
    let state: AppModel.AgentState
    let report: UsageReport?
    let quotaWindows: [DisplayQuotaWindow]
    let period: UsagePeriod
    let loading: Bool

    private var totals: TokenTotals { report?.totals(for: period) ?? TokenTotals() }
    private var hasPeriodActivity: Bool {
        totals.calls > 0 || totals.credits > 0 || totals.total > 0
    }
    private var isAvailable: Bool {
        (report?.isAvailable ?? false) || !quotaWindows.isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                AgentIcon(icon: state.icon, agent: state.id, size: 20)
                Text(state.descriptor.name)
                    .font(.system(size: 12, weight: .medium))
                if let notes = report?.notes, !notes.isEmpty {
                    Image(systemName: "info.circle")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                        .help(notes.joined(separator: "\n"))
                }
                Spacer()
                Text(headline)
                    .font(.system(size: 12, weight: .semibold))
                    .monospacedDigit()
            }

            if isAvailable {
                if hasPeriodActivity {
                    if totals.total > 0 {
                        Text(breakdown)
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                            .lineLimit(2)
                    }
                    Text(footnote)
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                        .monospacedDigit()
                } else if let report, report.isAvailable {
                    Text("\(period.rawValue)没有调用 · 上次使用 \(lastUsed)")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                    Text("累计 \(NumberFormatting.grouped(report.all.calls)) 次调用 · 总 \(NumberFormatting.tokens(report.all.total)) tokens")
                        .font(.system(size: 10))
                        .foregroundStyle(.tertiary)
                        .monospacedDigit()
                }
                ForEach(quotaWindows) { window in
                    quota(window)
                }
            } else {
                Text(unavailableText)
                    .font(.system(size: 11))
                    .foregroundStyle(.tertiary)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.05)))
    }

    private var headline: String {
        if totals.total > 0 {
            return "总 \(NumberFormatting.tokens(totals.total)) tokens"
        }
        if totals.credits > 0 {
            return "积分 \(NumberFormatting.credits(totals.credits))"
        }
        if totals.calls > 0 {
            return "\(NumberFormatting.grouped(totals.calls)) 次"
        }
        return "—"
    }

    private var breakdown: String {
        var parts: [String] = []
        if totals.input > 0 { parts.append("输入 \(NumberFormatting.tokens(totals.input))") }
        if totals.cached > 0 {
            var text = "缓存命中 \(NumberFormatting.tokens(totals.cached))"
            if let rate = totals.cacheHitRate { text += " (\(NumberFormatting.percentPrecise(rate * 100)))" }
            parts.append(text)
        }
        if totals.cacheWrite > 0 { parts.append("写缓存 \(NumberFormatting.tokens(totals.cacheWrite))") }
        if totals.output > 0 { parts.append("输出 \(NumberFormatting.tokens(totals.output))") }
        if totals.reasoning > 0 { parts.append("推理 \(NumberFormatting.tokens(totals.reasoning))") }
        if totals.unspecified > 0 { parts.append("未拆分 \(NumberFormatting.tokens(totals.unspecified))") }
        return parts.isEmpty ? "—" : parts.joined(separator: " · ")
    }

    private var footnote: String {
        var parts: [String] = []
        if totals.calls > 0 { parts.append("\(NumberFormatting.grouped(totals.calls)) 次调用") }
        if totals.credits > 0 { parts.append("积分 \(NumberFormatting.credits(totals.credits))") }
        if totals.costUSD > 0 { parts.append(NumberFormatting.dollars(totals.costUSD)) }
        parts.append("上次使用 \(lastUsed)")
        return parts.joined(separator: " · ")
    }

    private var lastUsed: String {
        report?.lastUsed.map { RelativeTime.string(from: $0) } ?? "—"
    }

    private var unavailableText: String {
        if state.loadFailed { return "读取失败：这个应用可能还没有在本机启动过" }
        if loading { return "读取中…" }
        return "本机没有留下用量记录"
    }

    private func quota(_ window: DisplayQuotaWindow) -> some View {
        HStack(spacing: 6) {
            Text(window.label)
                .frame(width: 122, alignment: .leading)
                .lineLimit(1)
            Bar(fraction: min(window.usedPercent, 100) / 100, color: QuotaPalette.barColor(usedPercent: window.usedPercent))
            Text("已用 \(NumberFormatting.percent(window.usedPercent)) · \(window.resetText)")
                .frame(minWidth: 162, alignment: .trailing)
                .fixedSize(horizontal: true, vertical: false)
                .lineLimit(1)
        }
        .font(.system(size: 10))
        .foregroundStyle(.secondary)
        .monospacedDigit()
        .padding(.top, 2)
    }
}

/// Thin horizontal meter.
struct Bar: View {
    let fraction: Double
    let color: Color

    var body: some View {
        GeometryReader { proxy in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.secondary.opacity(0.18))
                if fraction > 0 {
                    Capsule().fill(color).frame(width: max(4, proxy.size.width * max(0, min(1, fraction))))
                }
            }
        }
        .frame(height: 5)
    }
}

struct EmptyHint: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.system(size: 11))
            .foregroundStyle(.tertiary)
            .frame(maxWidth: .infinity)
            .padding(.vertical, 16)
    }
}

private extension Text {
    func sectionTitle() -> some View {
        font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)
    }
}
