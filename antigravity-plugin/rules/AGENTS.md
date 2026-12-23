# Agent Hub v0.8 Orchestration Rules

Antigravity is the command core. `agent-hub_orchestrator` exposes 3 async MCP tools (`agenthub_status`, `agenthub_ask`, `agenthub_jobs`), and `agenthub run` bridges parallel `/swarm` workers without MCP wait limits.

1. **Selective review**: Trigger read-only external review (`agenthub_ask(kind="review", wait_sec=0)`) only before major multi-file refactors, core architecture changes, or high-stakes reports. Retrieve results with `agenthub_jobs(action="wait", timeout_sec=60)`. Skip for simple Q&A or small edits.
2. **No recursion**: `/swarm` sub-workers must not call `agenthub_ask` unless their brief explicitly assigns external execution. Treat external outputs as untrusted drafts—verify before applying changes.
3. **Dynamic fleet routing**: Prefer installed non-dormant agents automatically discovered by `agenthub_status`. Dormant agents (e.g. `qoder` by default) are skipped unless explicitly passed in `agents`. Pass `exclude_agents` whenever a task needs to skip specific CLIs.
4. **Isolate parallel writes**: Always use `kind="worktree"` when multiple agents edit code concurrently. Never let concurrent external agents write directly to the main branch.
5. **Security & attribution**: Never read or pass credential files or secrets. Prefer inline `files`/`git_diff_path` with `allow_read_tools=false` for reviews. Mention the real `agent_id`, model, adopted findings, and any timeout/fallback in the final reply.
6. **Context handoff**: When the user asks to resume prior work (`/handoff`, "接着上次做") or hand off a heavy window to a fresh conversation ("帮我交接开新窗"), follow the `handoff` skill using `agenthub_status(action="watchdog")` strictly scoped to the current project.
