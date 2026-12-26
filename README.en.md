# Agent Hub (`v0.10.1`)

**English** | [中文](README.md)

**Agent Hub** is a local-first, zero-dependency multi-CLI AI agent orchestrator with a native macOS menu-bar/cockpit companion and a cross-platform headless Python CLI + Web Cockpit + MCP server.

Unify **11 local AI Agent CLIs** (built-in: Antigravity, ZCode, WorkBuddy, MiniMax Code, Codex, Claude Code, Qoder; declarative ecosystem: OpenCode, Gemini CLI, Aider, Ollama) behind one honest contract: strict agent selection, Git worktree isolation, independent verification gates, adaptive timeouts, cost/quota telemetry, and hot-reloadable Manifest v2 + ACP v1 providers.

## Highlights in `v0.10.1`

- **Bilingual Dynamic Header (`EN / ZH`)**: Fixed `renderHeaderMeta` to honor `AgentHubI18n` across all 4 Cockpit tabs (verified via Playwright Chromium E2E).
- **CI Hygiene**: Added workflow concurrency deduplication and headless env guards on `macos-15`.

## Previous Highlights (`v0.10.0`)

- **Provider Protocol v2 + ACP v1 Pilot**: Structured `capabilities` declarations (`readonly`/`write`/`worktree`, streaming, cancel, session resume, tool control) plus a pure-stdlib JSON-RPC 2.0 ACP v1 stdio client (`hub/acp_client.py`). `providers/opencode.json` pilots hybrid ACP v1 with automatic fallback to declarative CLI invocation.
- **Independent Verification Harness**: Add `--verify-cmd` or `--verify-agent` (strictly forbids self-approval: `reviewer != writer`) to `write`, `worktree`, and `loop` runs. Premature loop `stop_marker` exits are rejected until verification passes; `worktree merge --require-verified` blocks unverified branches.
- **Cross-Platform Headless Packaging (`pipx`)**: Standard zero-dependency `pyproject.toml` exposes `agenthub` and `agenthub-mcp` console entry points on macOS and Linux.
- **Bilingual Web Cockpit (`EN / ZH`)**: Instant language switcher in the Studio topbar (`hub/web/assets/i18n.js`), launcher verification field, and in-modal Worktree Diff verification controls.
- **Honest Outcomes & Missing-Only Retry**: Distinguishes `complete` vs `partial` vs `failed` vs `verification_failed`, with `agenthub retry-missing <run_id>` re-running only missing reviewers.
- **Playwright E2E & GitHub Release Pipeline**: Automated CI tests Python, packaging, Playwright Chromium E2E, macOS Swift golden/contract tests, and tagged `.dmg` + wheel releases with `SHA256SUMS.txt`.

## Quick Start

### 1. Zero-Cost Offline Demo (no network, no API keys)

```sh
python3 -m hub demo
```

Demonstrates a 2-CLI independent review going `partial (1/2) -> retry_missing -> complete (2/2)` while invoking the already-succeeded reviewer only once.

### 2. Linux / macOS Headless Install (`pipx` or `pip`)

```sh
pipx install .          # or: python3 -m pip install .
agenthub doctor
agenthub provider list
agenthub serve --host 127.0.0.1 --port 17890
```

### 3. macOS Native App (Menu Bar + Dock + Interactive Desktop Pet)

```sh
./build.sh --install
```

## Common Commands

```sh
# Strict 2-CLI independent review
agenthub dispatch --mode readonly --selection strict --agents codex,zcode "Review the diff"

# Retry only missing reviewers from a partial run
agenthub retry-missing <run_id>

# Isolated Git worktree with independent acceptance command
agenthub run --mode worktree --cwd /path/to/repo --verify-cmd "pytest -q" "Add idempotency check"

# Verify & merge a worktree with gate enforcement
agenthub worktree verify <wt_id> --cmd "pytest -q"
agenthub worktree merge <wt_id> --require-verified

# Validate all Manifest v1 & v2 providers
agenthub provider validate
```

## Privacy & Security

- Read-only local telemetry; **never** reads login credentials, OAuth tokens, `.ssh`, `.aws`, or `~/.zcode/v2/`.
- Third-party declarative & ACP providers run with a minimal stripped environment (`env_allowlist` opt-in only).
- Cross-project memory retrieval and external proactive polishing default to **off**.
- ACP `session/request_permission` is **fail-closed**: `readonly` always cancels.

## Docs

- [Provider Authoring Guide (Manifest v2 + ACP v1)](docs/PROVIDERS.md)
- [Full User Guide (ZH)](docs/USER_GUIDE.md)
- [Contributing](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [Changelog](CHANGELOG.md)

## License

MIT — see [LICENSE](LICENSE).
