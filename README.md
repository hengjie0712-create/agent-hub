# Agent Hub v0.10.1

[English](README.en.md) | **中文**

A lightweight **multi-CLI orchestrator + macOS Menu Bar / Dock Cockpit / Interactive Desktop Pet Companion** that lets any host (Antigravity, Claude Code, Codex, or CLI/MCP clients) delegate, independently review, budget, and recover work across your installed local AI agent CLIs — plug-and-play, offline-first, and zero credential scraping.

<p align="center">
  <img src="antigravity-plugin/assets/logo.svg" width="96" height="96" alt="Agent Hub — Calligraphic Relay" />
</p>

<p align="center">
  <img src="docs/assets/cockpit-light.png" width="49%" alt="Agent Hub v0.8 Cockpit (Light)" />
  <img src="docs/assets/cockpit-dark.png" width="49%" alt="Agent Hub v0.8 Cockpit (Dark)" />
</p>

## What's New in v0.10.1

- **Bilingual Cockpit Header Fix (`Playwright E2E` green)**: `renderHeaderMeta` in `hub/web/assets/ui.js` now resolves dynamic tab headers via `AgentHubI18n.t(...)` across `EN` / `ZH` instead of overwriting `#swarm-title` with hardcoded Chinese.
- **CI Concurrency & macOS Headless Hygiene**: Added `concurrency` cancel-in-progress and headless env guards (`AGENTHUB_DISABLE_WATCHDOG/OSASCRIPT/OPEN_APP=1`) plus `provider validate` and temp contract cleanup in `.github/workflows/ci.yml`.
- **Homebrew Cask Checksum Note**: Updated `packaging/homebrew/Casks/agenthub.rb` metadata for `v0.10.1`.

## Previous Highlights (v0.10.0)

- **Provider Protocol v2 + ACP v1 Pilot** (`hub/providers.py`, `hub/acp_client.py`, `providers/opencode.json`): Structured `capabilities` declarations (`modes`, `transport`, streaming/cancel/resume/tool flags), a pure-stdlib JSON-RPC 2.0 ACP v1 stdio client with fail-closed `session/request_permission` handling (`readonly` always cancels), and seamless hybrid CLI fallback on older OpenCode binaries.
- **Independent Verification Harness** (`hub/verifier.py`, `hub/worktree.py`, `hub/orchestrator.py`, `hub/longrun.py`): DB migration `5` adds `verify_cmd` and `verification_json` / `verification_status`. Enforces command & independent reviewer gates (`reviewer != writer`, strict `VERDICT: PASS`), rejects premature loop `stop_marker` exits until verification passes, and blocks unverified merges via `worktree merge --require-verified`.
- **Open-Source Launch Engineering Suite**: Cross-platform zero-dependency `pyproject.toml` (`pipx install .` exposes `agenthub` & `agenthub-mcp` on Linux/macOS), bilingual `EN / ZH` Web Cockpit (`hub/web/assets/i18n.js`), Playwright Chromium E2E test suite (`tests/e2e/test_studio_e2e.py`), GitHub Release workflow (`.github/workflows/release.yml`), and OSS community docs (`README.en.md`, `CONTRIBUTING.md`, `SECURITY.md`).

## Previous Highlights (v0.9.1)

- **Trustworthy Multi-CLI Review & Outcome Semantics**: Splits process state from opinion coverage (`outcome`: `complete` / `partial` / `failed` / `cancelled`, `coverage`: `received/required/missing`), adds `selection` modes (`strict` / `prefer` / `auto`) so explicit picks are never silently swapped, and introduces **`retry_missing`** (`agenthub retry-missing <run_id>` & MCP `agenthub_jobs(action="retry_missing")`) to re-run ONLY missing reviewers without re-billing succeeded ones.
- **Cross-Process Cancel Guard & Write/Worktree Fail-Closed**: Persists cancellation intent before signalling processes and rejects late worker overwrites (`guard_not_cancelled`), validates write/worktree project directories & Git roots before execution (never falling back to `HOME` or `cwd`), and adds a **rolling 6/10 failure-rate circuit breaker** for loops.
- **Tighter Declarative Security & Zero-Cost Offline Demo**: Minimal baseline environment for third-party declarative CLIs, built-in override protection, `{model}` / `{effort}` template support (fixing `ollama.json`), `prompt_mode="stdin"`, strict version probes & `quick_ping` echo checks, project-scoped memory & opt-in proactive LLM polish, zero-warning `agy plugin validate`, and **`agenthub demo`** (zero-cost offline dual-CLI review + retry-missing walkthrough).
- **4-D NEST Google Wool-Felt Pet & Expressive Live Eyes**: Default translucent wool-felt plush companion with harmonic-inpainted dome, 3D gaze tracking, double blinks, idle curious glances, thinking scan, alert reactions, sleeping offline crescents, and `--exercise-pet` automated AppKit GUI verification (6/6).

