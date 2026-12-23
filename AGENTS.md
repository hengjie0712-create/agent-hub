# Agent Hub (v0.8)

常驻 macOS 菜单栏与 Dock 双模应用（Swift 原生遥测/UI + 零依赖 Python 3.9+ 编排引擎），统一纳管 10 个本地 AI Agent Provider（7 个内置：Antigravity、ZCode、WorkBuddy、MiniMax Code、ChatGPT · Codex、Claude Code、Qoder CN；3 个声明式生态：Gemini CLI、Aider、OpenCode，支持 `~/.agenthub/providers/` 热加载），并提供异步 3 工具 MCP、Git Worktree 闭环、长程/Loop 引擎与上下文看门狗/增量交接单。功能、各应用支持程度和代码结构见 README.md 与 docs/USER_GUIDE.md。

## 构建与验证

- 构建：`./build.sh`（只构建）。安装：`./build.sh --install`，在临时目录里打包，替换 `/Applications/AgentHub.app` 并启动那一份。这台机器只有 Command Line Tools，不要假设有 Xcode 或 Node。
- 项目目录里不要留 app 包，也不要用 `open` 去启动任何 `/Applications` 之外的 `AgentHub.app`：只要运行过某个包里的程序，系统就会登记那个包，启动台会多出一个 AgentHub 图标。构建输出只在 `.build` 里，是裸二进制。
- 验证读取：`./build.sh --run --selfcheck`
- 验证用量：`python3 scripts/check-usage.py`。它独立地重读各应用的本机记录，和 `--selfcheck` 逐项比对。改过 `AgentHubCore` 里任何和用量有关的代码、或改了 `--selfcheck` 的输出格式之后必须跑，要求 0 mismatch。
- 验证界面：`./build.sh --run --snapshot out.png --tab overview`（`--tab` 还可取 `sessions`、`usage`、`dispatch`；用量页可加 `--period today|week|month|all`）
- 交互自检（`--exercise`）要跑安装好的那一份，见 README 的「交互自检」。
- 这台机器没有可用的测试框架，`swift test` 跑不了。

## 约定

- 界面状态放在 `AppModel` 的 `@Published` 属性上，不用 SwiftUI 的 `@State`：它的宏在当前工具链下无法展开。
- 适配器只读各应用的本地文件，不调用账号接口、不读取登录凭据；SQLite 一律通过 `SQLiteReader` 打开。
- ZCode 的无界面调用一律走 `~/.local/bin/zcode` 启动脚本，它有自己的一份登录和模型设置（`~/.local/share/zcode-cli`），要先 `zcode login bigmodel` 一次。任何调用都不要指向桌面应用的凭据或模型配置（`~/.zcode/v2/` 下的那两份）：无界面模式读不到桌面版的登录，而 `zcode login` 会清空目标凭据文件里的全部登录条目。另外，引擎的 `-p` 路径创建 MCP 适配器时不带官方授权，需要账号鉴权的官方远程 MCP（wind、hexin、天眼查、见微等）在它里面连不上，报「official MCP trusted origin registry is not available in this runtime」；这是引擎的行为，不要改 ZCode 的文件去绕过它。
- token 口径在适配器里统一：`UsageEvent.input` 是**未走缓存**的输入。Codex、ZCode、WorkBuddy 自己记的输入含缓存，要减掉；MiniMax、Antigravity 的不含缓存，直接用。推理 token 属于输出的一部分，不另计。
- 不要用 `--show` 启动应用做验证，它会抢走前台焦点。点击跳转、广播、自动粘贴都有副作用，改动后请用户实测，并在交付时区分已验证和未验证的部分。
