import Foundation

/// `--contract-test <json-path>`: verifies Swift DTO decoding directly against real Python-generated payloads
/// and checks core Pet/Companion invariants with zero real user data.
enum ContractTest {
    private struct BundleDTO: Decodable {
        let overview: HubOverviewDTO
        let companion_config: CompanionConfigDTO
        let economy_preview: EconomyPreviewDTO
        let companion_threads: [CompanionThreadDTO]
        let memory_entries: [MemoryEntryDTO]
        let proactive_insights: [ProactiveInsightDTO]
        let watchdog_alert: HubWatchdogAlertEventDTO
        let run_update: HubRunUpdateEventDTO
        let companion_reply: CompanionReplyEventDTO
    }

    static func run(path: String) {
        let url = URL(fileURLWithPath: path)
        guard let data = try? Data(contentsOf: url) else {
            print("✗ contract-test: cannot read \(path)")
            exit(1)
        }
        do {
            let bundle = try JSONDecoder().decode(BundleDTO.self, from: data)
            assert(!((bundle.overview.agents ?? []).isEmpty), "overview.agents empty")
            assert(!bundle.companion_config.routing_mode.isEmpty, "routing_mode empty")
            assert(bundle.economy_preview.daily_budget_usd != nil, "daily_budget_usd missing")
            assert(!bundle.companion_threads.isEmpty, "companion_threads empty")
            assert(!bundle.memory_entries.isEmpty, "memory_entries empty")
            assert(!bundle.proactive_insights.isEmpty, "proactive_insights empty")
            assert(!bundle.watchdog_alert.conversation_id.isEmpty, "watchdog_alert.conversation_id empty")
            assert(!bundle.run_update.resolvedId.isEmpty, "run_update id empty")
            assert(!bundle.companion_reply.thread_id.isEmpty, "companion_reply.thread_id empty")

            // Check invariant: PetBaseState flags
            assert(PetBaseState.alertRed(2).isRedAlert)
            assert(PetBaseState.alertRed(2).isAlert)
            assert(!PetBaseState.alertYellow(1).isRedAlert)
            assert(PetBaseState.active(1).isActive)
            assert(!PetBaseState.idle.isAlert)

            // Check invariant: HotKeyPreset round-trip
            for preset in HotKeyPreset.allCases {
                assert(HotKeyPreset(rawValue: preset.rawValue) == preset)
            }

            print("✓ contract decoded overview (\(bundle.overview.agents?.count ?? 0) agents), config, economy, \(bundle.companion_threads.count) thread(s), \(bundle.memory_entries.count) memory entry/entries, \(bundle.proactive_insights.count) insight(s)")
            print("ALL SWIFT CONTRACT TESTS PASSED")
        } catch {
            print("✗ contract-test decode failed: \(error)")
            exit(1)
        }
    }
}