## Previous Highlights (v0.9.0)

- **Desktop Pet Companion (Direct Chat & Economy Background Tasks)**: Clicking the floating Singularity Pet now opens a native frosted SwiftUI **Companion Drawer** (`对话 / 洞察 / 设置`, while the Menu Bar icon retains `总览 / 会话 / 用量` monitoring). Chat directly, auto-route low-urgency tasks to the cheapest healthy model (`省钱自动` — including local zero-cost **Ollama**), enforce daily economy spend caps & quota guardrails, or launch detached `后台慢跑` / `循环` runs that bubble back upon completion.
- **Cross-Agent Local Memory & Proactive Insights**: Read-only, redacted incremental memory index (`hub/memory.py` + SQLite FTS5) across Antigravity, Claude, Codex, WorkBuddy, ZCode, MiniMax, Qoder, and Hub runs — paired with a quiet-hours-aware proactive reflection engine (`hub/proactive.py`) surfacing `遗忘线头`, `重复踩坑`, `成本优化`, and `跨工具关联` insights with 1-click `交给后台跑` and `👍 / 少推` feedback.
- **Production Observability & Daemon Resilience**: Rotating redacted file logs (`~/Library/Logs/AgentHub/daemon.log`), sanitized diagnostics export (`/api/diagnostics/export`), formal SQLite `schema_migrations` + busy retry, `runtime.json` version mismatch restart, port-conflict fallback (`17891–17910`), auto-restart self-healing, bundled standalone Python hook (`AGENTHUB_BUNDLE_PYTHON_DIR`), Sparkle-ready appcast metadata, `SMAppService` launch-at-login, customizable global hotkey, and Swift `--contract-test` against real Python payloads.
- **11 Providers (incl. Local Offline Ollama)**: Added `providers/ollama.json` for zero-cost, 100% local companion chat & memory reflection.

## Previous Highlights (v0.8.1)

- **Context Watchdog UX & 1M-Model Thresholds**: Active-first sorting (`is_busy DESC, last_modified_at DESC`), Top 3 visible by default with fold toggle, automatic **3-day stale archival** (configurable `1–30` days), **red-only notifications & auto-compression**, and tuned **`300K / 400K`** token defaults.
- **Clearer Cockpit Information Architecture**: Minimal global topbar, dynamic semantic headers (`舰队总控概览` / `任务消息板` / `成员配置` / `舰队拓扑关系图`), Overview deduplicated into Watchdog + Recent Runs + Fleet Quick View, and a pinned Task Context Bar (`#board-context-bar`) inside Message Board with an inline task switcher.
- **Collapsible Core & Rich Active Fleet Sidebar**: Persisted collapse toggle for `COMMAND CORE`, plus richer `ACTIVE FLEET` cards showing model/effort, role, quota source badge (`官`/`估`), today's tokens/estimated USD, 7-day tokens, and an `MD` indicator when custom role guidance is configured.
- **Per-Member Role Presets & Markdown Guidance**: 8 curated role preset chips, custom role naming, and an inline Markdown `system_prompt` editor/preview persisted in SQLite (`budgets.system_prompt`) and automatically injected during orchestration (`orchestrator.py` / `longrun.py`) without affecting the background watchdog compressor.
- **MiniMax Advisor Mode & Quota Wake Recovery**: Full support for `mcode --advisor` (e.g. `minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4` — DeepSeek executes while MiniMax-M4 plans) across Cockpit, menu bar app, CLI (`--advisor`), MCP (`advisor`), and pricing/spec parsers, plus automatic unblocking when `quota-auto-resume/wake` signals recovery after a recharge card or window reset.
- **Split Cloud CI**: Fast Ubuntu `python-tests` job decoupled from `macos-latest` Swift build & golden tests.

## Previous Highlights (v0.8.0)

