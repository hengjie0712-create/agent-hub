// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "AgentHub",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "AgentHub", targets: ["AgentHub"])
    ],
    targets: [
        // Readers for each agent app's local data. No UI, no AppKit.
        .target(name: "AgentHubCore", path: "Sources/AgentHubCore"),
        .executableTarget(
            name: "AgentHub",
            dependencies: ["AgentHubCore"],
            path: "Sources/AgentHub",
            linkerSettings: [.linkedFramework("WebKit")]
        )
    ]
)
