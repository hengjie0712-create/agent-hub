import Foundation

/// Read-only metadata summary loaded from `providers/registry.json` (generated at build time).
/// Keeps existing `AgentID` / `--selfcheck` contracts intact while exposing declarative ecosystem metadata.
public struct ProviderManifestSummary: Codable, Sendable, Equatable, Identifiable {
    public let schemaVersion: Int
    public let id: String
    public let name: String
    public let short: String
    public let bundleID: String
    public let color: String
    public let defaultRole: String
    public let defaultDormant: Bool
    public let tierOverride: String?
    public let installHint: String
    public let order: Int

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case id
        case name
        case short
        case bundleID = "bundle_id"
        case color
        case defaultRole = "default_role"
        case defaultDormant = "default_dormant"
        case tierOverride = "tier_override"
        case installHint = "install_hint"
        case order
    }
}

public struct ProviderRegistryPayload: Codable, Sendable, Equatable {
    public let schemaVersion: Int
    public let generatedAt: String
    public let providers: [ProviderManifestSummary]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case generatedAt = "generated_at"
        case providers
    }
}

public enum ProviderRegistry {
    /// Loads `providers/registry.json` from the app bundle, an explicit URL, or ancestor workspace directories.
    public static func load(from explicitURL: URL? = nil) -> [ProviderManifestSummary] {
        var candidates: [URL] = []
        if let explicitURL {
            candidates.append(explicitURL)
        }
        if let res = Bundle.main.resourceURL {
            candidates.append(res.appendingPathComponent("providers/registry.json"))
        }
        if let exe = Bundle.main.executableURL {
            var dir = exe.deletingLastPathComponent()
            for _ in 0..<8 {
                candidates.append(dir.appendingPathComponent("providers/registry.json"))
                let parent = dir.deletingLastPathComponent()
                if parent.path == dir.path { break }
                dir = parent
            }
        }
        let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
        candidates.append(cwd.appendingPathComponent("providers/registry.json"))

        let decoder = JSONDecoder()
        for url in candidates {
            guard FileManager.default.fileExists(atPath: url.path),
                  let data = try? Data(contentsOf: url),
                  let payload = try? decoder.decode(ProviderRegistryPayload.self, from: data)
            else { continue }
            return payload.providers
        }
        return []
    }
}
