---
name: handoff
description: Seamless Antigravity context handoff via Agent Hub Context Sidecar. Use when the user types `/handoff`, says "接着上次做", "续接", "读取交接单" in a fresh window, or says "帮我交接开新窗" / "换新窗口继续" in a heavy window.
---

# Context Handoff (Agent Hub Sidecar)

## Mode A — 在新窗口中无缝续接（零复制粘贴）

当用户在**新窗口**里输入 `/handoff` 或说「接着上次做 / 读取交接单」时：

1. 调用 `agenthub_status(action="watchdog", project_path="<当前工作区绝对路径>")`（保持项目隔离，不随意跨项目混读）。
2. 按以下优先级选择交接单：
   - **同项目最近一键交接（输出含 `🎯 最近一键交接目标`）**：直接用 `read_file` 读取该交接单，无需让用户在多份交接单中二次选择；用 3 条以内简短要点确认「当前目标、已定决策、待办」，然后直接执行或响应用户本句问题。
   - **跨工作区最近一键交接（输出含 `⚠️ 检测到最近一键交接（跨工作区）`）**：
     - 如果用户本句问题与该一键交接目标主题相符，或用户只输入了裸 `/handoff` 且当前工作区交接单明显不相关：**优先读取该一键交接目标的 `HANDOFF.md`**，在回复开头用一句话明确提醒用户「检测到你刚在 Agent Hub 对 `<目标项目>` 点了一键交接，当前窗口位于 `<当前项目>`，已按你的交接意图读取目标交接单」（只读排查可直接回答；若需修改目标项目文件则提醒切回目标工作区）。
     - 如果无法判断用户是要续接跨工作区的刚点击目标，还是当前工作区的历史任务：简洁列出两项（`1. 刚一键交接的 <目标项目 / 标题>`、`2. 当前工作区的 <当前项目 / 标题>`）请用户确认后再读取。
   - **无最近一键交接记录**：从当前项目 `handoff_ready`（有 `HANDOFF.md` 路径）且最近更新的会话中选择：
     - **只有 1 份近期交接单**（或有明确唯一最新交接单）：立即用 `read_file` 读取该 `HANDOFF.md`，用 3 条以内简短要点确认「当前目标、已定决策、待办」，然后**直接开始执行第 6 节「建议新窗口首句执行动作」**。
     - **有多份近期不同任务的交接单**：简洁列出标题、更新时间、接力层级（编号 `1` / `2` / ...），请用户选定后再读取。
     - **还没有交接单**：说明当前项目下尚未生成交接单，并告知可在 Agent Hub Cockpit 的「上下文看门狗」中点「立即压缩」。

## Mode B — 在变重/卡顿的旧窗口里自动开新窗交接

当用户在**当前旧窗口**里说「帮我交接开新窗 / 换新窗口继续」时：

1. 调用 `agenthub_status(action="watchdog", conversation_id="$ANTIGRAVITY_CONVERSATION_ID")` 获取当前会话的 `handoff_path`。
   - 若尚未生成或进度已大幅滞后，先用 `run_command` 运行 `agenthub watchdog compress "$ANTIGRAVITY_CONVERSATION_ID"` 生成最新交接单。
2. 调用 Antigravity 内置的 `ConversationService/CreateConversation`（参见 `conversations` skill，使用当前进程自己的 `ANTIGRAVITY_LS_ADDRESS` / `ANTIGRAVITY_CSRF_TOKEN` / `ANTIGRAVITY_PROJECT_ID`），在同一项目下创建一个干净新窗口：
   - `title`: `"续接: <原窗口标题>"`
   - `prompt`: `[{"text": "请先完整阅读交接单 `<handoff_path>`，确认当前目标、已定决策、改动清单与未完待办后，直接从第 6 节「建议新窗口首句执行动作」继续推进。"}]`
3. 把新窗口标题与交接单路径回复给用户，提示直接切过去继续即可。
