cask "agenthub" do
  version "0.8.1"
  sha256 "1a60c9ba772a9060c25a98c5f975eda577f415ab009a94c3ae0d6a71fd50cee9"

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
