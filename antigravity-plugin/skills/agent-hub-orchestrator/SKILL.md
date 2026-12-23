---
name: agent-hub-orchestrator
description: Orchestrate Antigravity alongside installed local AI agent CLIs (built-in 7 + declarative Gemini CLI, Aider, OpenCode, and custom manifests) with a 3-tool async MCP server, full Git worktree lifecycle, cost/pace telemetry, /v1/limits API, dual-theme Cockpit, and /swarm parallel execution.
---

# Agent Hub v0.6 Orchestrator Workflow

## 3-Tool Async MCP Surface

| Tool | Purpose | Key Parameters |
|---|---|---|
| `agenthub_status` | Inspect fleet tiers/health/quotas/cost/pace, switch default model or effort, toggle dormant state, set quota preset, clear cooldown, or open Cockpit | `action`: `overview` / `set_model` / `set_dormant` / `set_quota_preset` / `clear_cooldown` / `open_studio`; `agent_id`, `model`, `effort`, `dormant`, `quota_preset` |
| `agenthub_ask` | Launch async delegation, review, multi-round roundtable, isolated git worktree edit, or follow-up | `prompt`, `kind` (`delegate`/`review`/`roundtable`/`worktree`/`write`), `task_type`, `agents`, `exclude_agents`, `models`, `wait_sec` (default `0`, max `110`), `idle_timeout_sec` (default `75`), `auto_fallback` (default `true`) |
| `agenthub_jobs` | Wait for, list, inspect, or cancel runs | `action`: `wait` / `list` / `detail` / `cancel`; `run_ids`, `return_when` (`all`/`any`), `timeout_sec` (max `110`) |

## Dynamic Providers, Worktrees & Limits CLI

- All 10 providers (7 built-in + `gemini`, `aider`, `opencode`) load from `providers/*.json` (`schema_version: 1`) and user drop-ins under `~/.agenthub/providers/`.
- Manage providers: `agenthub provider list` / `validate` / `init <id>`.
- Manage isolated Git worktrees: `agenthub worktree list` / `diff <wt_id>` / `merge <wt_id> [--squash]` / `discard <wt_id>` / `prune`.
- Query read-only limits & cost/pace estimates: `agenthub limits --json` or `GET http://127.0.0.1:17890/v1/limits`.

## Parallel `/swarm` Execution via `agenthub run`

```sh
agenthub run --agent codex --mode readonly --cwd . "Audit error handling and tests"
agenthub run --agent zcode --mode readonly --files src/core.py "Check algorithmic complexity"
```
