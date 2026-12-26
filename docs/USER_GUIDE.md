# Agent Hub v0.9.0 使用说明书

> 面向 **macOS 14+ / Antigravity** 开发者的本地多 AI Agent **桌面精灵伴侣 + 可观测与受控协同驾驶舱**：单击桌宠即可轻聊或甩出低成本后台慢跑任务，并基于脱敏的跨工具聊天记忆获得定期主动反馈；菜单栏图标继续承载 `总览 / 会话 / 用量` 监控与双栏工作台。

---

### v0.9.0 新增：桌面精灵伴侣、跨工具记忆主动反馈与工程化加固
- **桌宠职责拆分（单击轻聊 vs 菜单栏监控）**：
  - **单击桌面精灵**：弹出原生毛玻璃 **`Companion 伴侣浮窗`**（`对话 / 洞察 / 设置`），支持中文输入法、钉住不自动收起、**省钱自动路由**（优先本地 `Ollama` 或 Flash 档位并带每日预算硬顶）、`轻聊 / 后台慢跑 / 循环` 模式无缝切换，后台任务完成后自动冒泡汇报。
  - **菜单栏图标**：保留 `总览 / 会话 / 用量` 只读监控面板；双击桌宠仍打开双栏工作台。
- **跨 Agent 脱敏记忆与主动反思**：后台增量只读索引 Antigravity / Claude / Codex / WorkBuddy / ZCode / MiniMax / Qoder / Hub 历史记录（SQLite FTS5 + `redact_secrets` 脱敏 + 按 Agent 隐私开关与项目排除），定期产出 4 类主动洞察（`遗忘线头` / `重复踩坑` / `成本优化` / `跨工具关联`），支持全屏勿扰、每日上限、`👍 / 少推` 偏好收敛与一键「交给后台跑」。
- **工程化加固**：单一 `VERSION` 源、轮转脱敏日志（`~/Library/Logs/AgentHub/daemon.log`）、一键导出诊断包（`agenthub diagnostics --export`）、`schema_migrations` 迁移表与锁重试、`runtime.json` 版本校验重启与端口冲突回退、可选内置独立 Python 运行时（`AGENTHUB_BUNDLE_PYTHON_DIR`）、开机自启（`SMAppService`）、自定义全局快捷键、Sparkle `appcast-snippet.xml` 与 Python↔Swift `--contract-test` 契约测试。
- **CLI 新命令**：`agenthub companion ask|bg|economy|threads`、`agenthub memory index|search|clear`、`agenthub proactive run|list`、`agenthub diagnostics [--export]`。

### v0.8.1 新增：看门狗降噪调优、Cockpit 链路梳理与成员专属角色指导
- **看门狗活跃置顶与自动归档**：按「活跃中 → 最近对话时间」排序，默认仅展示最近 3 个窗口（其余折叠）；超过 `3` 天（可调 `1–30` 天）无新对话自动归档并停止追踪/压缩；默认阈值调优为 **`黄灯 300K / 红灯 400K`**，仅在红灯时触发系统提醒与后台自动压缩（可通过 `agenthub watchdog config --archive-days N` 或 Cockpit `⚙ 设置` 修改）。
- **概览 ↔ 消息板链路清晰化**：顶栏移除任务切换器，页头按当前标签动态显示；概览展示「看门狗 + 最近调度任务 + 团队速览」，点击任意任务卡片直达消息板，并在消息板顶部固定上下文条（含任务下拉切换器、进度与原始指令预览）。
- **可折叠 `COMMAND CORE` 与增强 `ACTIVE FLEET` 侧栏**：`COMMAND CORE` 支持折叠记忆；主力成员卡直接展示模型/强度、角色、官方/估算口径微标、今日/7天用量与 `MD` 专属指导标记。
- **成员专属角色预设与 Markdown 指导**：在 `成员` 页提供 8 个预设角色标签、自定义角色名与 Markdown 指导编辑器/预览，保存至 `budgets.system_prompt` 并在调度该成员时自动前置注入（不影响后台看门狗压缩器）。

