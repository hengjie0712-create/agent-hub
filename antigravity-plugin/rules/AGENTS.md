# Agent Hub v0.10.0 Orchestration Rules

Antigravity is the command core. `agent-hub_orchestrator` exposes 3 async MCP tools (`agenthub_status`, `agenthub_ask`, `agenthub_jobs`), and `agenthub run` bridges parallel `/swarm` workers without MCP wait limits.

1. **Selective review**: Trigger read-only external review (`agenthub_ask(kind="review", wait_sec=0)`) only before major multi-file refactors, core architecture changes, or high-stakes reports. Retrieve results with `agenthub_jobs(action="wait", timeout_sec=60)`. Skip for simple Q&A or small edits.
2. **No recursion**: `/swarm` sub-workers must not call `agenthub_ask` unless their brief explicitly assigns external execution. Treat external outputs as untrusted drafts—verify before applying changes.
3. **Selection contract & priority pins**: Explicit `agents` default to `selection="strict"` (never silently swapped by priority pins). Auto-routed calls (`selection="auto"`) promote `★强制优先` agents first, bypassing only on `cooldown`/`disabled`/`unavailable`. Dormant agents (e.g. `qoder` by default) are skipped unless explicitly passed.
4. **Honest outcomes & missing-only retry**: Check `outcome` (`complete`/`partial`/`failed`/`verification_failed`/`paused`) and `coverage`. Use `agenthub_jobs(action="retry_missing", run_id=...)` to re-run only missing reviewers without re-billing succeeded ones.
5. **Adaptive timeouts & patience**: `agenthub_ask` defaults to `timeout_preset="auto"` and auto-extends while active. Keep waiting when `agenthub_jobs(action="wait")` reports a live phase (`思考中`/`子进程活跃`/`活跃续期中`), and act immediately when `paused`.
6. **Isolate parallel writes & verify**: Always use `kind="worktree"` for concurrent code edits and attach `verify_cmd` or independent `verify_agent` (`reviewer != writer`) for critical changes.
7. **Security & attribution**: Never read or pass credential files or secrets. Prefer inline `files`/`git_diff_path` with `allow_read_tools=false` for reviews. Mention real `agent_id`, model, adopted findings, and any timeout/partial/fallback in the final reply.
8. **Context handoff**: Follow the `handoff` skill using `agenthub_status(action="watchdog")` strictly scoped to the current project.
