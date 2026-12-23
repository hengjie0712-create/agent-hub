import Foundation

/// The agent apps Agent Hub knows about, and which adapter reads each one.
public enum AgentCatalog {
    public static let all: [AgentID: AgentDescriptor] = Dictionary(
        uniqueKeysWithValues: AgentID.allCases.map { ($0, provider(for: $0, home: URL(fileURLWithPath: "/")).descriptor) }
    )

    public static func provider(for id: AgentID, home: URL = FileManager.default.homeDirectoryForCurrentUser) -> AgentProvider {
        switch id {
        case .qoder: return QoderProvider(home: home)
        case .workbuddy: return WorkBuddyProvider(home: home)
        case .zcode: return ZCodeProvider(home: home)
        case .minimax: return MiniMaxProvider(home: home)
        case .antigravity: return AntigravityProvider(home: home)
        case .codex: return CodexProvider(home: home)
        case .claude: return ClaudeProvider(home: home)
        }
    }
}