- **Antigravity Context Watchdog & Sidecar Handoff**: Read-only incremental `transcript.jsonl` tailing (`hub/watchdog.py`), token/latency yellow & red hysteresis alerts, project-isolated rolling `HANDOFF.md` compression with secret redaction & local fallback (`hub/handoff.py`), `/handoff` skill, CLI (`agenthub watchdog ...`), and MCP `agenthub_status(action="watchdog")`.
- **Local HTTP Security Gate (`auth.token` + CSRF)**: Per-install `0600` `~/.agenthub/auth.token` injected into the Cockpit UI (`X-AgentHub-Token` / `Authorization: Bearer` / `?token=` for SSE), strict `Host` / `Origin` / `Sec-Fetch-Site` enforcement on all routes, and `Content-Type: application/json` required on `POST` payloads.
- **SSE `Last-Event-ID` Replay & Race-Free Tailer**: Persisted SQLite events replay cleanly on reconnect without cursor skips.
- **Hardened File & Git Diff Redaction**: Stricter sensitive path blocking, mandatory `project_path` scoping, bounded binary reads, and secret redaction across both file contexts and git diffs.
- **7/7 Built-in Swift Golden Fixture Tests (`0 skipped`)**: Synthetic golden fixtures covering all 7 built-in providers (`antigravity`, `zcode`, `workbuddy`, `minimax`, `codex`, `claude`, `qoder`) plus declarative providers.
- **Universal Binary DMG & Homebrew Cask**: `arm64 + x86_64` DMG build script (`packaging/build-dmg.sh`) and Homebrew Cask (`packaging/homebrew/Casks/agenthub.rb`).

> **Signing & Gatekeeper Note**: Releases are currently **ad-hoc signed** Universal Binaries (`arm64` + `x86_64`). Developer ID signing & notarization are supported via `AGENTHUB_SIGN_IDENTITY` and `AGENTHUB_NOTARY_PROFILE` when an Apple Developer certificate is available. Licensed under [MIT](LICENSE); see [CHANGELOG.md](CHANGELOG.md) for release history.

## Previous Highlights (v0.7)

- **Single-Agent Long-Run & Loop Mode**: Launch detached background tasks (`agenthub run --agent <id> --long-run | --loop --detach` or **`+ 新建任务 (⌘K)`**) that survive UI/MCP closure, lift the 8-turn readonly cap and 15-min stale-run false kill, and support `pause` / `resume` / mid-flight `steer` (`agenthub ctl`), `stop_marker` early convergence, and quota/cooldown auto-pause guardrails.
- **SQLite Cross-Process Live Event Bus**: `hub/events.py` persists events into SQLite `events` and tails them from `hub serve`, delivering `<0.5s` live SSE updates even for detached `_worker`, `agenthub-mcp`, and CLI runs.
- **Swarm-Style Hybrid 4-Tab Cockpit**: Slim left Fleet Sidebar + zero-clip minimal topbar + **`概览 / 消息板 / 成员 / 关系图`** tabs with smooth sliding underline indicator, zero-dep XSS-safe **Markdown rendering**, and an **animated SVG hub-and-spoke topology** with live flowing particle edges and circular quota rings.

## Previous Highlights (v0.6)

- **Declarative Provider Registry (`schema_version: 1`)**: All 7 built-in agents plus **3 new ecosystem reference providers (`Gemini CLI`, `Aider`, `OpenCode`)** are defined declaratively in `providers/*.json`. Drop your own manifest into `~/.agenthub/providers/<id>.json` with zero core code changes — validate with `agenthub provider validate` and see [`docs/PROVIDERS.md`](docs/PROVIDERS.md).
- **Complete Git Worktree Lifecycle**: Atomic creation with automatic rollback on partial failure, SQLite resource tracking, unified **Diff Review Modal** inside the Cockpit, `Merge` / `Squash` (with automatic `git merge --abort` on conflicts), `Discard`, and `agenthub worktree prune`.
- **Modular Dual-Theme Cockpit UI**: Cleanly split offline assets (`hub/web/assets/`) with real **Light / Matte-Graphite Dark / System** CSS tokens synced to `StudioWindow` native appearance, cold-start shimmer skeletons, optimistic queued swimlanes, adaptive 2s active-run short-polling compensator, and an inline **HITL Confirmation Bar** for `worktree` / `write` dispatches.
- **USD Cost Estimation & Burn-Rate Pace Telemetry**: Offline reference pricing estimates (`costEstimate`, explicitly marked as estimates — not official vendor billing) and burn-rate / exhaustion ETA (`pace`) across both plan budgets and official live windows.
- **Public Read-Only `/v1/limits` API**: Localhost-only observability endpoint (`GET http://127.0.0.1:17890/v1/limits`, plus `agenthub limits`) for status bars, Raycast, and automation scripts.
- **Swift Golden Fixture Tests**: Synthetic `--golden-test tests/fixtures/golden` regression runner verifying `ClaudeProvider`, `CodexProvider`, and `ProviderRegistry` with zero real user data.

> **完整中文使用说明书**：请参阅 [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)（含桌面交互、快捷键、HITL、Git Worktree 闭环、MCP、`/swarm`、13 个 CLI 子命令与排查 FAQ）。

## Supported Agent Ecosystem (11 Providers)

