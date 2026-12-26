# Changelog

All notable changes to Agent Hub are documented in this file.

## [0.10.1] - 2026-12-26

### Fixed
- **Bilingual Dynamic Tab Header (`EN / ZH`)** (`hub/web/assets/i18n.js`, `hub/web/assets/ui.js`): `renderHeaderMeta` now resolves `#swarm-title` via `AgentHubI18n.t(...)` for all 4 Cockpit tabs so switching to English updates the main header cleanly (fixing the Playwright E2E assertion).
- **CI Concurrency & macOS Headless Hygiene** (`.github/workflows/ci.yml`): Added `concurrency` cancel-in-progress, explicit headless env vars (`AGENTHUB_DISABLE_WATCHDOG/OSASCRIPT/OPEN_APP=1`) and `provider validate` + temp cleanup to the `swift-macos` job.

## [0.10.0] - 2026-12-26

### Added
- **Manifest v2 & ACP v1 Pilot** (`hub/providers.py`, `hub/acp_client.py`, `hub/adapters.py`, `providers/opencode.json`, `docs/PROVIDERS.md`): Supports `schema_version` 1 & 2, structured `capabilities`, pure-stdlib JSON-RPC 2.0 ACP v1 stdio client (`initialize` → `session/new` → `session/prompt` + `session/update` + fail-closed `session/request_permission` + `session/cancel`), and transparent CLI fallback when `fallback_to_cli` is enabled.
- **Independent Verification Harness** (`hub/verifier.py`, `hub/db.py`, `hub/worktree.py`, `hub/orchestrator.py`, `hub/longrun.py`, `hub/mcp_server.py`, `hub/cli.py`, `hub/server.py`): Schema migration `5` adds `verify_cmd` / `verification_json` / `verification_status`; enforces command and independent non-self-approving reviewer gates (`VERDICT: PASS`), rejects premature loop `stop_marker` convergence on failing checks, and adds `worktree verify` + `merge --require-verified`.
- **Open-Source Launch Suite**: Zero-dependency `pyproject.toml` (`agenthub` / `agenthub-mcp`), bilingual `EN / ZH` Web Cockpit (`hub/web/assets/i18n.js`) + verification UI controls (`hub/web/index.html`, `hub/web/assets/worktree.js`, `hub/web/assets/app.js`), Playwright E2E suite (`tests/e2e/test_studio_e2e.py`), updated CI (`.github/workflows/ci.yml`), automated Release pipeline (`.github/workflows/release.yml`), and `README.en.md` / `CONTRIBUTING.md` / `SECURITY.md`.
- **Desktop Pet UX Refinements** (`Sources/AgentHub/PetWindowController.swift`, `Sources/AgentHub/AppModel.swift`): Pet drags cleanly down to the physical screen bottom beside the macOS Dock (dialog/bubbles stay above Dock); click-to-open is now default (`petClickToOpenSeededV091`), verified 7/7 in `--exercise-pet`.

## [0.9.1] - 2026-12-26

### Added
- **Honest Outcome / Coverage Semantics & `retry_missing`** (`hub/db.py`, `hub/orchestrator.py`, `hub/mcp_server.py`, `hub/cli.py`, `hub/server.py`): Schema migration `4` adds `outcome`, `coverage_json`, `stop_reason`, `selection_mode`, `memory_cross_project`, and `proactive_allow_external_polish`. Partial multi-agent reviews report `outcome="partial"` with exact missing list; `retry_missing` re-runs only missing agents.
- **Zero-Cost Offline Demo (`agenthub demo`)** & **Compact MCP Summaries**: Runs a local 2-CLI mock review → partial `1/2` → retry missing → complete `2/2` with zero network/API cost; `agenthub_jobs` defaults to concise summaries and returns immediately on `paused`.
- **In-Process AppKit GUI Suite (`--exercise-pet`)**: 6 real window/Combine/timer checks verifying dock/hover/pin/auto-hide flows.
- **Google-Palette 4-D NEST Pet with Live 3D Eyes** (`packaging/pet-nest.png`, `Sources/AgentHub/SingularityPetView.swift`): Harmonic-inpainted velvet dome with 3D gaze tracking, double-blinks, idle curious glances, thinking scan, alert reactions, sleeping crescents, and inward edge-peek glance.