### v0.8.0 新增：上下文看门狗 / `/handoff` 交接与本地 API 安全门禁
- **上下文看门狗 & 增量脱敏交接单**：后台只读增量追踪 Antigravity `transcript.jsonl`（inode + offset），对高水位/高延迟会话按黄灯/红灯滞回告警，并按项目隔离生成 `HANDOFF.md`（支持外置 CLI 压缩与本地规则降级、敏感信息脱敏、接力链追踪）。
  - CLI：`agenthub watchdog status`、`agenthub watchdog compress <conv_id> [--full]`、`agenthub watchdog handoff <conv_id> --copy --open`
  - MCP：`agenthub_status(action="watchdog", project_path="<工作区路径>")`（升级后需重载 Antigravity MCP 或重启 Antigravity 以刷新工具 Schema）
- **本地 HTTP 安全门禁 (`~/.agenthub/auth.token`)**：服务启动时自动生成 `0600` 权限随机 Token，并通过 `<meta name="agenthub-token">` 注入 Cockpit 页面；除 `/api/health`、`/v1/limits`、静态资源与图标外，所有 `/api/*` 请求均需携带 `X-AgentHub-Token`（或 `Authorization: Bearer`；SSE 支持 `?token=`），并严格校验 `Host` / `Origin` / `Sec-Fetch-Site` 及 `POST` 请求的 `Content-Type: application/json`。
- **SSE `Last-Event-ID` 断点续传**：重连时支持通过 `Last-Event-ID` 请求头或 `?last_event_id=` 参数补发遗漏的 SQLite 事件。

### v0.7.0 新增：单 Agent 长程任务 / Loop、跨进程 SSE 与 Swarm 四标签页
- **双模式长跑**：在 Cockpit 点击右上角 **`+ 新建任务 (⌘K)`**（或左侧栏任意 Agent 行悬停 `⚡`），可锁定单个 Agent 选择：
  - **长程单次 (`--long-run`)**：解除只读 8 轮限制、最长 `12 小时`、独立脱机后台进程（关窗口/重启 MCP 不中断），心跳自动续期不再触发 15 分钟误杀。
  - **持续循环 (`--loop`)**：支持最大轮次 (`1–100`)、轮间间隔、完成停止词 (`--stop-marker`) 与最低剩余额度自动暂停保护 (`--min-quota`)，以及 `pause` / `resume` / 中途注入纠偏 (`steer`)。
- **CLI 控制命令**：`agenthub ctl pause <run_id>`、`agenthub ctl resume <run_id>`、`agenthub ctl steer <run_id> -m "纠偏指令"`。
- **Swarm 混合双栏四标签页**：右侧画布重构为 **`概览 / 消息板 / 成员 / 关系图`**（快捷键 `1` / `2` / `3` / `4`），内置零依赖 Markdown 渲染与动态 SVG 粒子流拓扑图。
- **SQLite 跨进程事件总线**：独立后台 `_worker`、MCP 和 CLI 发起的任务均可实时推送到 `SSE Live` 界面。

---

## 一、产品定位与核心架构

Agent Hub v0.8.1 采用 **原生 Swift 菜单栏应用 + 零依赖 Python 3.9+ 编排引擎** 的双运行时架构：只读各应用的本地记录，不读取账号凭据、不调用私有计费接口，所有数据与控制台均保留在本机 `127.0.0.1`。

```mermaid
flowchart LR
    subgraph Local["本地 Agent 日志 / CLI (10 个 Provider)"]
        BuiltIn["7 个内置: Antigravity / ZCode / WorkBuddy / MiniMax / Codex / Claude / Qoder"]
        Decl["3 个声明式生态: Gemini CLI / Aider / OpenCode (+ 用户热加载)"]
    end
    subgraph Swift["原生 Swift (macOS Menu Bar + Dock)"]
        App["AgentHub.app (菜单栏浮层 + StudioWindow WKWebView)"]
        Snap["native-snapshot.json (原子写 · 跨进程 <1ms 快路径)"]
    end
    subgraph Py["零依赖 Python 3.9+ 引擎 (hub/)"]
        Orch["编排 / 路由 / Worktree / Pricing & Pace"]
        DB["~/.agenthub/hub.db (SQLite WAL)"]
        HTTP["HTTP + SSE + /v1/limits (127.0.0.1:17890)"]
        MCP["3 工具异步 Stdio MCP (agenthub-mcp)"]
    end
    AG["Antigravity (Command Core)"]
    Local --> Swift
    Swift --> Snap
    Snap --> Orch
    Local --> Orch
    Orch --> DB
    Orch --> HTTP
    AG <--> MCP
    MCP --> Orch
    HTTP <--> App
```

