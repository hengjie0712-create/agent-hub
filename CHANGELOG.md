# Changelog

All notable changes to Agent Hub are documented in this file.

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
