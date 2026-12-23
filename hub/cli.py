"""Command-line entry point for Agent Hub v0.8 (including `/swarm` parallel `agenthub run`, `watchdog`, and `doctor`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from . import AGENT_META, DEFAULT_HOST, DEFAULT_PORT, VERSION, data_dir, get_agent_meta, providers
from .adapters import normalize_model_spec
from .db import get_run, init_db, list_runs, list_worktrees, update_budget, update_watchdog_config
from .handoff import compress_session, launch_handoff_to_antigravity, read_handoff_bundle
from .longrun import execute_worker_run, pause_run, resume_run, steer_run
from .mcp_server import serve_stdio
from .orchestrator import quick_ping, start_dispatch, start_roundtable, start_run
from .server import build_limits_payload, run_server
from .telemetry import get_models_overview, get_overview, rank_agents
from .watchdog import list_watchdog_payload, poll_once
from .worktree import discard_worktree, get_worktree_diff, merge_worktree, prune_worktrees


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
    p_wt_merge = p_wt_sub.add_parser("merge")
    p_wt_merge.add_argument("wt_id")
    p_wt_merge.add_argument("--squash", action="store_true")
    p_wt_merge.add_argument("--keep", action="store_true")
    p_wt_merge.add_argument("--message", default=None)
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
    p_run.add_argument("--model", default="", help="本次覆盖的模型（如 GLM-5.3 或 glm5.3 high）")
    p_run.add_argument("--effort", default="", help="本次覆盖的推理强度（low|medium|high|xhigh|max）")
    p_run.add_argument("--mode", choices=["readonly", "worktree", "write"], default="readonly")
    p_run.add_argument("--cwd", dest="project_path", default=None)
    p_run.add_argument("--files", nargs="*", default=None)
    p_run.add_argument("--title", default=None)
    p_run.add_argument("--idle-timeout", type=int, default=75)
    p_run.add_argument("--max-timeout", type=int, default=300)
    p_run.add_argument("--long-run", action="store_true", help="长程单次模式（解除 8 轮限制、默认最长 2h）")
    p_run.add_argument("--loop", action="store_true", help="持续循环模式（按轮次/停止标记/间隔续跑）")
    p_run.add_argument("--max-rounds", type=int, default=10, help="Loop 最大轮次（1..100）")
    p_run.add_argument("--interval", type=int, default=15, help="Loop 轮间间隔秒数")
    p_run.add_argument("--stop-marker", default="", help="检测到该标记后提前收敛结束")
    p_run.add_argument("--min-quota", type=float, default=10.0, help="最低剩余额度自动暂停阈值 %%")
    p_run.add_argument("--detach", action="store_true", help="脱机独立后台进程运行，立即返回 run_id")
    p_run.add_argument("--allow-read-tools", action="store_true", default=None)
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
    p_mod.add_argument("spec", nargs="?", help="模型规格（如 GLM-5.3$high）")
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
        if args.wt_cmd == "merge":
            res = merge_worktree(
                args.wt_id,
                strategy=("squash" if args.squash else "merge"),
                commit_message=args.message,
                cleanup=not args.keep,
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
            if not args.agent_id or args.agent_id not in get_agent_meta() or not args.spec:
                print("用法：agenthub models set <agent_id> <spec>", file=sys.stderr)
                return 2
            norm = normalize_model_spec(args.agent_id, args.spec)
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
        if args.model or args.effort:
            models_map = {chosen[0]: normalize_model_spec(chosen[0], args.model, effort=args.effort or None)}

        exec_profile = "loop" if args.loop else ("long" if args.long_run else "standard")
        idle_val = 600 if (exec_profile in ("long", "loop") and args.idle_timeout == 75) else args.idle_timeout
        max_val = 7200 if (exec_profile in ("long", "loop") and args.max_timeout == 300) else args.max_timeout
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
            execution_profile=exec_profile,
            loop_interval_sec=args.interval,
            stop_marker=args.stop_marker,
            min_quota_pct=args.min_quota,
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