### 核心特性一览
- **即插即用混合舰队**：内置 7 个 + 声明式生态 3 个（共 10 个 Provider），自动探测本机已安装 CLI，未安装的静默收纳于底部生态抽屉并附一键复制安装命令。
- **双口径统一额度 + 成本/速率估算**：明确区分 `官方实时`（Antigravity / Codex）与 `套餐估算`（其余 8 家），并附 USD 公开单价参考估算与消耗节奏 / 触顶倒计时预测。
- **极简 3 工具异步 MCP + `/swarm` 桥接**：`wait_sec=0` 默认立即返回 `run_id`，`110s` 单次等待上限规避 180s MCP 超时；长任务/并发任务可通过 `agenthub run` 直调。
- **受控交付闭环**：`worktree`/`write` 派发前触发 **30s HITL 人工确认条**；隔离 Git Worktree 支持失败自动回滚、Cockpit 内嵌 Diff 审查、合并 / Squash（冲突自动中止）、丢弃与 `prune` 清理。
- **离线模块化双主题 Cockpit**：支持 **亮色 / 暗色（matte-graphite）/ 跟随系统** 三态切换并联动原生窗口外观。

---

## 二、安装、首次启动与自检

### 1. 环境要求
- **系统**：macOS 14.0+（Apple Silicon / Intel 双架构路径兼容）
- **工具链**：Xcode Command Line Tools（`swift`）
- **运行时**：Python 3.9+（纯标准库，无需 `pip install` 任何第三方包）

### 2. 一键安装
在项目根目录执行：

```sh
./install.sh
```

若希望安装后不抢占前台焦点（推荐在自动化/后台场景使用）：

```sh
AGENTHUB_INSTALL_BACKGROUND=1 ./install.sh
```

安装脚本会自动完成 4 步：
1. 校验并生成 `providers/registry.json`，构建并安装 `/Applications/AgentHub.app`（同时打包 `hub/` 与 `providers/`）。
2. 生成 `~/.local/bin/agenthub` 动态 CLI 启动器。
3. 同步 Antigravity 插件到 `~/.gemini/config/plugins/agent-hub/`。
4. 自动执行 `agenthub doctor` 输出舰队诊断报告。

> 请确保 `~/.local/bin` 在你的 `PATH` 中，之后即可在任意终端直接运行 `agenthub`。

### 3. 首次诊断与 ZCode CLI 独立登录
```sh
agenthub doctor
agenthub provider validate
```

- **ZCode 特别说明**：ZCode 无头 CLI 使用独立配置目录 `~/.local/share/zcode-cli`，**无法复用桌面版登录态**。首次启用需在终端执行一次：
  ```sh
  zcode login bigmodel
  ```
  在浏览器完成授权后，`agenthub doctor` 中的 ZCode 状态即会变为 `ready`。请勿手动修改或指向桌面版 `~/.zcode/v2/` 目录下的凭据文件。

---

## 三、桌面交互指南

### 1. 菜单栏常驻图标与快捷浮层
菜单栏使用单色 18×18pt 模板图标，标题徽标实时反映舰队态势：

| 徽标样式 | 含义 |
| :--- | :--- |
| `⚡N` | 当前有 **N** 个外部调度任务正在执行中 |
| `⚠N` | 有 Agent 处于冷却/限流状态（数字为当前就绪外部 CLI 数） |
| `●N` | 舰队正常待命，**N** 个主力外部 CLI 就绪 |
| 无后缀 | 暂无就绪外部 CLI 或后台服务未连接 |

- **左键点击 / `⌥Space`**：打开快捷浮层（`440×660`），包含 3 个标签页：
  - **总览**：顶部 Antigravity 主控核心横幅、主力舰队双列卡片（Working 优先排序）、最近调度任务。
  - **会话**：跨应用检索历史会话标题、项目或应用名，支持直达/切换对应应用。
  - **用量**：按 `今日` / `近 7 天` / `近 30 天` / `累计` 四周期查看 Token、缓存命中率与积分统计。
- **右键点击**：快捷菜单（打开工作台窗口 `⌘O` / 打开快捷浮层 / 刷新 `⌘R` / 退出 `⌘Q`）。

### 2. 双栏 Cockpit 工作台
可通过菜单栏图标右上角窗口按钮、`⌘O`、点击 Dock 图标，或浏览器直接访问 `http://127.0.0.1:17890/` 打开：

