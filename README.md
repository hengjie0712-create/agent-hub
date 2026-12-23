# Agent Hub v0.7

A lightweight macOS **Menu Bar + Dock Dual-Pane Cockpit** for **Antigravity** developers to observe, budget, and orchestrate local AI agent CLIs in one place — plug-and-play, offline-first, and zero credential scraping.

<p align="center">
  <img src="antigravity-plugin/assets/logo.svg" width="96" height="96" alt="Agent Hub — Calligraphic Relay" />
</p>

## What's New in v0.7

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

## Supported Agent Ecosystem (10 Providers)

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

> Note on metrics: `scripts/check-usage.py` cross-checks that Swift native readers and an independent Python reader agree **0 mismatch(es)** on local disk log accounting. Plan quota presets and USD cost estimates are clearly labeled as estimates, not official vendor billing.

## One-Command Install

Requirements: macOS 14+ with Xcode Command Line Tools (`swift`) and Python 3.9+.

```sh
./install.sh
```

This generates `providers/registry.json`, builds and installs `/Applications/AgentHub.app`, sets up `~/.local/bin/agenthub`, syncs the Antigravity plugin, and runs `agenthub doctor`.

## CLI Highlights

```sh
agenthub doctor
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
- `hub/` — Python 3.9+ zero-dep orchestration engine (`providers.py`, `pricing.py`, `worktree.py`, `adapters.py`, `telemetry.py`, `orchestrator.py`, `server.py`, `mcp_server.py`, `cli.py`, `db.py`, `events.py`).
- `hub/web/` — Zero-build modular offline Cockpit (`index.html` + `assets/tokens.css`, `app.css`, `api.js`, `worktree.js`, `ui.js`, `app.js`).
- `tests/fixtures/` — Synthetic golden logs for Swift and declarative providers (zero personal data).