| Agent | ID | Adapter | Default Tier | Quota Source |
|---|---|---|---|---|
| **Antigravity** | `antigravity` | Builtin | Command Core | Official Live (`agy usage`) |
| **ZCode** | `zcode` | Builtin | Active (when installed) | Plan Budget Presets (`lite-14e` / `std-28e` / `max-60e`) |
| **WorkBuddy** | `workbuddy` | Builtin | Active (when installed) | Plan Budget Presets (`std-1000` / `pro-2000` / `max-5000`) |
| **MiniMax Code** | `minimax` | Builtin | Active (when installed) | Plan Budget Presets (`lite-3e` / `std-8e` / `pro-18e`) |
| **ChatGPT · Codex** | `codex` | Builtin | Active (when installed) | Official Live (5h / weekly snapshot) |
| **Claude Code** | `claude` | Builtin | Active (when installed) | Plan Budget Presets (`pro-3e` / `max5-10e` / `max20-30e`) |
| **Qoder CN** | `qoder` | Builtin | Dormant (opt-in) | Plan Budget Presets (`std-500` / `pro-1000` / `max-3000`) |
| **Gemini CLI** | `gemini` | Declarative | Active (when installed) | Plan Budget Presets (`free-50m` / `pro-3e`) |
| **Aider** | `aider` | Declarative | Active (when installed) | Plan Budget Presets (`std-50m` / `pro-2e`) |
| **OpenCode** | `opencode` | Declarative | Active (when installed) | Plan Budget Presets (`std-1e` / `pro-5e`) |
| **Ollama (Local)** | `ollama` | Declarative | Active (when installed) | Zero-Cost Local (`none`) |

> Note on metrics: `scripts/check-usage.py` cross-checks that Swift native readers and an independent Python reader agree **0 mismatch(es)** on local disk log accounting. Plan quota presets and USD cost estimates are clearly labeled as estimates, not official vendor billing.

## Download & Install

Requirements: macOS 14+ (Sonoma or later) and Python 3.9+ (stdlib only; Xcode Command Line Tools required only when building from source).

### Option 1: Prebuilt Universal Binary DMG (`arm64` + `x86_64`)
Download `AgentHub-0.10.1-universal.dmg` from [GitHub Releases](https://github.com/hengjie0712-create/agent-hub/releases), drag `AgentHub.app` to `/Applications`, and if macOS Gatekeeper blocks the first launch of the ad-hoc build:

```sh
xattr -cr /Applications/AgentHub.app
```

### Option 2: Homebrew Cask (Tap-ready)
A ready-to-use Cask definition is provided at [`packaging/homebrew/Casks/agenthub.rb`](packaging/homebrew/Casks/agenthub.rb).

### Option 3: Build from Source (Recommended for CLI + Antigravity Plugin)

```sh
./install.sh
```

This generates `providers/registry.json`, builds and installs `/Applications/AgentHub.app`, sets up `~/.local/bin/agenthub`, syncs the Antigravity plugin, and runs `agenthub doctor`. To package your own Universal Binary DMG:

```sh
./packaging/build-dmg.sh
```

## CLI Highlights

```sh
agenthub demo
agenthub doctor
agenthub retry-missing <run_id>
agenthub limits --json
agenthub provider list
agenthub provider validate
agenthub provider init mybot --name "My Bot" --binary mybot
agenthub worktree list
agenthub worktree diff <wt_id>
agenthub worktree merge <wt_id> [--squash] [--keep]
agenthub worktree discard <wt_id>
agenthub worktree prune [--project <path>] [--dry-run]
agenthub run --agent codex --mode readonly --cwd . "Audit tests and error handling"
```

## Development & Verification

```sh
./build.sh
./build.sh --run --golden-test tests/fixtures/golden
./build.sh --run --selfcheck
python3 scripts/check-usage.py
python3 scripts/test-hub.py
```

### Architecture

- `providers/` — Declarative `schema_version: 1` manifests & generated `registry.json`.
- `Sources/AgentHubCore/` — Zero-copy native local log scanners, `ScanCache`, and `ProviderRegistry`.
- `Sources/AgentHub/` — macOS Menu Bar + Dock app, `StudioWindow` dual-theme WebView host, `--golden-test`.
- `hub/` — Python 3.9+ zero-dep orchestration engine (`providers.py`, `pricing.py`, `worktree.py`, `adapters.py`, `telemetry.py`, `orchestrator.py`, `longrun.py`, `watchdog.py`, `handoff.py`, `server.py`, `mcp_server.py`, `cli.py`, `db.py`, `events.py`).
- `hub/web/` — Zero-build modular offline Cockpit (`index.html` + `assets/tokens.css`, `app.css`, `api.js`, `worktree.js`, `ui.js`, `markdown.js`, `topology.js`, `app.js`).
- `tests/fixtures/` — Synthetic golden logs for Swift and declarative providers (zero personal data).
- `.github/workflows/ci.yml` — macOS CI pipeline running golden tests, manifest validation, and Python test suite.