- **顶部命令栏**：
  - 品牌标识与版本（`Agent Hub v0.6`）。
  - **快速派发栏**：选择派发模式（`delegate` / `review` / `roundtable` / `worktree` / `write`），输入指令按回车即派。
  - **实时配额与成本胶囊**（窗口宽度 `>1024px` 时自动展开）：显示核心实时窗口余量与今日估算花费 `今日 $... (est)`。
  - **三态主题切换**：`亮色` / `暗色` / `系统`（自动持久化到 `localStorage`，并通过桥接联动原生 `StudioWindow` 窗口外观与底色）。
  - **连接指示器**：`SSE Live`（实时事件流已连接）或 `轮询兜底`（活跃任务时自动以 `2s` 短轮询补偿，空闲时 `30s` 兜底）。
- **左侧三级舰队侧栏（固定 `268px`）**：
  - `COMMAND CORE`：`Antigravity` 主控核心。
  - `ACTIVE FLEET`：已安装且未休眠的主力外部 Agent，**正在执行的任务自动置顶**。
  - `DORMANT / ECOSYSTEM`（可折叠）：按需休眠（如默认 `Qoder CN`）与未安装生态工具（如 `Claude Code`、`Gemini CLI`、`Aider`、`OpenCode`），点击即可查看并复制安装命令。
- **右侧主画布**：
  - **Swarm Live Monitor**：任务切换下拉框、运行状态徽标与取消按钮；每条泳道展示角色、模型、耗时、实时流式输出（支持展开全文）以及 Worktree 操作按钮；底部**持久追问栏**独立于刷新容器，实时刷新不会清空正在输入的追问。
  - **Selected Agent Inspector**：
    - 顶部操作：`连通测试`、`移至休眠` / `唤醒至主力`、`预算/角色`（弹窗配置启用状态、分层、日/周 Token 与月积分软上限、默认角色视角）；冷却时显示倒计时横幅与`解除冷却`按钮。
    - 内联下拉：**模型 (Model)**、**思考强度 (Effort)**、**套餐额度预设**（官方实时窗口自动禁用预设下拉）。
    - **统一额度视图卡片**：显示剩余百分比、额度来源徽标（`官方实时` / `套餐估算`）、消耗节奏徽标（`pace`）、各实时窗口进度条、Token/积分汇总与估算成本（`est`）。

### 3. 快捷键总表

| 快捷键 | 作用 |
| :--- | :--- |
| `⌥Space` | 全局呼出 / 收起菜单栏快捷浮层 |
| `⌘O` | 打开 Cockpit 双栏工作台窗口 |
| `⌘R` | 强制刷新全部状态、CLI 探测与配额 |
| `⌘W` | 关闭当前浮层或隐藏工作台窗口（应用继续常驻菜单栏与 Dock） |
| `Esc` | 层级关闭：优先关闭 HITL 确认条 → Worktree Diff 弹窗 → 预算弹窗 → 隐藏窗口 |
| `⌘Q` | 退出 Agent Hub 及其拉起的本地 `hub serve` 守护进程 |

---

## 四、多 Agent 协作模式与安全护栏

### 1. 五种派发模式对照

| 模式 (`kind`) | 执行权限 | 默认行为与适用场景 |
| :--- | :--- | :--- |
| `delegate` | 只读（按需开只读文件工具） | 将子任务异步委派给 1 个或指定多个健康 Agent，失败且无输出时支持 `auto_fallback` 自动备援。 |
| `review` | 只读 | 独立审查代码、计划或 Git Diff，强制按「致命问题 / 改进建议 / 盲区风险 / 总体结论」四节输出。 |
| `roundtable` | 只读 | 1–3 轮圆桌共创（R1 独立提案 → R2 交叉互评 → R3 综合收敛蓝图），避免单模型回音室。 |
| `worktree` | 隔离写入 | 在 `<project>/.agenthub-worktrees/<run_id>-<agent>` 创建独立目录与 `agenthub/<run_id>/<agent>` 分支，适合多 Agent 并行改代码。 |
| `write` | 直接写入 | 仅限**单个 Agent** 直接修改目标目录（触发 HITL 确认）。 |

> 注意：`worktree` 仅隔离 Git 工作目录与分支，不构成操作系统级权限沙箱；派发前请确认目标目录为可信本地 Git 仓库。

