# 编写一个 Agent Hub Provider（Manifest v2 + ACP v1）

Agent Hub v0.10.0 通过声明式 JSON Manifest 将新 CLI 工具的**发现、版本探测、结构化能力声明、模型列表、套餐额度、本地用量解析、ACP v1 双向会话或无头 CLI 调用**完全解耦。新增一个外部 Agent 无需修改 Swift 或 Python 核心代码。

> 向下兼容：`schema_version: 1` 与 `schema_version: 2` 同时受支持。

## 1. 放置位置

- **内置生态**：`providers/<id>.json`（随 wheel/pipx 打包安装至 `share/agenthub/providers/`）
- **用户热加载目录**：`~/.agenthub/providers/<id>.json`（支持 `AGENTHUB_DATA_DIR` 覆盖；默认禁止静默覆写同名内置 Provider，除非设置 `override_builtin: true` 或 `AGENTHUB_ALLOW_BUILTIN_OVERRIDE=1`）

## 2. 快速脚手架与校验

```sh
# 1) 生成 schema_version=2 模板到 ~/.agenthub/providers/<id>.json
agenthub provider init mybot --name "My Bot" --binary mybot

# 2) 校验单个文件或全部目录
agenthub provider validate ~/.agenthub/providers/mybot.json
agenthub provider validate

# 3) 查看已加载的全部 Provider 与能力声明
agenthub provider list
agenthub doctor
```

## 3. Manifest 核心 Schema（`schema_version: 2`）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `schema_version` | `int` | `2`（推荐）或 `1`（兼容） |
| `id` | `string` | 唯一标识，匹配 `^[a-z0-9][a-z0-9_-]{0,31}$` |
| `name` / `short` | `string` | 展示全称 / 简称 |
| `color` | `string` | 图标回退 SVG 主色（HEX） |
| `default_role` | `string` | 默认协作角色描述 |
| `default_dormant` | `bool` | 是否默认归入按需休眠 |
| `order` | `int` | 排序权重（越小越靠前） |
| `specialty_ranks` | `object` | 按任务类型（`code`/`research`/`frontend`/`general` 等）配置路由优先级数字 |
| `discovery` | `object` | `{ binary, fallback_paths, needs_setup_check }` |
| `probe` | `object` | `{ version_args, capabilities }`（`version_args` 非零退出将标为 `discovered_unhealthy`） |
| `capabilities` | `object` | **v2 新增**：`modes`（`readonly`/`write`/`worktree`）、`transport`（`cli`/`acp-stdio`）、`supports_streaming`、`supports_cancel`、`supports_session_resume`、`supports_tool_control` |
| `acp` | `object` | **v2 新增（ACP v1 Pilot）**：`{ protocol: "acp-v1", command_args: ["acp"], transport: "stdio-jsonrpc", fallback_to_cli: true, init_timeout_sec: 15 }` |
| `quota` | `object` | `type`: `none \| plan \| official`；`plan` 时附带 `presets` 数组 |
| `usage` | `object` | `source`: `native \| declarative`；`declarative` 时配置 `format`（`json`/`jsonl`）、`globs`、`token_mapping` |
| `models` | `object` | `{ source, default_model, default_effort, efforts, options }` |
| `invoke` | `object` | `adapter`: `builtin \| declarative \| acp`、`base_args`（仅允许 `{prompt}`/`{cwd}`/`{model}`/`{effort}`，**严禁 shell 拼接**）、`prompt_mode`（含 `stdin`）、`model_flag`、`effort_flag`、`readonly_args`、`write_args`、`env_allowlist` |

## 4. ACP v1 混合回退机制（以 `opencode.json` 为例）

当 `invoke.adapter` 为 `declarative` 且配置了 `acp`（`protocol: "acp-v1"`）时，Agent Hub 会：
1. 优先以极简隔离环境启动 `<binary> acp` 并执行标准 JSON-RPC 2.0 握手（`initialize` -> `session/new` -> `session/prompt`）；
2. 实时接收 `session/update` 增量文本/思考/工具调用事件；
3. 对 `session/request_permission` 采用** fail-closed 策略**：`readonly` 模式一律拒绝取消，`write` 模式仅选择 `allow_once`；
4. 若本地 CLI 版本较旧不支持 `acp` 子命令且 `fallback_to_cli: true`，自动无感回退至声明式 CLI 调用路径。

## 5. Token 口径规范（强制）

声明式日志扫描器在 `usage.token_mapping` 中统一遵循：
- `input_excludes_cache`: 若原始日志的 `input` **未扣缓存**，设为 `false`（扫描器会自动减去 `cached + cacheWrite`）；若已扣缓存则设为 `true`。
- `reasoning_in_output`: 若原始日志的 `output` 已包含推理 token，设为 `true`；否则设为 `false`（扫描器会自动把 `reasoning` 并入 `output`）。
- 敏感路径（`.ssh` / `.gnupg` / `.aws` / `credential` / `secret` / `token` / `auth.json` / `oauth`）一律跳过读取。

## 6. Golden Fixture 验收

参考 `tests/fixtures/providers/` 为新 Provider 添加合成最小日志（**禁止提交任何真实个人数据**），然后运行：

```sh
python3 scripts/generate-provider-registry.py
python3 -m hub provider validate
python3 scripts/test-hub.py
```
