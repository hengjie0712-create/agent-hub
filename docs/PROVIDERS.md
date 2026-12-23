# 30 分钟编写一个 Agent Hub Provider（`schema_version: 1`）

Agent Hub v0.6 通过声明式 JSON Manifest 将新 CLI 工具的**发现、版本探测、模型列表、套餐额度、本地用量解析、无头调用**完全解耦。新增一个外部 Agent 无需修改 Swift 或 Python 核心代码。

## 1. 放置位置

- **内置生态**：`providers/<id>.json`
- **用户热加载目录**：`~/.agenthub/providers/<id>.json`（优先级高于同名内置文件；支持 `AGENTHUB_DATA_DIR` 覆盖）

## 2. 快速脚手架与校验

```sh
# 1) 生成合法模板到 ~/.agenthub/providers/<id>.json
agenthub provider init mybot --name "My Bot" --binary mybot

# 2) 校验单个文件或全部目录
agenthub provider validate ~/.agenthub/providers/mybot.json
agenthub provider validate

# 3) 查看已加载的全部 Provider 与诊断状态
agenthub provider list
agenthub doctor
```

## 3. Manifest 最小 Schema（`schema_version: 1`）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `schema_version` | `int` | 固定为 `1` |
| `id` | `string` | 唯一标识，匹配 `^[a-z0-9][a-z0-9_-]{0,31}$` |
| `name` / `short` | `string` | 展示全称 / 简称 |
| `color` | `string` | 图标回退 SVG 主色（HEX） |
| `default_role` | `string` | 默认协作角色描述 |
| `default_dormant` | `bool` | 是否默认归入按需休眠 |
| `order` | `int` | 排序权重（越小越靠前） |
| `specialty_ranks` | `object` | 按任务类型（`code`/`research`/`frontend`/`general` 等）配置路由优先级数字 |
| `discovery` | `object` | `{ binary, fallback_paths, needs_setup_check }` |
| `probe` | `object` | `{ version_args, capabilities }` |
| `quota` | `object` | `type`: `none \| plan \| official`；`plan` 时附带 `presets` 数组 |
| `usage` | `object` | `source`: `native \| declarative`；`declarative` 时配置 `format`（`json`/`jsonl`）、`globs`、`token_mapping` |
| `models` | `object` | `{ source, default_model, default_effort, efforts, options }` |
| `invoke` | `object` | `adapter`: `builtin \| declarative`、`base_args`（支持 `{prompt}` / `{cwd}` 占位符，**严禁 shell 拼接**）、`model_flag`、`effort_flag`、`readonly_args`、`write_args`、`env_allowlist` |

## 4. Token 口径规范（强制）

声明式日志扫描器在 `usage.token_mapping` 中统一遵循：
- `input_excludes_cache`: 若原始日志的 `input` **未扣缓存**，设为 `false`（扫描器会自动减去 `cached + cacheWrite`）；若已扣缓存则设为 `true`。
- `reasoning_in_output`: 若原始日志的 `output` 已包含推理 token，设为 `true`；否则设为 `false`（扫描器会自动把 `reasoning` 并入 `output`）。
- 敏感路径（`.ssh` / `.gnupg` / `.aws` / `credential` / `secret` / `token` / `auth.json` / `oauth`）一律跳过读取。

## 5. Golden Fixture 验收

参考 `tests/fixtures/providers/` 为新 Provider 添加合成最小日志（**禁止提交任何真实个人数据**），然后运行：

```sh
python3 scripts/generate-provider-registry.py
python3 scripts/test-hub.py
```
