import AppKit
import SwiftUI

/// Native NSVisualEffectView backdrop that stays frosted even when Agent Hub is not active.
struct FrostedGlassBackground: NSViewRepresentable {
    var material: NSVisualEffectView.Material = .popover
    var blendingMode: NSVisualEffectView.BlendingMode = .behindWindow

    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = material
        view.blendingMode = blendingMode
        view.state = .active
        view.wantsLayer = true
        return view
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.material = material
        nsView.blendingMode = blendingMode
        nsView.state = .active
    }
}

/// Compact non-activating speech bubble anchored beside the floating Singularity Pet.
/// Uses zero `@State` macros (CLT toolchain compatibility); all state comes from `AppModel`.
struct PetBubbleView: View {
    @ObservedObject var model: AppModel
    var onOpenPopover: () -> Void
    var onOpenStudio: () -> Void
    var onOpenCompanion: (() -> Void)? = nil
    var onInsightAction: ((String, String) -> Void)? = nil

    static let bubbleWidth: CGFloat = 336

    var body: some View {
        Group {
            if let item = model.petBubble {
                bubbleBody(for: item)
            }
        }
        .frame(width: Self.bubbleWidth)
        .background(FrostedGlassBackground(material: .popover, blendingMode: .behindWindow))
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(borderColor, lineWidth: 1.0)
        )
        .onHover { hovering in
            model.setPetBubbleHovered(hovering)
        }
    }

    private var borderColor: Color {
        guard let item = model.petBubble else { return Color.primary.opacity(0.12) }
        switch item.kind {
        case .watchdogAlert(_, _, _, let level, _, _, _, _, _, _):
            return level == "red"
                ? Color(red: 0.99, green: 0.42, blue: 0.24).opacity(0.50)
                : Color.orange.opacity(0.45)
        case .runFinished(_, _, _, let succeeded, _):
            return succeeded
                ? Color(red: 0.31, green: 0.70, blue: 0.44).opacity(0.45)
                : Color(red: 0.95, green: 0.36, blue: 0.26).opacity(0.48)
        case .proactiveInsight:
            return Color(red: 0.20, green: 0.68, blue: 0.56).opacity(0.48)
        case .companionReply:
            return Color(red: 0.25, green: 0.58, blue: 0.90).opacity(0.45)
        }
    }

    @ViewBuilder
    private func bubbleBody(for item: PetBubbleItem) -> some View {
        switch item.kind {
        case .watchdogAlert(
            let convId, let title, let projectName, let level,
            let tokens, let reason, let handoffReady, let handoffPrompt,
            _, let extraRedCount
        ):
            watchdogAlertContent(
                convId: convId,
                title: title,
                projectName: projectName,
                isRed: level == "red",
                tokens: tokens,
                reason: reason,
                handoffReady: handoffReady,
                handoffPrompt: handoffPrompt,
                extraRedCount: extraRedCount
            )
        case .runFinished(_, let title, _, let succeeded, let summary):
            runFinishedContent(title: title, succeeded: succeeded, summary: summary)
        case .proactiveInsight(let insightId, let category, let title, let body, _):
            proactiveInsightContent(insightId: insightId, category: category, title: title, body: body)
        case .companionReply(_, let title, let preview, let agentName, let isBackground):
            companionReplyContent(title: title, preview: preview, agentName: agentName, isBackground: isBackground)
        }
    }

    private func watchdogAlertContent(
        convId: String,
        title: String,
        projectName: String,
        isRed: Bool,
        tokens: Int,
        reason: String,
        handoffReady: Bool,
        handoffPrompt: String?,
        extraRedCount: Int
    ) -> some View {
        let tokK = max(0, tokens / 1000)
        let dotColor = isRed ? Color(red: 1.0, green: 0.30, blue: 0.25) : .orange
        let inFlight = model.handoffInFlightIDs.contains(convId)

        return VStack(alignment: .leading, spacing: 7) {
            // Header
            HStack(spacing: 6) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 8, height: 8)
                    .shadow(color: dotColor.opacity(0.65), radius: 4)
                Text("Antigravity \(isRed ? "红灯预警" : "黄灯提醒") · \(tokK)K")
                    .font(.system(size: 12.5, weight: .semibold))
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button {
                    model.dismissPetBubble()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
                .help("仅收起气泡（精灵红环保留）")
            }

            // Subtitle (project · session title)
            let locText = projectName.isEmpty ? title : "\(projectName) · \(title)"
            Text(locText)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .truncationMode(.tail)

            // Reason
            Text(reason)
                .font(.system(size: 12))
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)

            // Action row
            HStack(spacing: 8) {
                Text(handoffReady ? "交接单已备好" : "现场生成交接单")
                    .font(.system(size: 10.5, weight: .semibold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(
                        Capsule()
                            .fill(handoffReady
                                ? Color(red: 0.20, green: 0.68, blue: 0.56).opacity(0.22)
                                : Color.orange.opacity(0.20))
                    )
                    .foregroundStyle(handoffReady
                        ? Color(red: 0.30, green: 0.82, blue: 0.66)
                        : Color.orange)

                Spacer(minLength: 4)

                Menu("静默") {
                    Button("静默 2 小时") {
                        Task { await model.muteWatchdogSession(convId: convId, minutes: 120) }
                    }
                    Button("静默到下个检查点") {
                        Task { await model.muteWatchdogSession(convId: convId, untilCheckpoint: true) }
                    }
                }
                .menuStyle(.borderedButton)
                .controlSize(.small)
                .fixedSize()

                Button {
                    model.launchHandoff(convId: convId, prompt: handoffPrompt)
                } label: {
                    HStack(spacing: 4) {
                        if inFlight {
                            ProgressView().controlSize(.mini).colorInvert()
                        }
                        Text(handoffReady ? "一键交接" : "生成并交接")
                            .font(.system(size: 11.5, weight: .semibold))
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 11)
                    .padding(.vertical, 4.5)
                    .background(
                        Capsule()
                            .fill(
                                LinearGradient(
                                    colors: isRed
                                        ? [Color(red: 0.90, green: 0.28, blue: 0.19), Color(red: 0.98, green: 0.44, blue: 0.24)]
                                        : [Color(red: 0.15, green: 0.54, blue: 0.85), Color(red: 0.25, green: 0.62, blue: 0.96)],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                )
                            )
                    )
                    .opacity(inFlight ? 0.72 : 1.0)
                }
                .buttonStyle(.plain)
                .disabled(inFlight)
            }
            .padding(.top, 2)

            if let toast = model.petBubbleToast, !toast.isEmpty {
                Text(toast)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Color(red: 0.14, green: 0.56, blue: 0.45))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(Color(red: 0.20, green: 0.62, blue: 0.52).opacity(0.14))
                    )
            }

            if extraRedCount > 0 {
                Divider().opacity(0.45)
                Button {
                    model.dismissPetBubble()
                    onOpenPopover()
                } label: {
                    HStack {
                        Text("另有 \(extraRedCount) 个红灯会话已自动合并")
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text("查看 ›")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(.secondary)
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }

    private func runFinishedContent(title: String, succeeded: Bool, summary: String) -> some View {
        let dotColor = succeeded ? Color(red: 0.25, green: 0.72, blue: 0.47) : Color(red: 0.95, green: 0.36, blue: 0.26)
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Circle().fill(dotColor).frame(width: 8, height: 8)
                Text(succeeded ? "CLI 任务已完成" : "CLI 任务失败")
                    .font(.system(size: 12.5, weight: .semibold))
                Spacer()
                Button {
                    model.dismissPetBubble()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
            }
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .lineLimit(1)
                .truncationMode(.tail)
            Text(summary)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .lineLimit(2)
            HStack {
                Spacer()
                Button("关闭") {
                    model.dismissPetBubble()
                }
                .controlSize(.small)
                Button {
                    model.dismissPetBubble()
                    onOpenStudio()
                } label: {
                    Text("打开工作台")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 4.5)
                        .background(Capsule().fill(Color(red: 0.15, green: 0.54, blue: 0.85)))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }

    private func proactiveInsightContent(insightId: String, category: String, title: String, body: String) -> some View {
        let catLabel: String = {
            switch category {
            case "forgotten_thread": return "遗忘线头"
            case "recurring_pitfall": return "重复踩坑"
            case "cost_efficiency": return "成本优化"
            case "cross_agent_link": return "跨工具关联"
            default: return "主动洞察"
            }
        }()
        let tint = Color(red: 0.18, green: 0.66, blue: 0.54)
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Circle().fill(tint).frame(width: 8, height: 8)
                Text(catLabel)
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(tint)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 1.5)
                    .background(Capsule().fill(tint.opacity(0.16)))
                Spacer()
                Button {
                    model.dismissPetBubble()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
            }
            Text(title)
                .font(.system(size: 12.5, weight: .semibold))
                .lineLimit(1)
            Text(body)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Button("👍") {
                    onInsightAction?(insightId, "helpful")
                    model.dismissPetBubble()
                }
                .buttonStyle(.plain)
                Button("少推") {
                    onInsightAction?(insightId, "less_like_this")
                    model.dismissPetBubble()
                }
                .buttonStyle(.borderless)
                .font(.system(size: 10.5))
                .foregroundStyle(.secondary)
                Spacer()
                Button {
                    onInsightAction?(insightId, "dispatch")
                    model.dismissPetBubble()
                    onOpenCompanion?()
                } label: {
                    Text("交给后台跑")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 4.5)
                        .background(Capsule().fill(tint))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }

    private func companionReplyContent(title: String, preview: String, agentName: String, isBackground: Bool) -> some View {
        let tint = Color(red: 0.22, green: 0.56, blue: 0.88)
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Circle().fill(tint).frame(width: 8, height: 8)
                Text(isBackground ? "后台慢跑已完成" : "精灵回复")
                    .font(.system(size: 12.5, weight: .semibold))
                if !agentName.isEmpty {
                    Text("· \(agentName)")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button {
                    model.dismissPetBubble()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
            }
            Text(preview.isEmpty ? title : preview)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                Spacer()
                Button("忽略") { model.dismissPetBubble() }
                    .controlSize(.small)
                Button {
                    model.dismissPetBubble()
                    onOpenCompanion?()
                } label: {
                    Text("展开对话")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 4.5)
                        .background(Capsule().fill(tint))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
    }
}