### Fixed & Hardened
- **Write/Worktree Fail-Closed** (`hub/orchestrator.py`, `hub/longrun.py`, `hub/adapters.py`): Refuses missing/invalid project dirs or non-Git repos before spawning; removes fallback to `HOME`/`cwd` for write mode.
- **Cross-Process Cancellation Guard**: Persists cancel intent before signalling processes and enforces `guard_not_cancelled` on terminal run updates; `is_cancelled` checks SQLite across processes.
- **Unified `selection` (`strict` / `prefer` / `auto`)**: Explicit member picks default to `strict` (never silently swapped by priority stars); empty intersections fail with clear errors.
- **Rolling Failure-Rate Circuit Breaker**: Loops pause automatically when ≥ 6 of the last 10 rounds fail.
- **Declarative Provider Hardening**: `{model}` / `{effort}` template substitution (fixing `ollama.json`), unknown placeholder rejection, `prompt_mode="stdin"`, minimal baseline env for declarative CLIs, built-in override guard, strict non-zero `--version` probes, and `quick_ping` echo token check.
- **Privacy Defaults & Plugin Strict Validation**: Project-scoped memory lookup by default, opt-in proactive external LLM polish (`local-rules` default), and `antigravity-plugin/plugin.json` trimmed to 3 prompts (review first) with 0 warnings on `agy plugin validate`.
- **Pet Window Animation Fixes**: Replaced 7 silent no-op `animator().setFrameOrigin` calls with `animator().setFrame(..., display: true)`, fixed `0.15s < 0.18s` hide-animation cancel loop via `isCompanionHiding`, eliminated `mouseExited` 1px hotzone deadlock, enabled free-floating hover-expand, and fixed `pin` toggle when closed.

## [0.9.0] - 2026-12-26

### Added
- Native Companion Drawer (`对话 / 洞察 / 设置`), economy auto-routing (`省钱自动` incl. free local `ollama`), cross-agent redacted SQLite FTS5 memory (`hub/memory.py`), quiet-hours proactive reflection (`hub/proactive.py`), rotating redacted logs & diagnostics (`hub/logging_util.py`), formal SQLite `schema_migrations`, daemon health/version restart & port fallback, `SMAppService` launch-at-login, global hotkey presets, and Swift `--contract-test`.

## [0.8.1] - 2026-12-23

### Added
- **Per-Member Role Presets & Markdown Guidance** (`hub/db.py`, `hub/adapters.py`, `hub/orchestrator.py`, `hub/longrun.py`, `hub/server.py`, `hub/mcp_server.py`, `hub/web/assets/ui.js`, `hub/web/assets/app.js`): 8 preset role chips, custom role naming, inline Markdown `system_prompt` editor & preview persisted in `budgets.system_prompt`, exposed over HTTP & MCP, and automatically injected on member dispatch (excluded from background watchdog compression).
- **Watchdog 3-Day Auto-Archive & Config** (`hub/db.py`, `hub/watchdog.py`, `hub/server.py`, `hub/cli.py`): configurable `archive_after_days` (`1–30`, default `3`), automatic archival of idle stale conversations (stops tailing & auto-compression while preserving `HANDOFF.md`), and immediate rescan when config changes.
- **Collapsible `COMMAND CORE` & Rich `ACTIVE FLEET` Sidebar**: persisted collapse state for `COMMAND CORE`, richer active member cards with model/effort pill, role chip, quota source badge (`官`/`估`), today's tokens/USD cost, 7-day tokens, and `MD` indicator.

### Changed
- **Watchdog Active-First Top-5 & 1M-Model Thresholds**: sorts strictly by `is_busy DESC, last_modified_at DESC`, shows Top 5 cards by default with fold toggle, defaults to `yellow_tokens=450000` / `red_tokens=650000`, and switches notifications & background auto-compression to **red-only** by default (`notify_yellow=false`), synced across Swift menubar (`AppModel.swift`, `AppDelegate.swift`, `Views.swift`).
- **Clearer Cockpit Information Architecture**: moved `#run-switcher` into a pinned `#board-context-bar` inside the Message Board tab, added dynamic semantic header titles (`舰队总控概览` / `任务消息板` / `成员配置` / `舰队拓扑关系图`), and reorganized Overview into Watchdog + Recent Runs + Fleet Quick View.
- **Split Cloud CI** (`.github/workflows/ci.yml`): separated fast Ubuntu `python-tests` from `macos-latest` Swift build & golden tests and added `workflow_dispatch`.

## [0.8.0] - 2026-12-23

