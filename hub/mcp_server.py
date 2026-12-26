"""Zero-dependency, thread-per-request Stdio MCP Server for Agent Hub v0.8 (3-tool lean surface)."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import traceback
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

from . import AGENT_META, AGENT_ORDER, DEFAULT_HOST, DEFAULT_PORT, VERSION, data_dir, get_agent_meta, get_agent_order, resolve_python
from .adapters import get_agent_models_info, merge_model_spec_update, normalize_model_spec
from .db import clear_cooldown, get_run, init_db, list_budgets, list_runs, update_budget
from .longrun import pause_run, resume_run, steer_run
from .orchestrator import cancel_run, retry_missing_run, start_followup, start_run, wait_for_runs
from .telemetry import compute_agent_quota, get_overview
from .watchdog import list_watchdog_payload

PROTOCOL_VERSIONS = ["2025-03-26", "2024-11-05"]
MAX_MCP_WAIT_SEC = 110
_STDOUT_LOCK = threading.Lock()

def _get_tools() -> List[Dict[str, Any]]:
    order = get_agent_order()
    return [
        {
            "name": "agenthub_status",
            "description": "查询已配置 AI Agent 的分层、实时状态、模型、统一额度与活跃任务，或切换默认模型与思考强度、强制优先派发、休眠状态、套餐额度预设、解除冷却、打开 Cockpit。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["overview", "watchdog", "set_model", "set_priority", "set_dormant", "set_quota_preset", "calibrate_quota", "clear_cooldown", "open_studio"],
                        "default": "overview",
                    },
                    "project_path": {"type": "string", "description": "action=watchdog 时按项目工作区过滤交接单"},
                    "conversation_id": {"type": "string", "description": "action=watchdog 时按会话 ID 精准查询"},
                    "agent_id": {"type": "string", "enum": order},
                    "model": {"type": "string", "description": "模型 ID 或规格（如 claude-sonnet-4-6、GLM-5.3、minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4）"},
                    "effort": {"type": "string", "description": "思考/推理强度（如 low/medium/high/max）"},
                    "advisor": {"type": "string", "description": "MiniMax 顾问/规划模型（如 minimax/MiniMax-M4、m4、off 关闭、空串跟随 CLI 默认）"},
                    "priority": {"type": "boolean", "description": "set_priority 时设为 true 加入强制优先派发，false 取消"},
                    "dormant": {"type": "boolean", "description": "set_dormant 时设为 true 移至休眠，false 唤醒至主力"},
                    "quota_preset": {"type": "string", "description": "set_quota_preset 时的套餐预设 ID（如 pro-2000、max5-10e、std-28e）"},
                    "remaining": {"type": "number", "description": "calibrate_quota（积分制）时的当前官方剩余积分"},
                    "remaining_percent": {"type": "number", "description": "calibrate_quota（比例制）时的当前官方剩余比例 0-100"},
                    "limit": {"type": "number", "description": "calibrate_quota（积分制）时的套餐总积分（可选）"},
                    "window": {"type": "string", "description": "calibrate_quota（比例制）时的窗口：fiveHour / week"},
                    "reset_at": {"type": "string", "description": "calibrate_quota 时的重置 ISO 时间（可选）"},
                    "clear": {"type": "boolean", "description": "calibrate_quota 时设为 true 清除校准锚点"},
                    "enabled": {"type": "boolean"},
                    "daily_token_limit": {"type": "integer"},
                    "role_hint": {"type": "string"},
                    "system_prompt": {"type": "string", "description": "成员专属 Markdown 角色指导（每次调度自动注入）"},
                    "force": {"type": "boolean", "default": False},
                    "launch_app": {"type": "boolean", "default": False},
                },
            },
        },
        {
            "name": "agenthub_ask",
            "description": "向已安装的外部 AI Agent 发起异步任务：委派、独立复核、多轮圆桌、Git Worktree 隔离改动或续轮追问。默认 wait_sec=0 立即返回 run_id，用 agenthub_jobs 收回结果。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "任务指令、复核重点、圆桌议题或追问内容"},
                    "kind": {
                        "type": "string",
                        "enum": ["delegate", "review", "roundtable", "worktree", "write"],
                        "default": "delegate",
                    },
                    "task_type": {
                        "type": "string",
                        "enum": ["code", "frontend", "analysis", "plan", "verify", "doc", "research"],
                        "default": "code",
                    },
                    "title": {"type": "string"},
                    "agents": {"type": "array", "items": {"type": "string", "enum": order}},
                    "exclude_agents": {"type": "array", "items": {"type": "string", "enum": order}, "description": "自动路由时排除的 agent_id 列表"},
                    "include_dormant": {"type": "boolean", "default": False, "description": "是否允许自动路由选中休眠 Agent"},
                    "count": {"type": "integer", "minimum": 1, "maximum": 4},
                    "models": {"type": "object", "description": "按 agent 覆盖模型/强度/顾问，如 {\"minimax\":\"minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4\"}"},
                    "project_path": {"type": "string"},
                    "files": {"type": "array", "items": {"type": "string"}},
                    "git_diff_path": {"type": "string"},
                    "rounds": {"type": "integer", "minimum": 1, "maximum": 100},
                    "max_rounds": {"type": "integer", "minimum": 1, "maximum": 100},
                    "execution_profile": {"type": "string", "enum": ["standard", "long", "loop"], "default": "standard"},
                    "loop_interval_sec": {"type": "integer", "default": 15},
                    "stop_marker": {"type": "string"},
                    "min_quota_pct": {"type": "number", "default": 10.0},
                    "verify_cmd": {"type": "string", "description": "独立验收命令（仅 write/worktree/loop 生效，如 pytest -q），失败将拦截完成与合并"},
                    "verify_agent": {"type": "string", "enum": order, "description": "独立只读验收 Agent（严禁与写入 Agent 相同，需输出 VERDICT: PASS）"},
                    "followup_run_id": {"type": "string", "description": "在已有任务上继续追问"},
                    "allow_read_tools": {"type": "boolean"},
                    "selection": {"type": "string", "enum": ["strict", "prefer", "auto"], "description": "成员选择策略：strict 点名锁定且不自动替换；prefer 允许备援；auto 按星标/专长自动选人"},
                    "auto_fallback": {"type": "boolean", "default": True},
                    "wait_sec": {"type": "integer", "default": 0, "description": "等待秒数（默认 0 立即异步返回，上限 110）"},
                    "timeout_preset": {"type": "string", "enum": ["auto", "fast", "relaxed"], "default": "auto", "description": "超时档位：auto 按任务复杂度×思考强度×CLI画像自适应；fast 更紧凑；relaxed 更宽松"},
                    "idle_timeout_sec": {"type": "integer", "description": "可选覆盖空闲超时秒数（不传则由自适应引擎动态计算）"},
                    "max_timeout_sec": {"type": "integer", "description": "可选覆盖软总时长上限秒数（不传则由自适应引擎动态计算，支持活跃输出自动续期）"},
                },
                "required": ["prompt"],
            },
        },
        {
            "name": "agenthub_jobs",
            "description": "等待、摘要、补跑缺失、列出、查看详情、暂停、恢复、注入纠偏或取消 Agent Hub 任务（wait / summary / retry_missing / list / detail / pause / resume / steer / cancel）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["wait", "summary", "retry_missing", "list", "detail", "pause", "resume", "steer", "cancel"],
                        "default": "list",
                    },
                    "run_ids": {"type": "array", "items": {"type": "string"}},
                    "run_id": {"type": "string"},
                    "compact": {"type": "boolean", "description": "是否返回精简摘要（默认 wait/summary 为 true，detail 为 false）"},
                    "instruction": {"type": "string", "description": "steer/resume/pause 时附带的纠偏或说明文本"},
                    "return_when": {"type": "string", "enum": ["all", "any"], "default": "all"},
                    "timeout_sec": {"type": "integer", "default": 60, "description": "wait 超时秒数（上限 110）"},
                    "limit": {"type": "integer", "default": 15},
                },
            },
        },
    ]


TOOLS: List[Dict[str, Any]] = _get_tools()


def _clamp_wait(value: Any, default: int = 0) -> int:
    try:
        v = int(value) if value is not None else default
    except (TypeError, ValueError):
        v = default
    return max(0, min(MAX_MCP_WAIT_SEC, v))


def _fmt_run_markdown(run: Dict[str, Any], *, compact: bool = False) -> str:
    cov = run.get("coverage") or {}
    cov_tag = f" | 覆盖：{cov['received']}/{cov['required']}" if cov.get("required") else ""
    out_tag = f" | 结果：{run['outcome']}" if run.get("outcome") else ""
    lines = [
        f"# {run.get('title') or run['id']} (`{run['id']}`)",
        f"- 类型：{run.get('kind')} | 模式：{run.get('mode')} | 策略：{run.get('execution_profile') or 'standard'} | 状态：{run.get('status')}{out_tag}{cov_tag} | 成员：{', '.join(run.get('agents') or [])}",
    ]
    if run.get("pause_reason"):
        lines.append(f"- 状态说明：{run['pause_reason']}")
    if run.get("steering_queue"):
        lines.append(f"- 待消费纠偏指令：{len(run['steering_queue'])} 条")
    if run.get("project_path"):
        lines.append(f"- 项目：`{run['project_path']}`")
    ver = run.get("verification") or {}
    if isinstance(ver, dict) and ver.get("status"):
        lines.append(f"- 独立验收：{ver['status']}" + (f" (`{run['verify_cmd']}`)" if run.get("verify_cmd") else ""))
    if run.get("synthesis_text"):
        synth = str(run["synthesis_text"])
        if compact and len(synth) > 600:
            synth = synth[:600] + "…"
        lines += ["", "## 综合结论", synth]

    steps = run.get("steps") or []
    if compact:
        if steps:
            lines.append("## 执行摘要")
            for s in steps:
                aid = s.get("agent_id") or ""
                aname = AGENT_META.get(aid, {}).get("name", aid)
                dur = f"{s['duration_ms'] / 1000:.1f}s" if s.get("duration_ms") else "-"
                st_lbl = s.get("status")
                txt = str(s.get("output_text") or s.get("error_text") or "").strip().replace("\n", " ")
                excerpt = (txt[:140] + "…") if len(txt) > 140 else txt
                lines.append(f"- **{aname}** (`{aid}`) — {st_lbl} ({dur})" + (f"：{excerpt}" if excerpt else ""))
        next_acts: List[str] = []
        if run.get("status") == "paused":
            next_acts.append("resume")
        if cov.get("missing"):
            next_acts.append("retry_missing")
        next_acts.append("detail")
        lines.append(f"- 建议动作：`{', '.join(next_acts)}`")
        return "\n".join(lines)

    cur_round = None
    for s in steps:
        if s.get("round_num") != cur_round:
            cur_round = s.get("round_num")
            lines += ["", f"## {s.get('round_label') or f'Round {cur_round}'}"]
        aid = s.get("agent_id") or ""
        aname = AGENT_META.get(aid, {}).get("name", aid)
        dur = f"{s['duration_ms'] / 1000:.1f}s" if s.get("duration_ms") else "-"
        model_tag = f" [{s['model']}]" if s.get("model") else ""
        role_tag = f"（{s['role_label']}）" if s.get("role_label") else ""
        status_lbl = s.get("status")
        if status_lbl == "partial":
            status_lbl = "partial（部分结果 · 已达时长上限，已保留输出）"
        lines.append(f"### {aname}{role_tag}{model_tag} — {status_lbl} ({dur})")
        pmeta = s.get("phase_meta") or {}
        if s.get("status") in ("running", "queued") and pmeta.get("label"):
            lines.append(
                f"> 当前阶段：{pmeta['label']} | 软限 {pmeta.get('effective_wall_sec', '-')}s / 硬顶 {pmeta.get('hard_wall_sec', '-')}s"
                + (f" | 策略：{pmeta['policy_summary']}" if pmeta.get("policy_summary") else "")
            )
        if s.get("worktree_path"):
            lines.append(f"> Worktree: `{s['worktree_path']}`")
        if s.get("output_text"):
            lines.append(str(s["output_text"]))
        if s.get("diff_summary"):
            lines += ["", str(s["diff_summary"])]
        if s.get("error_text"):
            lines.append(f"**错误**：{s['error_text']}")
    return "\n\n".join(lines)


def _check_studio_health(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1.2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ensure_studio_running(launch_app: bool = False) -> Dict[str, Any]:
    url = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
    running = _check_studio_health(url)
    launched_app = False
    started_daemon = False

    if launch_app and Path("/Applications/AgentHub.app").is_dir():
        subprocess.Popen(
            ["open", "/Applications/AgentHub.app"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        launched_app = True

    if not running:
        lock_path = data_dir() / "studio-launch.lock"
        lock_fd = None
        try:
            lock_fd = open(lock_path, "a+")
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
            running = _check_studio_health(url)
            if not running:
                py = resolve_python()
                pkg_parent = str(Path(__file__).resolve().parent.parent)
                env = dict(os.environ)
                env["PYTHONPATH"] = pkg_parent
                subprocess.Popen(
                    [py, "-s", "-m", "hub", "serve", "--host", DEFAULT_HOST, "--port", str(DEFAULT_PORT)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    start_new_session=True,
                )
                started_daemon = True
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    lock_fd.close()
                except OSError:
                    pass

    return {
        "url": url,
        "alreadyRunning": running,
        "startedDaemon": started_daemon,
        "launchedApp": launched_app,
    }


def _fmt_overview_markdown(data: Dict[str, Any]) -> str:
    lines = [
        f"## Agent Hub v{VERSION} 总览",
        f"- 外部就绪 CLI：{data.get('readyExternalCount', 0)} | 活跃任务：{data.get('activeRunsCount', 0)} | 冷却中：{data.get('cooldownCount', 0)}"
        + (f" | 最低剩余额度：{data['lowestQuotaPercent']:.0f}%" if data.get("lowestQuotaPercent") is not None else ""),
    ]
    routing = data.get("routing") or {}
    if routing.get("recommended"):
        lines.append(f"- 推荐阵容：{', '.join(routing['recommended'])}")
    for tip in (routing.get("tips") or [])[:3]:
        lines.append(f"- 提示：{tip}")
    lines.append("")
    for a in data.get("agents") or []:
        tier = a.get("tier") or ""
        cli = a.get("cli") or {}
        cli_tag = f"CLI {cli.get('version') or 'ok'}" if cli.get("available") else ("待配置" if cli.get("needsSetup") else "未安装")
        models = a.get("models") or {}
        spec = models.get("currentSpec") or models.get("currentModel") or "默认"
        q = a.get("quota") or {}
        q_rem = q.get("remainingPercent")
        q_str = ""
        if q_rem is not None:
            q_str = f" | {q.get('sourceLabel') or '额度'} 剩 {q_rem:g}%"
        elif q.get("summary"):
            q_str = f" | {q['summary']}"
        t_tok = int(((a.get("usage") or {}).get("today") or {}).get("total") or 0)
        w_tok = int(((a.get("usage") or {}).get("week") or {}).get("total") or 0)
        active = int(a.get("activeRunCount") or 0)
        active_str = f" | ⚡执行中 {active}" if active else ""
        prio_str = ""
        if a.get("priorityDispatch"):
            ord_s = f"#{a['priorityOrder']}" if a.get("priorityOrder") else ""
            prio_str = f" | ★优先{ord_s}({a['priorityBypassReason']})" if a.get("priorityBypassReason") else f" | ★强制优先{ord_s}"
        cd = (a.get("budget") or {}).get("cooldown_reason") if (a.get("budget") or {}).get("cooldown_active") else ""
        cd_str = f" | 冷却({cd})" if cd else ""
        tier_str = f"[{tier}] " if tier else ""
        lines.append(
            f"- {tier_str}**{a['name']}** (`{a['id']}`) | {a['health']['status']} | "
            f"{cli_tag} | 模型 `{spec}`{prio_str}{active_str}{cd_str}{q_str} | 今日 {t_tok:,} / 7天 {w_tok:,} tok"
        )
    return "\n".join(lines)


def _compute_quota_for_budget(agent_id: str, budget: Dict[str, Any]) -> Dict[str, Any]:
    usage: Dict[str, Any] = {}
    windows: List[Dict[str, Any]] = []
    try:
        ov = get_overview(force=False)
        for a in ov.get("agents") or []:
            if a.get("id") == agent_id:
                usage = a.get("usage") or {}
                windows = usage.get("windows") or []
                break
    except Exception:
        pass
    from . import quota_signals
    sig = quota_signals.collect_local_quota_signals(agent_id, usage=usage)
    return compute_agent_quota(agent_id, usage, windows, budget, signals=sig)


def _handle_tool_call(name: str, args: Dict[str, Any]) -> str:
    if name == "agenthub_status":
        action = str(args.get("action") or "overview")
        if action == "overview":
            return _fmt_overview_markdown(get_overview(force=bool(args.get("force", False))))

        if action == "watchdog":
            proj_filter = str(args.get("project_path") or "").strip() or None
            cid_filter = str(args.get("conversation_id") or "").strip() or None
            data = list_watchdog_payload(workspace_path=proj_filter, refresh=bool(args.get("force", False)))
            sessions = data.get("sessions") or []
            if cid_filter:
                sessions = [s for s in sessions if s.get("conversation_id") == cid_filter or str(s.get("conversation_id") or "").startswith(cid_filter)]
            cfg = data.get("config") or {}
            lines = [
                f"## Antigravity 上下文看门狗（压缩引擎: `{cfg.get('compressor_agent', 'zcode')}`"
                + (f" / `{cfg['compressor_model']}`" if cfg.get("compressor_model") else "")
                + "）",
                f"- 命中会话：{len(sessions)} | 红灯：{data['summary']['redCount']} | 黄灯：{data['summary']['yellowCount']}",
            ]
            recent = data.get("recent_launch") if not cid_filter else None
            if isinstance(recent, dict) and recent.get("handoff_path"):
                age_sec = float(recent.get("age_sec") or 0)
                age_txt = f"{max(1, int(age_sec))} 秒前" if age_sec < 60 else f"{int(age_sec // 60)} 分钟前"
                r_ws = str(recent.get("workspace_path") or "").strip()
                r_ws_norm = str(Path(r_ws).expanduser().resolve()).rstrip("/") if r_ws else ""
                p_norm = str(Path(proj_filter).expanduser().resolve()).rstrip("/") if proj_filter else ""
                r_title = recent.get("title") or str(recent.get("conversation_id") or "")[:8]
                r_cid = recent.get("conversation_id") or ""
                r_proj = recent.get("project_name") or "未归类项目"
                r_hp = recent.get("handoff_path") or ""
                if p_norm and r_ws_norm and p_norm != r_ws_norm:
                    lines.extend([
                        f"> ⚠️ **检测到最近一键交接（跨工作区）**（{age_txt}）：你在 Agent Hub 对项目 `{r_proj}` 的会话 **{r_title}**（`{r_cid}`）点击了「一键交接」，但当前窗口工作区是 `{proj_filter}`。",
                        f"> - 一键交接目标交接单：`{r_hp}`（目标工作区：`{r_ws}`）",
                        f"> - 若用户本轮正是要续接该任务，请优先读取上述交接单并提示跨工作区；否则按下方当前工作区交接单处理。",
                    ])
                else:
                    lines.append(
                        f"> 🎯 **最近一键交接目标**（{age_txt}）：**{r_title}**（`{r_cid}`）| 项目: `{r_proj}` | 交接单: `{r_hp}`"
                    )
            if not sessions:
                lines.append("- 当前项目下暂无已跟踪的顶层会话。")
            for s in sessions[:12]:
                icon = "🔴" if s["alert_level"] == "red" else ("🟡" if s["alert_level"] == "yellow" else "🟢")
                tok_k = f"{int(s.get('context_tokens') or 0) // 1000}K"
                ho_state = f"已就绪 (`{s['handoff_path']}`)" if s.get("handoff_ready") else ("短会话免压" if s.get("skip_auto_compress") else s.get("compress_status"))
                chain = f" | 接力第{s.get('chain_depth', 1)}窗(续自 `{str(s.get('parent_conv_id'))[:8]}`)" if s.get("parent_conv_id") else ""
                lines.append(
                    f"- {icon} **{s.get('title') or s['conversation_id'][:8]}** (`{s['conversation_id']}`) "
                    f"| 项目: `{s.get('project_name')}` | {tok_k} tokens | 均耗 {s.get('avg_latency_sec', 0)}s "
                    f"| 交接单: {ho_state}{chain}"
                )
            return "\n".join(lines)

        if action == "open_studio":
            info = _ensure_studio_running(launch_app=bool(args.get("launch_app", False)))
            state = "运行中" if info["alreadyRunning"] else "已后台启动"
            app_s = "，已唤起 AgentHub.app" if info["launchedApp"] else ""
            return f"Agent Hub Cockpit：{info['url']}（服务{state}{app_s}）"

        aid = str(args.get("agent_id") or "").strip()
        if aid not in get_agent_meta():
            raise ValueError("请提供有效的 agent_id")

        if action == "clear_cooldown":
            clear_cooldown(aid)
            return f"已清除 `{aid}` 的冷却标记。"

        if action == "set_priority":
            priority = bool(args.get("priority", True))
            updated = update_budget(aid, priority_dispatch=priority)
            if updated.get("priority_dispatch"):
                return f"已将 `{aid}` 设为强制优先派发（顺位 #{updated.get('priority_order') or 1}）；冷却/停用时自动暂避。"
            return f"已取消 `{aid}` 的强制优先派发。"

        if action == "set_dormant":
            dormant = bool(args.get("dormant", False))
            updated = update_budget(aid, dormant=dormant)
            state_txt = "按需休眠（不参与自动路由）" if updated.get("dormant") else "主力活跃（参与自动路由）"
            return f"已更新 `{aid}` 舰队分层：{state_txt}"

        if action == "set_quota_preset":
            preset = str(args.get("quota_preset") or "").strip()
            updated = update_budget(aid, quota_preset=preset, daily_token_limit=0, weekly_token_limit=0, monthly_credit_limit=0)
            q = _compute_quota_for_budget(aid, updated)
            rem = q.get("remainingPercent")
            rem_txt = f"剩 {rem:g}%" if rem is not None else "未计算"
            return f"已更新 `{aid}` 套餐预设为 `{q.get('presetId') or preset or '默认'}`：{rem_txt}（{q.get('summary') or ''}）"

        if action == "calibrate_quota":
            from .server import apply_quota_calibration
            res = apply_quota_calibration(aid, {
                "clear": bool(args.get("clear", False)),
                "remaining": args.get("remaining"),
                "remaining_percent": args.get("remaining_percent"),
                "limit": args.get("limit"),
                "window": args.get("window"),
                "reset_at": args.get("reset_at"),
            })
            q = res.get("quota") or {}
            if args.get("clear"):
                return f"已清除 `{aid}` 的额度校准锚点，恢复自动估算（{q.get('summary') or ''}）。"
            rem = q.get("remainingPercent")
            rem_txt = f"剩 {rem:g}%" if rem is not None else "未计算"
            return f"已校准 `{aid}` 额度：{rem_txt}（{q.get('summary') or ''}）"

        if action == "set_model":
            kwargs: Dict[str, Any] = {}
            if args.get("model") is not None or args.get("effort") is not None or args.get("advisor") is not None:
                cur = str((list_budgets().get(aid) or {}).get("default_model") or "")
                has_adv = args.get("advisor") is not None
                kwargs["default_model"] = merge_model_spec_update(
                    aid,
                    cur,
                    model=str(args["model"]) if args.get("model") is not None else None,
                    effort=str(args["effort"]) if args.get("effort") is not None else None,
                    advisor=str(args["advisor"]) if has_adv else None,
                    has_advisor=has_adv,
                )
            for k in ("enabled", "daily_token_limit", "role_hint", "system_prompt", "dormant", "quota_preset"):
                if args.get(k) is not None:
                    kwargs[k] = args[k]
            updated = update_budget(aid, **kwargs)
            m_info = get_agent_models_info(aid, updated.get("default_model") or "")
            return (
                f"已更新 `{aid}` 配置：模型 `{m_info.get('currentSpec') or '默认'}`"
                f" | enabled={updated.get('enabled')}"
                f" | dormant={bool(updated.get('dormant'))}"
                + (f" | 日限额={updated.get('daily_token_limit')}" if updated.get("daily_token_limit") else "")
                + (f" | 角色={updated.get('role_hint')}" if updated.get("role_hint") else "")
            )

        raise ValueError(f"未知 action: {action}")

    if name == "agenthub_ask":
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("prompt 不能为空")
        wait_sec = _clamp_wait(args.get("wait_sec"), default=0)
        followup_id = str(args.get("followup_run_id") or "").strip()

        if followup_id:
            run = start_followup(
                run_id=followup_id,
                feedback=prompt,
                agents=args.get("agents"),
                background=True,
            )
            if not run:
                raise ValueError(f"未找到 followup_run_id: {followup_id}")
        else:
            raw_kind = str(args.get("kind") or "delegate").strip().lower()
            if raw_kind == "worktree":
                kind, mode = "dispatch", "worktree"
            elif raw_kind == "write":
                kind, mode = "dispatch", "write"
            elif raw_kind in ("delegate", "review", "roundtable"):
                kind, mode = raw_kind, "readonly"
            else:
                raise ValueError(f"不支持的 kind: {raw_kind}")

            exclude_agents = args.get("exclude_agents") if isinstance(args.get("exclude_agents"), list) else None
            # Silent backward-compat alias for legacy callers.
            legacy_avoid = bool(args.get("avoid_zcode_financial", False))

            exec_profile = str(args.get("execution_profile") or "standard").strip().lower()
            if exec_profile not in ("standard", "long", "loop"):
                exec_profile = "standard"
            raw_rounds = args.get("max_rounds") if args.get("max_rounds") is not None else args.get("rounds")
            run_kwargs: Dict[str, Any] = {
                "kind": kind,
                "title": str(args.get("title") or prompt[:42]),
                "prompt": prompt,
                "task_type": str(args.get("task_type") or "code"),
                "agents": args.get("agents"),
                "count": int(args["count"]) if args.get("count") is not None else (1 if (kind == "delegate" or exec_profile in ("long", "loop")) else 2),
                "models": args.get("models") if isinstance(args.get("models"), dict) else None,
                "mode": mode,
                "rounds": int(raw_rounds) if raw_rounds is not None else (10 if exec_profile == "loop" else 2 if kind == "roundtable" else 1),
                "project_path": args.get("project_path"),
                "files": args.get("files"),
                "git_diff_path": args.get("git_diff_path"),
                "allow_read_tools": args.get("allow_read_tools"),
                "avoid_zcode_financial": legacy_avoid,
                "auto_fallback": bool(args.get("auto_fallback", exec_profile == "standard")),
                "idle_timeout_sec": int(args["idle_timeout_sec"]) if args.get("idle_timeout_sec") is not None else (600 if exec_profile in ("long", "loop") else None),
                "max_timeout_sec": int(args["max_timeout_sec"]) if args.get("max_timeout_sec") is not None else (7200 if exec_profile in ("long", "loop") else None),
                "timeout_preset": str(args.get("timeout_preset") or "auto").strip().lower(),
                "enforce_priority": True,
                "execution_profile": exec_profile,
                "loop_interval_sec": int(args.get("loop_interval_sec") if args.get("loop_interval_sec") is not None else 15),
                "stop_marker": str(args.get("stop_marker") or "").strip(),
                "min_quota_pct": float(args.get("min_quota_pct") if args.get("min_quota_pct") is not None else 10.0),
                "verify_cmd": str(args.get("verify_cmd") or "").strip() or None,
                "verify_agent": str(args.get("verify_agent") or "").strip().lower() or None,
                "detach": exec_profile in ("long", "loop"),
                "background": True,
            }
            if exclude_agents is not None:
                run_kwargs["exclude_agents"] = exclude_agents
            if args.get("selection") in ("strict", "prefer", "auto"):
                run_kwargs["selection"] = str(args["selection"])
            if args.get("include_dormant") is not None:
                run_kwargs["include_dormant"] = bool(args.get("include_dormant"))
            run = start_run(**run_kwargs)

        if wait_sec > 0:
            res = wait_for_runs([run["id"]], timeout_sec=wait_sec, return_when="all")
            if res.get("completed"):
                return _fmt_run_markdown(res["completed"][0], compact=True)
            pending_note = f"\n\n> 已等待 {wait_sec}s，任务仍在后台运行。可用 `agenthub_jobs(action='wait', run_ids=['{run['id']}'])` 继续等待。"
            return _fmt_run_markdown(get_run(run["id"]) or run, compact=True) + pending_note

        note_line = f"\n- 路由说明：{run['pause_reason']}" if run.get("pause_reason") else ""
        return (
            f"已异步提交任务 `{run['id']}`（{run.get('kind')}/{run.get('mode')}）\n"
            f"- 标题：{run.get('title')}\n"
            f"- 成员：{', '.join(run.get('agents') or [])}{note_line}\n"
            f"- 收回结果：调用 `agenthub_jobs(action=\"wait\", run_ids=[\"{run['id']}\"], timeout_sec=60)`"
        )

    if name == "agenthub_jobs":
        action = str(args.get("action") or "list")
        if action == "wait":
            run_ids = args.get("run_ids") or ([args["run_id"]] if args.get("run_id") else [])
            if not isinstance(run_ids, list) or not run_ids:
                raise ValueError("wait 需要非空的 run_ids 列表")
            timeout_sec = max(1, _clamp_wait(args.get("timeout_sec"), default=60))
            return_when = "any" if args.get("return_when") == "any" else "all"
            compact = bool(args.get("compact", True))
            res = wait_for_runs(run_ids, timeout_sec=timeout_sec, return_when=return_when)
            blocks: List[str] = []
            for r in res.get("completed") or []:
                if r.get("status") == "paused":
                    blocks.append(f"## 已暂停（需介入处理）\n" + _fmt_run_markdown(r, compact=compact))
                else:
                    blocks.append(_fmt_run_markdown(r, compact=compact))
            if res.get("pending"):
                p_lines = ["## 仍在运行（仍在正常工作，建议继续 wait 而非提前取消）"]
                for pid in res["pending"]:
                    prun = get_run(pid)
                    if not prun:
                        p_lines.append(f"- `{pid}`")
                        continue
                    active_steps = [s for s in (prun.get("steps") or []) if s.get("status") in ("running", "queued")]
                    if active_steps:
                        st_parts = []
                        for st in active_steps:
                            pm = st.get("phase_meta") or {}
                            lbl = pm.get("label") or "运行中"
                            el = pm.get("elapsed_sec")
                            el_txt = f"{el}s" if isinstance(el, int) else "-"
                            wall_txt = f"软限 {pm.get('effective_wall_sec')}s / 硬顶 {pm.get('hard_wall_sec')}s" if pm.get("hard_wall_sec") else ""
                            out_n = len((st.get("output_text") or "").strip())
                            out_txt = f"已输出 {out_n} 字" if out_n else "等待首字"
                            st_parts.append(f"{st['agent_id']}: {lbl}（已运行 {el_txt} · {out_txt}" + (f" · {wall_txt}" if wall_txt else "") + "）")
                        p_lines.append(f"- `{pid}` — " + "；".join(st_parts))
                    else:
                        p_lines.append(f"- `{pid}` ({prun.get('status')})")
                p_lines.append(f"- 单次等待上限 {timeout_sec}s（MCP 安全阈值 {MAX_MCP_WAIT_SEC}s），请继续 `wait` 收回完整结果。")
                blocks.append("\n".join(p_lines))
            if res.get("missing"):
                blocks.append(f"## 未找到\n- {', '.join(res['missing'])}")
            return "\n\n---\n\n".join(blocks) if blocks else "无任务结果"

        if action == "summary":
            rid = str(args.get("run_id") or "").strip()
            r = get_run(rid)
            if not r:
                raise ValueError(f"未找到 run_id: {rid}")
            return _fmt_run_markdown(r, compact=True)

        if action == "retry_missing":
            rid = str(args.get("run_id") or "").strip()
            res = retry_missing_run(rid, background=True)
            retried = res.get("retried_agents") or []
            if not retried:
                return f"任务 `{rid}` 无缺失成员，已收齐。"
            return f"已为 `{rid}` 仅补跑缺失成员：{', '.join(retried)}（已成功成员未重跑）。用 `agenthub_jobs(action='wait', run_ids=['{rid}'])` 收回。"

        if action == "detail":
            rid = str(args.get("run_id") or "").strip()
            r = get_run(rid)
            if not r:
                raise ValueError(f"未找到 run_id: {rid}")
            return _fmt_run_markdown(r, compact=bool(args.get("compact", False)))

        if action == "pause":
            rid = str(args.get("run_id") or "").strip()
            res = pause_run(rid, reason=str(args.get("instruction") or "MCP 暂停"))
            return f"已暂停任务 `{rid}`" if res.get("ok") else f"暂停失败：{res.get('error')}"

        if action == "resume":
            rid = str(args.get("run_id") or "").strip()
            res = resume_run(rid, feedback=args.get("instruction"), detach=True)
            return f"已恢复任务 `{rid}`（worker pid={res.get('worker_pid')}）" if res.get("ok") else f"恢复失败：{res.get('error')}"

        if action == "steer":
            rid = str(args.get("run_id") or "").strip()
            res = steer_run(rid, str(args.get("instruction") or ""))
            return f"已向 `{rid}` 注入纠偏指令（待消费 {res.get('queued')} 条）" if res.get("ok") else f"注入失败：{res.get('error')}"

        if action == "cancel":
            rid = str(args.get("run_id") or "").strip()
            res = cancel_run(rid)
            return f"已取消任务 `{res['run_id']}`（终止进程数 {res['killed']}）"

        limit = max(1, min(100, int(args.get("limit") or 15)))
        rows = list_runs(limit=limit)
        lines = [f"## Agent Hub 任务列表（{len(rows)} 条）"]
        for r in rows:
            ss = r.get("step_summary") or {}
            prog = f" [{ss.get('succeeded', 0)}/{ss.get('total', 0)}]" if ss.get("total") else ""
            lines.append(f"- `{r['id']}` [{r['kind']}/{r['mode']}] **{r['title']}** — {r['status']}{prog} ({', '.join(r.get('agents') or [])})")
        return "\n".join(lines)

    raise ValueError(f"未知工具: {name}")


def _write_message(msg: Dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _dispatch_request(req: Dict[str, Any]) -> None:
    msg_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    try:
        if method == "initialize":
            req_ver = params.get("protocolVersion")
            proto = req_ver if req_ver in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": proto,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "agent-hub-orchestrator", "version": VERSION},
                    },
                }
            )
        elif method == "ping":
            _write_message({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            _write_message({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _get_tools()}})
        elif method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") or {}
            try:
                text = _handle_tool_call(tname, targs)
                _write_message(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {"content": [{"type": "text", "text": text}], "isError": False},
                    }
                )
            except Exception as exc:
                sys.stderr.write(f"[agenthub-mcp] tool {tname} failed:\n{traceback.format_exc()}\n")
                sys.stderr.flush()
                _write_message(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {"content": [{"type": "text", "text": f"执行失败：{exc}"}], "isError": True},
                    }
                )
        else:
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )
    except Exception as exc:
        sys.stderr.write(f"[agenthub-mcp] error handling {method}: {exc}\n")
        sys.stderr.flush()
        _write_message(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }
        )


def serve_stdio() -> None:
    init_db()
    workers: List[threading.Thread] = []
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            sys.stderr.write(f"[agenthub-mcp] invalid JSON: {exc}\n")
            sys.stderr.flush()
            continue

        if req.get("id") is None:
            continue

        t = threading.Thread(target=_dispatch_request, args=(req,), daemon=False)
        t.start()
        workers.append(t)
        workers = [w for w in workers if w.is_alive()]

    # Wait for all in-flight request threads on EOF so piped clients receive every response.
    for w in workers:
        w.join()


if __name__ == "__main__":
    serve_stdio()
