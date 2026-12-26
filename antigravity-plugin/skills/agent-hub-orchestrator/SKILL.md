---
name: agent-hub-orchestrator
description: Orchestrate Antigravity alongside installed local AI agent CLIs (built-in 7 + declarative OpenCode ACP v1, Gemini CLI, Aider, Ollama, and custom Manifest v2 providers) with a 3-tool async MCP server, full Git worktree lifecycle, independent verification harness, cost/pace telemetry, /v1/limits API, bilingual EN/ZH Cockpit, and /swarm parallel execution.
---

# Agent Hub v0.10.0 Orchestrator Workflow

## 3-Tool Async MCP Surface

| Tool | Purpose | Key Parameters |
|---|---|---|
| `agenthub_status` | Inspect fleet tiers/health/quotas/cost/pace, switch default model/effort/MiniMax advisor, pin/unpin priority dispatch, toggle dormant state, set quota preset, clear cooldown, or open Cockpit | `action`: `overview` / `watchdog` / `set_model` / `set_priority` / `set_dormant` / `set_quota_preset` / `clear_cooldown` / `open_studio`; `agent_id`, `model`, `effort`, `advisor`, `priority`, `dormant`, `quota_preset` |
| `agenthub_ask` | Launch async delegation, review, multi-round roundtable, isolated git worktree edit, or follow-up (with Manifest v2 / ACP v1 transport, strict `selection`, adaptive timeouts, and independent `verify_cmd` / `verify_agent`) | `prompt`, `kind` (`delegate`/`review`/`roundtable`/`worktree`/`write`), `task_type`, `agents`, `exclude_agents`, `selection` (`strict`/`prefer`/`auto`), `models`, `verify_cmd`, `verify_agent`, `wait_sec` (default `0`, max `110`), `timeout_preset` (`auto`/`fast`/`relaxed`), `auto_fallback` |
| `agenthub_jobs` | Wait for (compact summary by default), summarize, retry missing reviewers, list, inspect, pause, resume, steer, or cancel runs | `action`: `wait` / `summary` / `retry_missing` / `list` / `detail` / `pause` / `resume` / `steer` / `cancel`; `run_ids`, `run_id`, `compact`, `return_when` (`all`/`any`), `timeout_sec` (max `110`) |

## Dynamic Providers (Manifest v2 + ACP v1), Worktrees & Verification CLI

- All 11 providers (7 built-in + `opencode` ACP v1 pilot, `gemini`, `aider`, `ollama`) load from `providers/*.json` (`schema_version: 1` or `2`) and user drop-ins under `~/.agenthub/providers/`.
- Manage providers: `agenthub provider list` / `validate` / `init <id>`.
- Manage isolated Git worktrees & acceptance gates: `agenthub worktree list` / `diff <wt_id>` / `verify <wt_id> --cmd "pytest -q"` / `merge <wt_id> --require-verified [--squash]` / `discard <wt_id>` / `prune`.
- Retry only missing reviewers: `agenthub retry-missing <run_id>`.
- Zero-cost offline demo: `agenthub demo`.
- Query read-only limits & cost/pace estimates: `agenthub limits --json` or `GET http://127.0.0.1:17890/v1/limits`.

## Parallel `/swarm` Execution via `agenthub run`

```sh
agenthub run --agent codex --mode readonly --selection strict --cwd . "Audit error handling and tests"
agenthub run --agent zcode --mode worktree --cwd . --verify-cmd "pytest -q" "Implement idempotency guard"
```