### 2. HITL 人工确认条（`worktree` / `write` 专属）
在 Cockpit 顶部栏选择 `worktree` 或 `write` 并提交任务时，界面会先展开琥珀色 **HITL 确认条**（不立即执行）：
- 显示即将执行的模式与指令摘要，提供可选的「项目 Git 目录路径」输入框。
- **30 秒倒计时**：超时未确认自动取消并提示。
- 三种决策：**`批准执行`**（按原模式启动）、**`改只读执行`**（安全降级为 `delegate`）、**`取消`**。

### 3. Git Worktree 完整生命周期
所有隔离工作树都会持久化记录在 `hub.db` 的 `worktrees` 表中：
1. **原子创建与回滚**：多 Agent 创建期间若任意一个失败，已创建的目录与分支会自动回滚清理。
2. **Diff 审查**：在泳道点击 **`查看 Diff`** 弹出语法着色差异弹窗（展示领先提交数、变更文件列表、统一 Diff），或运行 `agenthub worktree diff <wt_id>`。
3. **合并 / Squash**：点击 **`合并`**（`--no-ff`）或 **`Squash`**（`--squash`）。系统会先检查主仓库是否有未提交改动；若发生合并冲突，会**自动执行 `git merge --abort` 回滚主仓库**并返回冲突说明。
4. **丢弃与清理**：点击 **`丢弃`** 移除目录与分支并标记 `discarded`；或定期运行 `agenthub worktree prune --project <path> [--dry-run]` 清理已合并、已失败及磁盘上的孤儿目录。

---

## 五、10 个支持生态、额度口径与成本估算

### 1. 支持的 Agent 清单

| Agent | `id` | 适配器 | 默认分层 | 额度来源 | 典型安装命令 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Antigravity** | `antigravity` | `builtin` | `core`（主控） | 官方实时（`agy usage`） | 安装 Google Antigravity 并确保 `agy` 可用 |
| **ZCode** | `zcode` | `builtin` | `active` | 套餐预设（`lite-14e` / `std-28e` / `max-60e`） | 配置 `~/.local/bin/zcode` 后 `zcode login bigmodel` |
| **WorkBuddy** | `workbuddy` | `builtin` | `active` | 套餐预设（`std-1000` / `pro-2000` / `max-5000` 积分） | 安装 WorkBuddy 或 `codebuddy` CLI |
| **MiniMax Code** | `minimax` | `builtin` | `active` | 套餐预设（`lite-3e` / `std-8e` / `pro-18e`） | 安装 MiniMax Code 或 `mcode` CLI |
| **ChatGPT · Codex** | `codex` | `builtin` | `active` | 官方实时（5h / 周窗口） | `npm install -g @openai/codex` |
| **Claude Code** | `claude` | `builtin` | `active` | 套餐预设（`pro-3e` / `max5-10e` / `max20-30e`） | `npm install -g @anthropic-ai/claude-code` |
| **Qoder CN** | `qoder` | `builtin` | `dormant`（默认休眠） | 套餐预设（`std-500` / `pro-1000` / `max-3000` 积分） | 安装 Qoder CN 或 `qoderclicn` CLI |
| **Gemini CLI** | `gemini` | `declarative` | `active` | 套餐预设（`free-50m` / `pro-3e`） | `npm install -g @google/gemini-cli` |
| **Aider** | `aider` | `declarative` | `active` | 套餐预设（`std-50m` / `pro-2e`） | `pip install aider-chat` |
| **OpenCode** | `opencode` | `declarative` | `active` | 套餐预设（`std-1e` / `pro-5e`） | `brew install anomalyco/tap/opencode` |

### 2. 口径边界说明（重要）
- **Token 归一化口径**：所有适配器统一 `input` = **未走缓存的输入**，`reasoning` 计入 `output` 不重复累加。`python3 scripts/check-usage.py` 验证的 `0 mismatch(es)` 表示 **Swift 原生读取器与独立 Python 重读器在本地日志口径上完全一致**，并不等同于厂商后台真实账单。
- **套餐估算 vs 官方实时**：仅 `Antigravity` 与 `Codex` 显示 `官方实时` 剩余窗口；其余 8 家显示基于本地用量与用户所选套餐预设计算的 `套餐估算`。
- **USD 参考成本 (`costEstimate`)**：按 `hub/pricing.py` 内置公开模型参考单价估算（区分 input / cached / cacheWrite / output），界面标注 `(est)` 与免责提示「基于公开模型单价估算，非厂商官方账单」。
- **消耗节奏 (`pace`)**：
  - 官方窗口：显示 `消耗节奏 <N>x · <倒计时> 后重置`。
  - 套餐预算：基于 `今日 60% + 近 7 天日均 40%` 加权燃烧速率估算预计触顶时间或周期内富余度（`calm` / `elevated` / `hot` / `critical`）。