### Added
- **7/7 Built-in Swift Golden Fixture Tests (`0 skipped`)**: Added `scripts/generate-golden-fixtures.py` and synthetic fixtures for `antigravity`, `zcode`, `workbuddy`, `minimax`, and `qoder` alongside existing `codex` and `claude` fixtures.
- **Universal Binary (`arm64` + `x86_64`) DMG & Homebrew Cask**: Added `AGENTHUB_UNIVERSAL=1` and `AGENTHUB_SIGN_IDENTITY` support in `build.sh`, `packaging/build-dmg.sh` (with optional notarization via `AGENTHUB_NOTARY_PROFILE`), and `packaging/homebrew/Casks/agenthub.rb`.
- **Sanitized Light & Dark Cockpit Screenshots**: Added `docs/assets/cockpit-light.png` and `docs/assets/cockpit-dark.png` (generated from isolated synthetic demo data) and embedded them in `README.md`.
- **Antigravity Context Watchdog & Sidecar Handoff** (`hub/watchdog.py`, `hub/handoff.py`, `antigravity-plugin/skills/handoff/`): incremental `transcript.jsonl` tailing (inode + offset), token & latency alerting (yellow/red hysteresis), project-isolated `HANDOFF.md` rolling compression with secret redaction and local fallback, relay-chain linking, Cockpit Watchdog UI, CLI (`agenthub watchdog ...`), and MCP `agenthub_status(action="watchdog")`.
- **Local HTTP Auth Token & CSRF Gate** (`hub/server.py`, `hub/web/assets/api.js`, `Sources/AgentHub/AppModel.swift`): per-install `0600` `~/.agenthub/auth.token` injected into the Cockpit HTML meta tag (`X-AgentHub-Token` / `Authorization: Bearer` / `?token=` for SSE), `Host` / `Origin` / `Sec-Fetch-Site` enforcement on all routes, and strict `Content-Type: application/json` enforcement on `POST` requests with payloads.
- **SSE `Last-Event-ID` Replay** (`hub/server.py`, `hub/events.py`): replays missed persisted SQLite events on reconnect and eliminates the cursor-skip race condition in the cross-process DB event tailer.
- **Open-Source Release Hygiene**: Added `LICENSE` (MIT), `CHANGELOG.md`, and `.github/workflows/ci.yml` (`macos-14` runner executing golden tests, Python test suite, and provider validation).

### Security & Fixes
- Hardened `_is_sensitive_path`, `_load_files_context` (refuses local reads when `project_path` is omitted, bounded binary reads, secret redaction), and `_collect_git_diff` (pathspec exclusions + secret redaction) in `hub/orchestrator.py`.
- Stripped `<USER_REQUEST>`, `<ADDITIONAL_METADATA>`, and `<USER_SETTINGS_CHANGE>` XML wrappers in `hub/handoff.py` fallback distillation and added line-boundary truncation.
- Deduplicated `append_event`, `latest_event_seq`, and `read_events_since` definitions in `hub/db.py`.
- Added `fcntl.flock` single-launch lock in `hub/mcp_server.py::_ensure_studio_running`.
- Removed hardcoded personal repo fallback in `antigravity-plugin/bin/agenthub-mcp`, switched `install.sh` to atomic launcher writes with clean `PYTHONPATH` and `python -s`, and removed `|| true` from `agenthub doctor`.
- Aligned version strings to `0.8.0` across `Info.plist`, `hub/__init__.py`, `hub/cli.py`, `StudioWindow.swift`, `README.md`, `docs/USER_GUIDE.md`, and `AGENTS.md`.

## [0.7.0] - 2026-12-23

### Added
- **Single-Agent Long-Run & Loop Mode** (`hub/longrun.py`): detached `_worker` runs lifting readonly 8-turn caps, supporting `pause`, `resume`, mid-flight `steer`, `stop_marker` early convergence, and quota/cooldown auto-pause guardrails.
- **SQLite Cross-Process Live Event Bus** (`hub/events.py`): persists events in SQLite `events` and tails them from `hub serve` for `<0.5s` SSE updates across CLI, MCP, and detached workers.
- **Swarm-Style Hybrid 4-Tab Cockpit**: `概览 / 消息板 / 成员 / 关系图` tabs with sliding underline indicator, XSS-safe Markdown rendering (`markdown.js`), and animated SVG hub-and-spoke topology (`topology.js`).

## [0.6.0] - 2026-12-23

### Added
- **Declarative Provider Registry (`schema_version: 1`)**: 10 total providers (7 built-in + Gemini CLI, Aider, OpenCode) with `~/.agenthub/providers/<id>.json` hot loading and `agenthub provider validate`.
- **Complete Git Worktree Lifecycle** (`hub/worktree.py`): atomic creation with rollback, SQLite resource tracking, diff review modal, merge/squash with conflict abort, discard, and `agenthub worktree prune`.
- **Modular Dual-Theme Cockpit UI**: Light / Matte-Graphite Dark / System CSS tokens synced to `StudioWindow` appearance, cold-start skeletons, HITL confirmation bar, and adaptive 2s active-run polling.
- **USD Cost Estimation & Burn-Rate Pace Telemetry** (`hub/pricing.py`) and read-only `GET /v1/limits` endpoint.
- **Swift Golden Fixture Tests**: `--golden-test tests/fixtures/golden` covering `ProviderRegistry`, `CodexProvider`, and `ClaudeProvider`.

## [0.5.0] - 2026-12-20

### Added
- Dual-runtime native macOS Menu Bar + Dock app (Swift) paired with zero-dependency Python orchestration engine.
- Lean 3-tool async Stdio MCP server (`agenthub_status`, `agenthub_ask`, `agenthub_jobs`) and `agenthub run` CLI bridge for `/swarm`.
- Unified zero-credential local telemetry with independent `scripts/check-usage.py` cross-check (`0 mismatch`).
