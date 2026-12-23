import Foundation
import AgentHubCore

/// `--golden-test <fixture-dir>`: verifies native Swift parsers against synthetic golden fixtures
/// and checks `ProviderRegistry.load()` without touching any real user data.
enum GoldenTest {
    struct ExpectedTotals: Decodable {
        let calls: Int
        let input: Int
        let cached: Int
        let cacheWrite: Int
        let output: Int
        let reasoning: Int
        let total: Int
        let windows: [Double]
    }

    static func run(fixtureDir: String) {
        let homeURL = URL(fileURLWithPath: fixtureDir, isDirectory: true)
        let expectedURL = homeURL.appendingPathComponent("expected.json")
        guard let expData = try? Data(contentsOf: expectedURL),
              let expected = try? JSONDecoder().decode([String: ExpectedTotals].self, from: expData)
        else {
            print("✗ golden-test: cannot read \(expectedURL.path)")
            exit(1)
        }

        // Verify declarative registry loads cleanly when present
        let reg = ProviderRegistry.load()
        if !reg.isEmpty {
            print("✓ ProviderRegistry loaded \(reg.count) manifest(s)")
        } else {
            print("⚠ ProviderRegistry returned 0 manifests (ok for isolated binary)")
        }

        // Verify every built-in provider handles the synthetic home without crashing
        var failed = false
        for id in AgentID.displayOrder {
            let provider = AgentCatalog.provider(for: id, home: homeURL)
            do {
                _ = try provider.loadSessions(limit: 50)
                let usage = try provider.loadUsage()
                if let exp = expected[id.rawValue] {
                    let t = usage.all
                    let winPct = usage.windows.map { $0.usedPercent }.sorted()
                    let expWin = exp.windows.sorted()
                    let ok = t.calls == exp.calls
                        && t.input == exp.input
                        && t.cached == exp.cached
                        && t.cacheWrite == exp.cacheWrite
                        && t.output == exp.output
                        && t.reasoning == exp.reasoning
                        && t.total == exp.total
                        && winPct == expWin
                    if ok {
                        print("✓ golden \(id.rawValue): calls=\(t.calls) in=\(t.input) cached=\(t.cached) cw=\(t.cacheWrite) out=\(t.output) reas=\(t.reasoning) total=\(t.total) windows=\(winPct)")
                    } else {
                        failed = true
                        print("✗ golden \(id.rawValue) mismatch:")
                        print("    got: calls=\(t.calls) in=\(t.input) cached=\(t.cached) cw=\(t.cacheWrite) out=\(t.output) reas=\(t.reasoning) total=\(t.total) windows=\(winPct)")
                        print("    exp: calls=\(exp.calls) in=\(exp.input) cached=\(exp.cached) cw=\(exp.cacheWrite) out=\(exp.output) reas=\(exp.reasoning) total=\(exp.total) windows=\(expWin)")
                    }
                }
            } catch let nsErr as NSError where expected[id.rawValue] == nil
                && nsErr.domain == NSCocoaErrorDomain && nsErr.code == NSFileReadNoSuchFileError {
                print("– skip \(id.rawValue) (no synthetic fixture DB in \(fixtureDir))")
            } catch {
                failed = true
                print("✗ golden \(id.rawValue) threw error: \(error)")
            }
        }

        if failed { exit(1) }
        print("ALL SWIFT GOLDEN TESTS PASSED")
    }
}