---

## 六、在 Antigravity 中协同使用

### 1. 3 工具异步 MCP
插件安装在 `~/.gemini/config/plugins/agent-hub/`，暴露 3 个精简工具：

| 工具名 | 作用 | 常用参数 |
| :--- | :--- | :--- |
| `agenthub_status` | 查看总览/额度/成本/速率、切模型与强度、切换休眠、改套餐预设、清冷却、打开工作台 | `action`: `overview` / `set_model` / `set_dormant` / `set_quota_preset` / `clear_cooldown` / `open_studio` |
| `agenthub_ask` | 异步发起委派、复核、圆桌、隔离改动或续轮追问（默认 `wait_sec=0` 立即返回 `run_id`） | `prompt`, `kind`, `task_type`, `agents`, `exclude_agents`, `include_dormant`, `models`, `files`, `git_diff_path`, `followup_run_id`, `wait_sec`（上限 `110`） |
| `agenthub_jobs` | 等待、列出、查看详情或取消任务 | `action`: `wait` / `list` / `detail` / `cancel`; `run_ids`, `return_when` (`all`/`any`), `timeout_sec`（上限 `110`） |

**常见用法提示**：
- 临时排除某个 Agent：`exclude_agents=["codex"]`。
- 单次任务覆盖模型/推理强度：`models={"zcode": "GLM-5.3$max"}`。
- 代码审查推荐传入 `files` 或 `git_diff_path` 并保持 `allow_read_tools=false`，既快又减少不必要工具调用。
- 默认情况下处于 `dormant`（休眠）的 Agent 不参与自动路由；显式传 `agents=["qoder"]` 或 `include_dormant=true` 即可唤起。

### 2. `/swarm` 并行桥接（无 180s 超时限制）
在 Antigravity `/swarm` 中，子 Worker 可直接通过命令行调用 `agenthub run`，绕开 MCP 等待上限，任务记录仍会写入 `hub.db` 并在菜单栏 `⚡N` 与 Cockpit 展示：

```sh
agenthub run --agent zcode --mode readonly --files hub/core.py "审查核心算法复杂度"
agenthub run --agent codex --mode readonly --cwd . "检查边界条件与测试覆盖"
agenthub run --agent auto --task-type frontend --mode readonly "评审 UI 交互"
```

---

## 七、CLI 全命令速查表

`agenthub` 共提供 **13 个顶层子命令**：

| 命令 | 说明 | 示例 |
| :--- | :--- | :--- |
| `serve` | 启动本地 HTTP / SSE / Cockpit 服务 | `agenthub serve --host 127.0.0.1 --port 17890` |
| `mcp` | 以 Stdio 模式启动 MCP Server | `agenthub mcp` |
| `overview` | 查看全部 Provider 分层、健康分、模型与额度 | `agenthub overview --force --json` |
| `doctor` | 诊断全部 Provider 安装状态、CLI 版本与提示 | `agenthub doctor` |
| `test` | 对指定 Provider 执行只读连通性测试 | `agenthub test zcode` |
| `limits` | 输出与 `/v1/limits` 一致的额度/成本/速率快照 | `agenthub limits --tier active --json` |
| `provider` | 管理声明式插件（`list` / `validate` / `init`） | `agenthub provider init mybot --binary mybot` |
| `worktree` | 管理隔离工作树（`list` / `diff` / `merge` / `discard` / `prune`） | `agenthub worktree merge wt_xxx --squash` |
| `run` | 同步执行单任务并写入 `hub.db`（供 `/swarm` 并行调用） | `agenthub run --agent codex "总结目录结构"` |
| `models` | 查看或设置各 Agent 默认模型规格（MiniMax 支持 `+advisor` / `--advisor` 顾问模式） | `agenthub models set minimax "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4"` |
| `roundtable` | 发起多 Agent 多轮圆桌共创 | `agenthub roundtable --title "方案" --topic "重构策略" --rounds 2` |
| `dispatch` | 派发单/多 Agent 任务 | `agenthub dispatch --title "审查" --agents zcode,codex --prompt "..."` |
| `runs` | 查看历史任务列表或指定任务详情 | `agenthub runs run_xxxxxxxxxx --json` |

