import AppKit
import AgentHubCore

if CommandLine.arguments.contains("--selfcheck") {
    SelfCheck.run()
    exit(0)
}

if CommandLine.arguments.contains("--status-json") {
    StatusJSON.run()
    exit(0)
}

if let index = CommandLine.arguments.firstIndex(of: "--golden-test"), index + 1 < CommandLine.arguments.count {
    GoldenTest.run(fixtureDir: CommandLine.arguments[index + 1])
    exit(0)
}

if let index = CommandLine.arguments.firstIndex(of: "--contract-test"), index + 1 < CommandLine.arguments.count {
    ContractTest.run(path: CommandLine.arguments[index + 1])
    exit(0)
}

if CommandLine.arguments.contains("--exercise-pet") {
    MainActor.assumeIsolated {
        PetExerciseTest.run()
    }
    exit(0)
}

if let index = CommandLine.arguments.firstIndex(of: "--snapshot"), index + 1 < CommandLine.arguments.count {
    func value(of flag: String) -> String? {
        CommandLine.arguments.firstIndex(of: flag)
            .flatMap { $0 + 1 < CommandLine.arguments.count ? CommandLine.arguments[$0 + 1] : nil }
    }
    MainActor.assumeIsolated {
        Snapshot(
            path: CommandLine.arguments[index + 1],
            tab: value(of: "--tab"),
            period: value(of: "--period"),
            petState: value(of: "--pet-state"),
            petSkin: value(of: "--pet-skin")
        ).render()
    }
    exit(0)
}

MainActor.assumeIsolated {
    let application = NSApplication.shared
    let delegate = AppDelegate()
    application.delegate = delegate
    application.run()
}
