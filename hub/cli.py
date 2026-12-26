"""Command-line entry point for Agent Hub v0.8 (including `/swarm` parallel `agenthub run`, `watchdog`, and `doctor`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import AGENT_META, DEFAULT_HOST, DEFAULT_PORT, VERSION, data_dir, get_agent_meta, providers
from .adapters import merge_model_spec_update, normalize_model_spec
from .companion import get_thread as get_companion_thread, list_threads as list_companion_threads, pick_economy_target, send_message as send_companion_message
from .db import get_run, init_db, list_budgets, list_runs, list_worktrees, update_budget, update_watchdog_config
from .handoff import compress_session, launch_handoff_to_antigravity, read_handoff_bundle
from .logging_util import collect_diagnostics, export_diagnostics_file
from .longrun import execute_worker_run, pause_run, resume_run, steer_run
from .mcp_server import serve_stdio
from .memory import clear_all_memories, index_all_memories, memory_stats, search_memories
from .orchestrator import quick_ping, retry_missing_run, start_dispatch, start_roundtable, start_run
from .proactive import generate_proactive_insights, list_insights
from .server import build_limits_payload, run_server
from .telemetry import get_models_overview, get_overview, rank_agents
from .watchdog import list_watchdog_payload, poll_once
from .worktree import discard_worktree, get_worktree_diff, merge_worktree, prune_worktrees, verify_worktree


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: Optional[List[str]] = None) -> int:
    init_db()
    parser = argparse.ArgumentParser(prog="agenthub", description=f"Agent Hub v{VERSION} 多 Agent 总控调度 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="启动本地 Studio HTTP 工作台服务")
    p_serve.add_argument("--host", default=DEFAULT_HOST)
    p_serve.add_argument("--port", type=int, default=DEFAULT_PORT)

    sub.add_parser("mcp", help="以 Stdio 模式启动 MCP Server")

    p_ov = sub.add_parser("overview", help="查看全部已加载 Agent 的额度、模型、分级与状态")
    p_ov.add_argument("--json", action="store_true")
    p_ov.add_argument("--force", action="store_true")

    p_doc = sub.add_parser("doctor", help="诊断全部已加载 Agent 的安装、CLI 版本、分级与即插即用提示")
    p_doc.add_argument("--json", action="store_true")
    p_doc.add_argument("--force", action="store_true")

    p_test = sub.add_parser("test", help="对指定 Agent CLI 执行一次只读连通性测试")
    p_test.add_argument("agent_id", help="Provider ID")

    p_lim = sub.add_parser("limits", help="输出统一 /v1/limits 可观测性快照")
    p_lim.add_argument("--tier", default=None)
    p_lim.add_argument("--agent", default=None)
    p_lim.add_argument("--force", action="store_true")
    p_lim.add_argument("--json", action="store_true")

    p_prov = sub.add_parser("provider", help="管理声明式 Provider 插件（list/validate/init）")
    p_prov_sub = p_prov.add_subparsers(dest="provider_cmd", required=True)
    p_prov_list = p_prov_sub.add_parser("list", help="列出全部已加载 Provider")
    p_prov_list.add_argument("--json", action="store_true")
    p_prov_val = p_prov_sub.add_parser("validate", help="校验 manifest JSON 文件或全部目录")
    p_prov_val.add_argument("path", nargs="?", default=None)
    p_prov_init = p_prov_sub.add_parser("init", help="生成新的 Provider manifest 模板")
    p_prov_init.add_argument("id")
    p_prov_init.add_argument("--name", default=None)
    p_prov_init.add_argument("--binary", default=None)
    p_prov_init.add_argument("--out", default=None)

    p_wt = sub.add_parser("worktree", help="管理隔离 Git Worktree 生命周期（list/diff/merge/discard/prune）")
    p_wt_sub = p_wt.add_subparsers(dest="wt_cmd", required=True)
    p_wt_list = p_wt_sub.add_parser("list")
    p_wt_list.add_argument("--run", dest="run_id", default=None)
    p_wt_list.add_argument("--status", default=None)
    p_wt_list.add_argument("--json", action="store_true")
    p_wt_diff = p_wt_sub.add_parser("diff")
    p_wt_diff.add_argument("wt_id")
    p_wt_diff.add_argument("--json", action="store_true")
    p_wt_verify = p_wt_sub.add_parser("verify", help="在隔离 Worktree 内运行独立验收命令/复核门禁")
    p_wt_verify.add_argument("wt_id")
    p_wt_verify.add_argument("--cmd", dest="verify_cmd", default=None)
    p_wt_verify.add_argument("--reviewer", dest="verify_agent", default=None)
    p_wt_verify.add_argument("--timeout", type=int, default=180)
    p_wt_verify.add_argument("--json", action="store_true")
    p_wt_merge = p_wt_sub.add_parser("merge")
    p_wt_merge.add_argument("wt_id")
    p_wt_merge.add_argument("--squash", action="store_true")
    p_wt_merge.add_argument("--keep", action="store_true")
    p_wt_merge.add_argument("--message", default=None)
    p_wt_merge.add_argument("--verify-cmd", default=None)
    p_wt_merge.add_argument("--verify-agent", default=None)
    p_wt_merge.add_argument("--require-verified", action="store_true")
    p_wt_merge.add_argument("--json", action="store_true")
    p_wt_discard = p_wt_sub.add_parser("discard")
    p_wt_discard.add_argument("wt_id")
    p_wt_discard.add_argument("--json", action="store_true")
    p_wt_prune = p_wt_sub.add_parser("prune")
    p_wt_prune.add_argument("--project", dest="project_path", default=None)
    p_wt_prune.add_argument("--dry-run", action="store_true")
    p_wt_prune.add_argument("--json", action="store_true")

    # Fast `/swarm` parallel bridge: creates a tracked run visible on Menubar ⚡N & Studio
    p_run = sub.add_parser("run", help="执行单个外部 Agent 任务并写入 hub.db（供 /swarm 并行调用）")
    p_run.add_argument("--agent", default="auto", help="Agent ID 或 auto")
    p_run.add_argument("--task-type", default="code", help="任务类型：code|frontend|analysis|plan|verify|doc|research|general")
    p_run.add_argument("--model", default="", help="本次覆盖的模型（如 GLM-5.3 或 minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4）")
    p_run.add_argument("--effort", default="", help="本次覆盖的推理强度（low|medium|high|xhigh|max）")
    p_run.add_argument("--advisor", default=None, help="MiniMax 顾问/规划模型（如 minimax/MiniMax-M4、m4、off 关闭）")
    p_run.add_argument("--mode", choices=["readonly", "worktree", "write"], default="readonly")
    p_run.add_argument("--cwd", dest="project_path", default=None)
    p_run.add_argument("--files", nargs="*", default=None)
    p_run.add_argument("--title", default=None)
    p_run.add_argument("--idle-timeout", type=int, default=None, help="可选覆盖空闲超时秒数（默认由自适应引擎计算）")
    p_run.add_argument("--max-timeout", type=int, default=None, help="可选覆盖软总时长秒数（默认由自适应引擎计算）")
    p_run.add_argument("--timeout-preset", choices=["auto", "fast", "relaxed"], default="auto", help="自适应超时档位：auto|fast|relaxed")
    p_run.add_argument("--long-run", action="store_true", help="长程单次模式（解除 8 轮限制、默认最长 2h）")
    p_run.add_argument("--loop", action="store_true", help="持续循环模式（按轮次/停止标记/间隔续跑）")
    p_run.add_argument("--max-rounds", type=int, default=10, help="Loop 最大轮次（1..100）")
    p_run.add_argument("--interval", type=int, default=15, help="Loop 轮间间隔秒数")
    p_run.add_argument("--stop-marker", default="", help="检测到该标记后提前收敛结束")
    p_run.add_argument("--min-quota", type=float, default=10.0, help="最低剩余额度自动暂停阈值 %%")
    p_run.add_argument("--verify-cmd", default=None, help="独立验收命令（仅 write/worktree/loop 生效）")
    p_run.add_argument("--verify-agent", default=None, help="独立只读验收 Agent（严禁与写入 Agent 相同）")
    p_run.add_argument("--detach", action="store_true", help="脱机独立后台进程运行，立即返回 run_id")
    p_run.add_argument("--allow-read-tools", action="store_true", default=None)
    p_run.add_argument("--selection", choices=["strict", "prefer", "auto"], default=None, help="成员选择策略：strict 点名锁定；prefer 允许备援；auto 自动路由")
    p_run.add_argument("--no-fallback", action="store_true")
    p_run.add_argument("--exclude", default="", help="逗号分隔的排除 Agent ID")
    p_run.add_argument("--include-dormant", action="store_true", help="允许自动调度处于休眠状态的 Agent")
    p_run.add_argument("--avoid-zcode-financial", action="store_true")
    p_run.add_argument("--json", action="store_true")
    p_run.add_argument("prompt", help="任务提示词")

    p_ctl = sub.add_parser("ctl", help="控制长程/循环任务（pause/resume/steer）")
    p_ctl.add_argument("ctl_action", choices=["pause", "resume", "steer"])
    p_ctl.add_argument("run_id")
    p_ctl.add_argument("--message", "-m", default="")
    p_ctl.add_argument("--auto-resume", action="store_true")
    p_ctl.add_argument("--json", action="store_true")

    p_worker = sub.add_parser("_worker")
    p_worker.add_argument("run_id")

    p_mod = sub.add_parser("models", help="查看或设置各 Agent 的默认模型与推理强度")
    p_mod.add_argument("action", nargs="?", choices=["set"], help="可选：set")
    p_mod.add_argument("agent_id", nargs="?", help="Agent ID（配合 set 使用）")
    p_mod.add_argument("spec", nargs="?", help="模型规格（如 GLM-5.3$high 或 minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4）")
    p_mod.add_argument("--advisor", default=None, help="可选：MiniMax 顾问/规划模型（如 minimax/MiniMax-M4、m4、off、空串跟随 CLI 默认）")
    p_mod.add_argument("--json", action="store_true")

    p_rt = sub.add_parser("roundtable", help="发起多 Agent 圆桌共创")
    p_rt.add_argument("--title", required=True)
    p_rt.add_argument("--topic", required=True)
    p_rt.add_argument("--agents", help="逗号分隔的 Agent ID")
    p_rt.add_argument("--project", dest="project_path")
    p_rt.add_argument("--rounds", type=int, default=2)
    p_rt.add_argument("--allow-read-tools", action="store_true")
    p_rt.add_argument("--synthesizer", default="auto")
    p_rt.add_argument("--timeout", type=int, default=300)
    p_rt.add_argument("--json", action="store_true")

    p_dp = sub.add_parser("dispatch", help="派发单/多 Agent 任务")
    p_dp.add_argument("--title", required=True)
    p_dp.add_argument("--prompt", required=True)
    p_dp.add_argument("--agents", required=True, help="逗号分隔的 Agent ID")
    p_dp.add_argument("--project", dest="project_path")
    p_dp.add_argument("--mode", choices=["readonly", "worktree", "write"], default="readonly")
    p_dp.add_argument("--timeout", type=int, default=300)
    p_dp.add_argument("--json", action="store_true")

    p_runs = sub.add_parser("runs", help="查看历史共创与派单记录")
    p_runs.add_argument("run_id", nargs="?")
    p_runs.add_argument("--json", action="store_true")

    p_rm = sub.add_parser("retry-missing", help="仅补跑指定任务中缺失的成员（不重跑已成功成员）")
    p_rm.add_argument("run_id")
    p_rm.add_argument("--sync", action="store_true")
    p_rm.add_argument("--json", action="store_true")

    p_demo = sub.add_parser("demo", help="零成本离线演示：双 CLI 独立复核 → 缺 1 份 → 仅补跑缺失成员收齐 2/2")
    p_demo.add_argument("--json", action="store_true")

    p_wd = sub.add_parser("watchdog", help="Antigravity 上下文看门狗与增量交接单（status/compress/handoff/config）")
    p_wd_sub = p_wd.add_subparsers(dest="wd_cmd", required=True)
    p_wd_st = p_wd_sub.add_parser("status", help="查看活跃窗口水位与交接单状态")
    p_wd_st.add_argument("--project", dest="project_path", default=None)
    p_wd_st.add_argument("--scan", action="store_true")
    p_wd_st.add_argument("--json", action="store_true")
    p_wd_cmp = p_wd_sub.add_parser("compress", help="立即为指定窗口生成或增量更新 HANDOFF.md")
    p_wd_cmp.add_argument("conv_id")
    p_wd_cmp.add_argument("--full", action="store_true")
    p_wd_cmp.add_argument("--json", action="store_true")
    p_wd_ho = p_wd_sub.add_parser("handoff", help="查看/复制交接指令并可选切到 Antigravity")
    p_wd_ho.add_argument("conv_id")
    p_wd_ho.add_argument("--copy", action="store_true")
    p_wd_ho.add_argument("--open", action="store_true")
    p_wd_ho.add_argument("--full-text", action="store_true")
    p_wd_ho.add_argument("--json", action="store_true")
    p_wd_cfg = p_wd_sub.add_parser("config", help="查看或修改看门狗与压缩引擎配置")
    p_wd_cfg.add_argument("--agent", default=None)
    p_wd_cfg.add_argument("--model", default=None)
    p_wd_cfg.add_argument("--yellow-tokens", type=int, default=None)
    p_wd_cfg.add_argument("--red-tokens", type=int, default=None)
    p_wd_cfg.add_argument("--notify-yellow", type=int, choices=[0, 1], default=None)
    p_wd_cfg.add_argument("--notify-red", type=int, choices=[0, 1], default=None)
    p_wd_cfg.add_argument("--auto-compress", type=int, choices=[0, 1], default=None)
    p_wd_cfg.add_argument("--archive-days", type=int, default=None)
    p_wd_cfg.add_argument("--json", action="store_true")

    p_comp = sub.add_parser("companion", help="桌宠伴侣对话与低成本后台慢跑（ask/bg/economy/threads）")
    p_comp_sub = p_comp.add_subparsers(dest="comp_cmd", required=True)
    p_comp_ask = p_comp_sub.add_parser("ask", help="向桌宠发送轻聊消息")
    p_comp_ask.add_argument("message")
    p_comp_ask.add_argument("--thread", default=None)
    p_comp_ask.add_argument("--cwd", dest="project_path", default=None)
    p_comp_ask.add_argument("--json", action="store_true")
    p_comp_bg = p_comp_sub.add_parser("bg", help="用经济档模型在后台慢跑任务")
    p_comp_bg.add_argument("message")
    p_comp_bg.add_argument("--loop", action="store_true")
    p_comp_bg.add_argument("--max-rounds", type=int, default=5)
    p_comp_bg.add_argument("--cwd", dest="project_path", default=None)
    p_comp_bg.add_argument("--json", action="store_true")
    p_comp_eco = p_comp_sub.add_parser("economy", help="查看当前省钱自动路由推荐与今日预算")
    p_comp_eco.add_argument("--json", action="store_true")
    p_comp_th = p_comp_sub.add_parser("threads", help="列出历史对话线程")
    p_comp_th.add_argument("--json", action="store_true")

    p_mem = sub.add_parser("memory", help="跨 Agent 本地脱敏记忆索引（index/search/clear）")
    p_mem_sub = p_mem.add_subparsers(dest="mem_cmd", required=True)
    p_mem_idx = p_mem_sub.add_parser("index", help="增量索引本机各 Agent 聊天记录")
    p_mem_idx.add_argument("--force", action="store_true")
    p_mem_idx.add_argument("--json", action="store_true")
    p_mem_s = p_mem_sub.add_parser("search", help="搜索跨 Agent 本地记忆")
    p_mem_s.add_argument("query", nargs="?", default="")
    p_mem_s.add_argument("--agent", default=None)
    p_mem_s.add_argument("--limit", type=int, default=12)
    p_mem_s.add_argument("--json", action="store_true")
    p_mem_clr = p_mem_sub.add_parser("clear", help="清空本地记忆库")
    p_mem_clr.add_argument("--json", action="store_true")

    p_pro = sub.add_parser("proactive", help="主动反思反馈（run/list）")
    p_pro_sub = p_pro.add_subparsers(dest="pro_cmd", required=True)
    p_pro_run = p_pro_sub.add_parser("run", help="立即执行一次主动复盘")
    p_pro_run.add_argument("--no-llm", action="store_true")
    p_pro_run.add_argument("--json", action="store_true")
    p_pro_list = p_pro_sub.add_parser("list", help="列出主动反馈洞察")
    p_pro_list.add_argument("--json", action="store_true")

    p_diag = sub.add_parser("diagnostics", help="查看或导出脱敏诊断报告")
    p_diag.add_argument("--export", action="store_true")
    p_diag.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "_worker":
        return execute_worker_run(args.run_id)

    if args.cmd == "ctl":
        if args.ctl_action == "pause":
            res = pause_run(args.run_id, reason=args.message or "CLI 手动暂停")
        elif args.ctl_action == "resume":
            res = resume_run(args.run_id, feedback=args.message or None, detach=True)
        else:
            res = steer_run(args.run_id, args.message, auto_resume=args.auto_resume)
        if args.json:
            _print_json(res)
        else:
            print(f"{args.ctl_action}: {args.run_id} -> {'ok' if res.get('ok') else res.get('error')}")
        return 0 if res.get("ok") else 1

    if args.cmd == "serve":
        run_server(host=args.host, port=args.port)
        return 0

    if args.cmd == "mcp":
        serve_stdio()
        return 0

    if args.cmd == "overview":
        ov = get_overview(force=args.force)
        if args.json:
            _print_json(ov)
            return 0
        for tip in ov["routing"]["tips"]:
            print(f"• {tip}")
        print()
        for a in ov["agents"]:
            cli = a["cli"]["version"] if a["cli"]["available"] else "未安装"
            model_spec = a["models"]["currentSpec"] or "-"
            quota = a.get("quota") or {}
            q_str = quota.get("summary") or ""
            if quota.get("remainingPercent") is not None:
                q_str = f"剩 {quota['remainingPercent']}% · {q_str}"
            print(f"[{a.get('tier', 'active'):<11}] {a['name']:<16} {a['health']['status']:<12} 分:{a['health']['score']:<3} 模型:{model_spec:<22} CLI:{cli:<10} {q_str}")
        return 0

    if args.cmd == "doctor":
        ov = get_overview(force=args.force)
        report = []
        for a in ov["agents"]:
            cli = a["cli"]
            tier = a.get("tier", "active")
            if tier == "uninstalled":
                state = "uninstalled"
            elif tier == "dormant":
                state = "dormant"
            elif cli.get("needsSetup"):
                state = "needs_setup"
            elif a["health"]["status"] == "cooldown":
                state = "cooldown"
            elif a["health"]["status"] in ("ready", "budget_warn"):
                state = "ready"
            else:
                state = str(a["health"]["status"])
            hint = ""
            if tier == "uninstalled":
                hint = a.get("installHint") or ""
            elif cli.get("needsSetup"):
                hint = str(cli.get("note") or "")
            report.append(
                {
                    "id": a["id"],
                    "name": a["name"],
                    "tier": tier,
                    "state": state,
                    "cli_available": bool(cli.get("available")),
                    "cli_version": cli.get("version"),
                    "cli_path": cli.get("path"),
                    "installed": bool(a.get("installed")),
                    "hint": hint,
                }
            )
        if args.json:
            _print_json({"version": VERSION, "agents": report})
            return 0
        print(f"Agent Hub v{VERSION} 诊断报告（{len(report)} 个 Agent）")
        print("-" * 78)
        for item in report:
            ver = item["cli_version"] or ("未检测到 CLI" if not item["cli_available"] else "未知版本")
            print(f"[{item['tier']:<11}] {item['name']:<16} {item['state']:<12} {ver}")
            if item["hint"]:
                print(f"              提示: {item['hint']}")
        return 0

    if args.cmd == "limits":
        payload = build_limits_payload(tier_filter=args.tier, agent_filter=args.agent, force=args.force)
        if args.json:
            _print_json(payload)
            return 0
        s = payload["summary"]
        print(
            f"Agent Hub v{VERSION} /v1/limits | 就绪 {s['readyExternalCount']} | "
            f"活跃任务 {s['activeRunsCount']} | 今日估算 ${s['estimatedTodayUSD']:.2f} / 7天 ${s['estimatedWeekUSD']:.2f}"
        )
        for p in payload["providers"]:
            rem = p["quota"].get("remainingPercent")
            rem_s = f"剩 {rem:g}%" if rem is not None else "-"
            pace_s = (p.get("pace") or {}).get("etaText") or ""
            cost_s = f"${(p.get('costEstimate') or {}).get('weekUSD', 0):.2f}/wk(est)"
            print(f"  [{p['tier']:<11}] {p['id']:<12} {p['health']:<12} {rem_s:<10} {cost_s:<16} {pace_s}")
        return 0

    if args.cmd == "provider":
        if args.provider_cmd == "list":
            reg = providers.load_registry(force=True)
            rows = [providers.public_manifest_summary(m) for m in reg.values()]
            if args.json:
                _print_json({"schema_version": providers.SCHEMA_VERSION, "providers": rows})
                return 0
            for r in rows:
                tag = "user" if r["is_user"] else r["invoke"].get("adapter", "builtin")
                print(f"[{tag:<11}] {r['id']:<12} {r['name']:<18} bin={r['discovery'].get('binary') or '-'}")
            return 0
        if args.provider_cmd == "validate":
            targets: List[Path] = []
            if args.path:
                targets.append(Path(args.path).expanduser())
            else:
                for d in providers.provider_dirs():
                    if d.is_dir():
                        targets.extend(p for p in sorted(d.glob("*.json")) if p.name != "registry.json")
            all_errors: List[str] = []
            for tp in targets:
                try:
                    raw = json.loads(tp.read_text(encoding="utf-8"))
                except Exception as exc:
                    all_errors.append(f"{tp.name}: JSON parse error: {exc}")
                    continue
                all_errors.extend(providers.validate_manifest(raw, tp))
            if all_errors:
                for err in all_errors:
                    print(f"✗ {err}", file=sys.stderr)
                return 1
            print(f"✓ 校验通过（{len(targets)} 个 provider manifest）")
            return 0
        if args.provider_cmd == "init":
            tpl = providers.scaffold_manifest(args.id, name=args.name, binary=args.binary)
            out_path = Path(args.out).expanduser() if args.out else (data_dir() / "providers" / f"{tpl['id']}.json")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"已生成 provider manifest: {out_path}")
            return 0

    if args.cmd == "worktree":
        if args.wt_cmd == "list":
            rows = list_worktrees(run_id=args.run_id, status=args.status)
            if args.json:
                _print_json({"worktrees": rows})
                return 0
            if not rows:
                print("暂无 worktree 记录")
                return 0
            for w in rows:
                print(f"{w['id']}  {w['status']:<10}  {w['agent_id']:<12}  {w['branch_name']}  ({w['run_id']})")
            return 0
        if args.wt_cmd == "diff":
            res = get_worktree_diff(args.wt_id)
            if args.json:
                _print_json(res)
                return 0
            print(f"{res['id']} | {res['branch_name']} | ahead={res['ahead_commits']} | files={len(res['files'])}")
            if res["stat"]:
                print(res["stat"])
            if res["diff"]:
                print("\n" + res["diff"])
            return 0
        if args.wt_cmd == "verify":
            res = verify_worktree(
                args.wt_id,
                verify_cmd=args.verify_cmd,
                verify_agent=args.verify_agent,
                timeout_sec=args.timeout,
            )
            if args.json:
                _print_json(res)
            else:
                ver = res.get("verification") or {}
                print("验收通过" if res.get("ok") else (res.get("error") or f"验收未通过：{ver.get('status')}"))
            return 0 if res.get("ok") else 1
        if args.wt_cmd == "merge":
            res = merge_worktree(
                args.wt_id,
                strategy=("squash" if args.squash else "merge"),
                commit_message=args.message,
                cleanup=not args.keep,
                verify_cmd=args.verify_cmd,
                verify_agent=args.verify_agent,
                require_verified=bool(args.require_verified),
            )
            if args.json:
                _print_json(res)
            else:
                print("合并成功" if res.get("ok") else res.get("error", "合并失败"))
            return 0 if res.get("ok") else 1
        if args.wt_cmd == "discard":
            res = discard_worktree(args.wt_id)
            if args.json:
                _print_json(res)
            else:
                print("已丢弃并清理 worktree" if res.get("ok") else res.get("error", "操作失败"))
            return 0 if res.get("ok") else 1
        if args.wt_cmd == "prune":
            res = prune_worktrees(project_path=args.project_path, dry_run=args.dry_run)
            if args.json:
                _print_json(res)
            else:
                mode_lbl = "演练" if args.dry_run else "已清理"
                print(f"{mode_lbl} {len(res['pruned'])} 项，跳过 {len(res['skipped'])} 项")
            return 0

    if args.cmd == "models":
        if args.action == "set":
            if not args.agent_id or args.agent_id not in get_agent_meta() or (not args.spec and args.advisor is None):
                print("用法：agenthub models set <agent_id> <spec> [--advisor <model|off>]", file=sys.stderr)
                return 2
            cur_default = str((list_budgets().get(args.agent_id) or {}).get("default_model") or "")
            has_adv = args.advisor is not None
            norm = merge_model_spec_update(
                args.agent_id,
                cur_default,
                default_model=args.spec if args.spec else None,
                advisor=args.advisor if has_adv else None,
                has_advisor=has_adv,
            )
            budget = update_budget(args.agent_id, default_model=norm)
            if args.json:
                _print_json({"ok": True, "agent_id": args.agent_id, "default_model": budget["default_model"]})
            else:
                print(f"{args.agent_id} 默认模型已更新为：{budget['default_model'] or '(CLI 默认)'}")
            return 0
        data = get_models_overview()
        if args.json:
            _print_json(data)
            return 0
        for aid, info in data["models"].items():
            opts = ", ".join(o["id"] for o in info["options"][:8])
            more = f" (+{len(info['options']) - 8})" if len(info["options"]) > 8 else ""
            print(f"{aid:<12} 当前: {info['currentSpec'] or '-':<28} 可选: {opts}{more}")
        return 0

    if args.cmd == "run":
        raw_agent = (args.agent or "auto").strip().lower()
        excl = [x.strip() for x in (args.exclude or "").split(",") if x.strip()]
        if raw_agent == "auto":
            picked = rank_agents(
                args.task_type, count=1,
                exclude_agents=excl,
                avoid_zcode_financial=args.avoid_zcode_financial,
                include_dormant=args.include_dormant,
            )
            if not picked:
                print("错误：当前没有健康的外部 Agent 可用", file=sys.stderr)
                return 1
            chosen = picked
        else:
            if raw_agent not in get_agent_meta():
                print(f"错误：未知 Agent ID `{raw_agent}`", file=sys.stderr)
                return 2
            chosen = [raw_agent]

        models_map = None
        if args.model or args.effort or args.advisor is not None:
            cur_default = str((list_budgets().get(chosen[0]) or {}).get("default_model") or "")
            has_adv = args.advisor is not None
            models_map = {
                chosen[0]: merge_model_spec_update(
                    chosen[0],
                    cur_default,
                    default_model=args.model if args.model else None,
                    effort=args.effort if args.effort else None,
                    advisor=args.advisor if has_adv else None,
                    has_advisor=has_adv,
                )
            }

        exec_profile = "loop" if args.loop else ("long" if args.long_run else "standard")
        idle_val = 600 if (exec_profile in ("long", "loop") and args.idle_timeout is None) else args.idle_timeout
        max_val = 7200 if (exec_profile in ("long", "loop") and args.max_timeout is None) else args.max_timeout
        run = start_run(
            kind=args.mode if args.mode in ("worktree", "write") else "delegate",
            title=args.title,
            prompt=args.prompt,
            agents=chosen,
            task_type=args.task_type,
            models=models_map,
            project_path=args.project_path,
            mode=args.mode,
            files=args.files,
            rounds=(args.max_rounds if exec_profile == "loop" else 1),
            allow_read_tools=args.allow_read_tools,
            exclude_agents=excl,
            avoid_zcode_financial=args.avoid_zcode_financial,
            include_dormant=args.include_dormant,
            auto_fallback=(False if exec_profile in ("long", "loop") else not args.no_fallback),
            idle_timeout_sec=idle_val,
            max_timeout_sec=max_val,
            timeout_preset=args.timeout_preset,
            enforce_priority=(raw_agent == "auto"),
            selection=(args.selection or ("auto" if raw_agent == "auto" else "strict")),
            execution_profile=exec_profile,
            loop_interval_sec=args.interval,
            stop_marker=args.stop_marker,
            min_quota_pct=args.min_quota,
            verify_cmd=args.verify_cmd,
            verify_agent=args.verify_agent,
            detach=args.detach,
            background=bool(args.detach),
        )
        if args.detach and not args.json:
            print(f"已在后台启动独立任务：{run['id']} ({exec_profile}) -> agenthub runs {run['id']}")
            return 0
        if args.json:
            _print_json(run)
        else:
            steps = run.get("steps") or []
            winner = next((s for s in reversed(steps) if s["status"] == "succeeded" and s["output_text"]), None)
            if winner:
                print(winner["output_text"])
            else:
                err = next((s["error_text"] for s in steps if s["error_text"]), f"运行失败 ({run['status']})")
                print(err, file=sys.stderr)
        return 0 if run["status"] == "succeeded" else 1

    if args.cmd == "test":
        res = quick_ping(args.agent_id)
        _print_json(res)
        return 0 if res["ok"] else 1

    if args.cmd == "roundtable":
        ag = [x.strip() for x in args.agents.split(",") if x.strip()] if args.agents else None
        run = start_roundtable(
            title=args.title, topic=args.topic, agents=ag, project_path=args.project_path,
            rounds=args.rounds, allow_read_tools=args.allow_read_tools,
            synthesizer=args.synthesizer, max_timeout_sec=args.timeout, background=False,
        )
        if args.json:
            _print_json(run)
        else:
            print(f"完成：{run['id']} ({run['status']})")
            for s in run.get("steps") or []:
                print(f"\n=== [{s['round_label']}] {s['agent_id']} ({s['status']}, {s['duration_ms']}ms) ===")
                print(s["output_text"] or s["error_text"])
        return 0 if run["status"] == "succeeded" else 1

    if args.cmd == "dispatch":
        ag = [x.strip() for x in args.agents.split(",") if x.strip()]
        run = start_dispatch(
            title=args.title, prompt=args.prompt, agents=ag, project_path=args.project_path,
            mode=args.mode, max_timeout_sec=args.timeout, background=False,
        )
        if args.json:
            _print_json(run)
        else:
            print(f"完成：{run['id']} ({run['status']})")
            for s in run.get("steps") or []:
                print(f"\n=== {s['agent_id']} ({s['status']}) ===")
                print(s["output_text"] or s["error_text"])
                if s["diff_summary"]:
                    print(s["diff_summary"])
        return 0 if run["status"] == "succeeded" else 1

    if args.cmd == "watchdog":
        if args.wd_cmd == "status":
            if args.scan:
                poll_once()
            data = list_watchdog_payload(workspace_path=args.project_path, refresh=False)
            if args.json:
                _print_json(data)
                return 0
            cfg = data["config"]
            print(
                f"Antigravity Context Watchdog | 压缩引擎: {cfg['compressor_agent']}"
                + (f"/{cfg['compressor_model']}" if cfg.get("compressor_model") else "")
                + f" | 黄灯≥{cfg['yellow_tokens']//1000}K 红灯≥{cfg['red_tokens']//1000}K | 归档≥{cfg.get('archive_after_days', 3)}天"
            )
            sessions = data["sessions"]
            if not sessions:
                print("当前没有 72h 内活跃的顶层会话。")
                return 0
            for s in sessions:
                icon = "🔴" if s["alert_level"] == "red" else ("🟡" if s["alert_level"] == "yellow" else "🟢")
                tok_k = f"{s['context_tokens'] // 1000}K"
                ho = "交接就绪" if s["handoff_ready"] else ("短会话免压" if s.get("skip_auto_compress") else s["compress_status"])
                chain = f" 接力#{s['chain_depth']}" if s.get("parent_conv_id") else ""
                print(f"{icon} [{s['project_name']}] {s['conversation_id'][:8]}  {tok_k:>5}  均耗{s['avg_latency_sec']:>4.1f}s  [{ho}]{chain}  {s['title'][:40]}")
            return 0

        if args.wd_cmd == "compress":
            res = compress_session(args.conv_id, force_full=args.full, manual=True)
            if args.json:
                _print_json(res)
            elif res.get("ok"):
                print(f"已生成交接单 ({res['compressor_used']}): {res['handoff_path']}")
            else:
                print(f"压缩失败: {res.get('error')}", file=sys.stderr)
            return 0 if res.get("ok") else 1

        if args.wd_cmd == "handoff":
            if args.copy or args.open:
                res = launch_handoff_to_antigravity(args.conv_id, open_app=args.open, copy_prompt=args.copy)
                if args.json:
                    _print_json(res)
                else:
                    print(res.get("tip") or res.get("prompt") or res.get("error"))
                return 0 if res.get("ok") else 1
            bundle = read_handoff_bundle(args.conv_id)
            if args.json:
                _print_json(bundle)
            elif bundle.get("ok"):
                print(bundle["markdown"] if args.full_text else bundle["prompt"])
            else:
                print(bundle.get("error"), file=sys.stderr)
            return 0 if bundle.get("ok") else 1

        if args.wd_cmd == "config":
            upd = {}
            if args.agent is not None:
                upd["compressor_agent"] = args.agent
            if args.model is not None:
                upd["compressor_model"] = args.model
            if args.yellow_tokens is not None:
                upd["yellow_tokens"] = args.yellow_tokens
            if args.red_tokens is not None:
                upd["red_tokens"] = args.red_tokens
            if args.notify_yellow is not None:
                upd["notify_yellow"] = bool(args.notify_yellow)
            if args.notify_red is not None:
                upd["notify_red"] = bool(args.notify_red)
            if args.auto_compress is not None:
                upd["auto_compress"] = bool(args.auto_compress)
            if args.archive_days is not None:
                upd["archive_after_days"] = args.archive_days
            cfg = update_watchdog_config(**upd)
            _print_json(cfg)
            return 0

    if args.cmd == "companion":
        if args.comp_cmd == "economy":
            info = pick_economy_target()
            _print_json(info) if args.json else print(info["reason"])
            return 0
        if args.comp_cmd == "threads":
            rows = list_companion_threads()
            if args.json:
                _print_json(rows)
            else:
                for t in rows:
                    print(f"{t['id']}  ({t['message_count']} msgs)  {t['title']}")
            return 0
        if args.comp_cmd == "ask":
            res = send_companion_message(args.message, thread_id=args.thread, mode="chat", project_path=args.project_path, sync=True)
            _print_json(res) if args.json else print(res.get("content") or res.get("error"))
            return 0 if res.get("ok") else 1
        if args.comp_cmd == "bg":
            res = send_companion_message(
                args.message,
                mode=("loop" if args.loop else "background"),
                project_path=args.project_path,
                max_rounds=args.max_rounds,
            )
            _print_json(res) if args.json else print(f"run_id={res.get('run_id')} agent={res.get('agent_id')} model={res.get('model_spec')}" if res.get("ok") else res.get("error"))
            return 0 if res.get("ok") else 1

    if args.cmd == "memory":
        if args.mem_cmd == "index":
            res = index_all_memories(force=args.force)
            _print_json(res)
            return 0
        if args.mem_cmd == "search":
            items = search_memories(args.query, agent=args.agent, limit=args.limit)
            if args.json:
                _print_json({"items": items, "stats": memory_stats()})
            else:
                for it in items:
                    print(f"[{it['source_agent']}/{it['project_name']}] {it['title']} — {it['summary_text'][:80]}")
            return 0
        if args.mem_cmd == "clear":
            _print_json(clear_all_memories())
            return 0

    if args.cmd == "proactive":
        if args.pro_cmd == "run":
            res = generate_proactive_insights(manual=True, use_llm=not args.no_llm)
            _print_json(res)
            return 0
        if args.pro_cmd == "list":
            data = list_insights()
            if args.json:
                _print_json(data)
            else:
                for ins in data["insights"]:
                    print(f"[{ins['category']}/{ins['status']}] {ins['title']} — {ins['body']}")
            return 0

    if args.cmd == "diagnostics":
        res = export_diagnostics_file() if args.export else collect_diagnostics()
        _print_json(res)
        return 0

    if args.cmd == "retry-missing":
        res = retry_missing_run(args.run_id, background=not args.sync)
        if args.json:
            _print_json(res)
        else:
            retried = res.get("retried_agents") or []
            print(f"已补跑缺失成员：{', '.join(retried)}" if retried else "无缺失成员，已收齐。")
        return 0

    if args.cmd == "demo":
        import os
        import stat
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="agenthub_demo_") as tmp:
            tpath = Path(tmp)
            db_file = tpath / "hub.db"
            prov_dir = tpath / "providers"
            prov_dir.mkdir(parents=True)
            log_file = tpath / "calls.log"
            state_b = tpath / "b_calls.txt"

            cli_a = tpath / "mock_reviewer_a"
            cli_a.write_text(
                f"#!/bin/sh\necho a >> '{log_file}'\n"
                "echo '{\"finding\": \"缺少幂等键校验，建议补充唯一约束测试\"}'\n",
                encoding="utf-8",
            )
            cli_a.chmod(cli_a.stat().st_mode | stat.S_IEXEC)

            cli_b = tpath / "mock_reviewer_b"
            cli_b.write_text(
                f"#!/bin/sh\necho b >> '{log_file}'\n"
                f"if [ ! -f '{state_b}' ]; then\n"
                f"  echo 1 > '{state_b}'\n"
                "  echo 'simulated timeout' >&2\n"
                "  exit 1\n"
                "fi\n"
                "echo '{\"finding\": \"重试逻辑未限制最大退避上限，建议封顶 30s\"}'\n",
                encoding="utf-8",
            )
            cli_b.chmod(cli_b.stat().st_mode | stat.S_IEXEC)

            for aid, binary, name in (
                ("demo-a", str(cli_a), "Demo Reviewer A"),
                ("demo-b", str(cli_b), "Demo Reviewer B"),
            ):
                manifest = {
                    "schema_version": 1,
                    "id": aid,
                    "name": name,
                    "short": aid.upper(),
                    "color": "#2563eb",
                    "default_role": "Demo 复核员",
                    "discovery": {"binary": binary, "fallback_paths": [binary]},
                    "probe": {"version_args": ["--version"], "capabilities": ["invoke"]},
                    "quota": {"type": "none", "presets": []},
                    "usage": {"source": "none", "globs": [], "token_mapping": {"input_excludes_cache": True, "reasoning_in_output": False}},
                    "models": {"source": "static", "default_model": "mock", "default_effort": "", "efforts": [], "options": []},
                    "invoke": {"adapter": "declarative", "stream_format": "text", "base_args": [], "prompt_mode": "stdin", "env_allowlist": []},
                }
                (prov_dir / f"{aid}.json").write_text(json.dumps(manifest), encoding="utf-8")

            with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(tpath), "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_PROACTIVE": "1"}):
                init_db(db_file)
                from . import providers as _prov_mod
                _prov_mod.reload_registry()
                r1 = start_run(
                    kind="review",
                    title="Demo 双 CLI 独立复核",
                    prompt="检查示例改动中的幂等性与重试上限",
                    content="+ def charge(order_id):\n+     return api.post(order_id)\n",
                    agents=["demo-a", "demo-b"],
                    selection="strict",
                    auto_fallback=False,
                    background=False,
                )
                r2_wrap = retry_missing_run(r1["id"], background=False)
                r2 = r2_wrap["run"]
                calls = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
                summary = {
                    "ok": (
                        r1.get("outcome") == "partial"
                        and r2.get("outcome") == "complete"
                        and calls.count("a") == 1
                        and calls.count("b") == 2
                    ),
                    "first_pass": {"outcome": r1.get("outcome"), "coverage": r1.get("coverage")},
                    "retried_agents": r2_wrap.get("retried_agents"),
                    "after_retry": {"outcome": r2.get("outcome"), "coverage": r2.get("coverage")},
                    "invocations": {"demo-a": calls.count("a"), "demo-b": calls.count("b")},
                }
                if args.json:
                    _print_json(summary)
                else:
                    print("Agent Hub 零成本离线演示（无联网 / 无真实模型消耗）")
                    print(f"1) 首次双 CLI 复核 -> outcome={r1.get('outcome')}, coverage={r1.get('coverage')}")
                    print(f"2) 仅补跑缺失成员  -> retried={r2_wrap.get('retried_agents')}")
                    print(f"3) 补跑收齐结果    -> outcome={r2.get('outcome')}, coverage={r2.get('coverage')}")
                    tag_a = "未重跑" if calls.count("a") == 1 else "已重跑"
                    print(f"4) 实际调用次数    -> demo-a={calls.count('a')} ({tag_a}), demo-b={calls.count('b')}")
                return 0 if summary["ok"] else 1

    if args.cmd == "runs":
        if args.run_id:
            r = get_run(args.run_id)
            if not r:
                print("未找到任务", file=sys.stderr)
                return 1
            _print_json(r)
            return 0
        rows = list_runs(limit=30)
        if args.json:
            _print_json(rows)
            return 0
        for r in rows:
            print(f"{r['id']}  {r['kind']:<10}  {r['status']:<10}  {r['title']}  ({','.join(r['agents'])})")
        return 0

    return 0