---

## 八、插件扩展与本地 `/v1/limits` API

### 1. 热加载自定义 Provider
无需改动任何 Swift 或 Python 代码，只需在 `~/.agenthub/providers/<id>.json` 放入符合 `schema_version: 1` 的 manifest：

```sh
agenthub provider init mybot --name "My Bot" --binary mybot
agenthub provider validate ~/.agenthub/providers/mybot.json
agenthub provider list
```

完整字段表、Token 映射规范与 golden fixture 验收流程请参阅 [PROVIDERS.md](PROVIDERS.md)。

### 2. 对外只读观测 API（`/v1/limits`）
`hub serve` 启动后自动暴露 localhost 只读端点（校验 `Host` 仅限 `127.0.0.1` / `localhost` / `[::1]`，非法 Host 返回 `403`）：

```sh
# 全部 Provider 的额度、消耗节奏与成本估算
curl -s "http://127.0.0.1:17890/v1/limits"

# 按分层或指定 Agent 过滤
curl -s "http://127.0.0.1:17890/v1/limits?tier=active"
curl -s "http://127.0.0.1:17890/v1/limits?agent=codex"
```

其他常用本地 API 端点：
- `GET /api/health`、`GET /api/events`（SSE）、`GET /api/overview`、`GET /api/providers`、`GET /api/models`
- `GET /api/runs`、`GET /api/runs/<run_id>`（含关联 `worktrees`）、`POST /api/runs/start`、`POST /api/runs/<run_id>/followup`、`POST /api/runs/<run_id>/cancel`
- `GET /api/worktrees`、`GET /api/worktrees/<wt_id>/diff`、`POST /api/worktrees/<wt_id>/merge`、`POST /api/worktrees/<wt_id>/discard`、`POST /api/worktrees/prune`

---

## 九、数据目录、隐私边界与常见问题排查

### 1. 本地存储目录（支持 `AGENTHUB_DATA_DIR` 覆盖）
| 路径 | 内容 |
| :--- | :--- |
| `~/.agenthub/hub.db` | SQLite WAL 状态库（预算、冷却、任务、步骤、Worktree 记录） |
| `~/.agenthub/native-snapshot.json` | Swift 原生原子写入的遥测快照（Python `<1ms` 快路径读取） |
| `~/.agenthub/cli-probe-cache.json` | 基于 `(path, mtime_ns, size)` 的磁盘级 CLI 版本探测缓存 |
| `~/.agenthub/icon-cache/` | 从本机桌面端应用提取的 128×128 PNG 图标缓存 |
| `~/.agenthub/providers/` | 用户自定义声明式 Provider manifest 热加载目录 |

### 2. 常见问题排查（FAQ）
- **Q：ZCode 在 Agent Hub 里连不上需要鉴权的官方远程 MCP（如 wind/hexin/天眼查等）？**
  - 这是 ZCode CLI 引擎在 `-p` 无头模式下的内置限制（未携带官方信任注册表授权），属于引擎行为，非 Agent Hub 故障。请勿修改 ZCode 自身文件去绕过该限制。
- **Q：冷启动时 Antigravity 额度短暂显示「等待官方额度同步」？**
  - `agy usage` 采用后台非阻塞 SWR 刷新（TTL 120s，失败退避 60s），避免拖慢界面首屏；稍等片刻或点击 `刷新` 即可更新。
- **Q：17890 端口被占用导致工作台无法连接？**
  - 运行 `lsof -nP -iTCP:17890 -sTCP:LISTEN` 查看占用进程并结束旧服务；重新安装 `./build.sh --install` 时脚本也会自动清理旧的 `hub serve`。
- **Q：如何确认当前版本没有破坏本地用量统计或适配器？**
  ```sh
  ./build.sh --run --golden-test tests/fixtures/golden
  python3 scripts/check-usage.py
  python3 scripts/test-hub.py
  ```
- **Q：如何完全卸载？**
  - 退出应用后移除 `/Applications/AgentHub.app`、`~/.local/bin/agenthub`、`~/.gemini/config/plugins/agent-hub/`，如需清空历史任务与配置再删除 `~/.agenthub/`。
