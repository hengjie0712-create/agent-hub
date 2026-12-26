cask "agenthub" do
  version "0.10.1"
  sha256 "2e85185b841820a892db56eddd4adf3675bdeb12ac187572fec3dbb86eef78af"

  url "https://github.com/hengjie0712-create/agent-hub/releases/download/v#{version}/AgentHub-#{version}-universal.dmg"
  name "Agent Hub"
  desc "Menu Bar + Dock cockpit to observe, budget, and orchestrate local AI agent CLIs"
  homepage "https://github.com/hengjie0712-create/agent-hub"

  depends_on macos: ">= :sonoma"

  app "AgentHub.app"

  zap trash: [
    "~/.agenthub",
  ]

  caveats <<~EOS
    This release is ad-hoc signed (Apple Silicon arm64 + Intel x86_64 Universal Binary).
    If macOS Gatekeeper blocks the first launch, run:
      xattr -cr /Applications/AgentHub.app

    To also install the `agenthub` CLI launcher and Antigravity plugin, clone the repo and run:
      ./install.sh
  EOS
end
