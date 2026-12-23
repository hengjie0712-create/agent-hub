"""Slim unified multi-agent orchestration engine with auto-fallback and progress streaming."""

from __future__ import annotations

import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import AGENT_META, AGENT_ORDER, events, get_agent_order
from .handoff import redact_secrets
from .worktree import create_run_worktrees
from .adapters import (
    apply_agent_persona,
    cancel_run_processes,
    clear_cancel_flag,
    is_cancelled,
    normalize_model_spec,
    run_agent,
)
from .db import (
    clear_cooldown,
    create_run,
    create_step,
    get_run,
    list_budgets,
    touch_run_heartbeat,
    update_run,
    update_step,
    utc_now,
)
from .telemetry import rank_agents

_EXECUTOR = ThreadPoolExecutor(max_workers=12)
_ROUND_MAX_CHARS = 3500
_SENSITIVE_NAME_TOKENS = (
    ".env", "credential", "credentials", "credential-secret",
    "id_rsa", "id_ed25519", "id_ecdsa", "authorized_keys",
    "hub.db", "token", "secret", "passwd", "password",
)
_SENSITIVE_EXACT_NAMES = {"auth.token", ".npmrc", ".pypirc", ".netrc"}
_SENSITIVE_ALLOW_NAMES = {"tokens.css", "design-tokens.css", "design_tokens.json"}
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")
_SENSITIVE_DIRS = {".ssh", ".gnupg", ".agenthub", ".workbuddy-key-fallback", ".aws", ".kube", ".docker"}


def pick_smart_agents(
    task_kind: str = "general",
    count: int = 2,
    exclude: Optional[List[str]] = None,
    exclude_agents: Optional[List[str]] = None,
    avoid_zcode_financial: bool = False,
    include_dormant: bool = False,
    include_qoder: bool = False,
) -> List[str]:
    """Delegates to zero-block telemetry.rank_agents()."""
    return rank_agents(
        task_kind=task_kind,
        count=count,
        exclude=exclude,
        exclude_agents=exclude_agents,
        avoid_zcode_financial=avoid_zcode_financial,
        include_dormant=include_dormant,
        include_qoder=include_qoder,
    )


def _snippet(text: str, limit: int = 220) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[-limit:]


def _publish_run_update(run: Optional[Dict[str, Any]]) -> None:
    if not run:
        return
    events.publish(
        "run_update",
        {
            "run_id": run.get("id"),
            "status": run.get("status"),
            "kind": run.get("kind"),
            "title": run.get("title"),
            "agents": run.get("agents") or [],
            "execution_profile": run.get("execution_profile") or "standard",
            "control_state": run.get("control_state") or "running",
            "pause_reason": run.get("pause_reason") or "",
            "updated_at": run.get("updated_at"),
            "finished_at": run.get("finished_at"),
        },
    )


def _update_run_and_emit(run_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    run = update_run(run_id, **fields)
    _publish_run_update(run)
    return run


def _publish_step_progress(
    *,
    run_id: str,
    step_id: str,
    agent_id: str,
    status: str,
    elapsed_ms: int,
    output_text: str = "",
) -> None:
    capped = (output_text or "")[:16000]
    events.publish(
        "step_progress",
        {
            "run_id": run_id,
            "step_id": step_id,
            "agent_id": agent_id,
            "status": status,
            "elapsed_ms": int(max(0, elapsed_ms)),
            "snippet": _snippet(capped),
            "output_text": capped,
        },
    )


def _is_sensitive_path(path: Path) -> bool:
    name_low = path.name.lower()
    if any(part.lower() in _SENSITIVE_DIRS for part in path.parts):
        return True
    if name_low in _SENSITIVE_EXACT_NAMES:
        return True
    if name_low.endswith(_SENSITIVE_SUFFIXES):
        return True
    if name_low == ".env" or name_low.startswith(".env."):
        return True
    if name_low in _SENSITIVE_ALLOW_NAMES:
        return False
    if any(tok in name_low for tok in _SENSITIVE_NAME_TOKENS if tok != ".env"):
        return True
    return False


def _truncate(text: str, limit: int = _ROUND_MAX_CHARS) -> str:
    s = (text or "").strip()
    return s if len(s) <= limit else s[:limit] + "\n…（内容较长，已截断）"


def _load_files_context(
    files: Optional[List[str]],
    *,
    base_dir: Optional[str] = None,
    max_files: int = 6,
    max_per_file: int = 12000,
    max_total_chars: int = 28000,
) -> str:
    if not files:
        return ""
    blocks: List[str] = []
    omitted: List[str] = []
    used = 0
    valid_count = 0
    root = Path(base_dir).expanduser().resolve() if base_dir else None

    for raw in files:
        if root is None:
            blocks.append(f"### 文件 `{raw}`\n（已跳过：未指定 project_path 时禁止读取本地文件）")
            continue
        p = Path(str(raw)).expanduser()
        if not p.is_absolute():
            p = root / p
        try:
            resolved = p.resolve()
        except Exception as exc:
            blocks.append(f"### 文件 `{raw}`\n（路径解析失败：{exc}）")
            continue
        if not resolved.is_relative_to(root):
            blocks.append(f"### 文件 `{raw}`\n（已跳过：路径超出项目根目录）")
            continue
        if _is_sensitive_path(resolved):
            blocks.append(f"### 文件 `{raw}`\n（已拦截：疑似凭据/敏感文件，禁止外发给外部 Agent）")
            continue
        if valid_count >= max_files or used >= max_total_chars:
            omitted.append(str(raw))
            continue
        try:
            if not resolved.is_file():
                blocks.append(f"### 文件 `{raw}`\n（未找到该文件）")
                continue
            read_cap = max(max_per_file * 4, 65536)
            with open(resolved, "rb") as fh:
                raw_bytes = fh.read(read_cap)
            truncated_read = len(raw_bytes) >= read_cap
            text = raw_bytes.decode("utf-8", errors="replace")
        except Exception as exc:
            blocks.append(f"### 文件 `{raw}`\n（读取失败：{exc}）")
            continue
        valid_count += 1
        body = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(text.splitlines()))
        body, _ = redact_secrets(body)
        budget = min(max_per_file, max_total_chars - used)
        if len(body) > budget:
            body = body[:budget] + f"\n…（原长 {len(body)} 字符，已截断）"
        elif truncated_read:
            body = body + f"\n…（文件超过读取上限 {read_cap} 字节，已截断）"
        used += len(body)
        blocks.append(f"### 文件 `{resolved}`\n```\n{body}\n```")

    if omitted:
        blocks.append("（因上限省略以下文件：" + ", ".join(omitted) + "）")
    return "\n\n".join(blocks)


def _git_out(repo_path: str, args: List[str], timeout: int = 5) -> str:
    proc = subprocess.run(
        ["git", "-C", repo_path] + args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


_DIFF_EXCLUDE_PATHSPECS = [
    "--",
    ".",
    ":!*.pem",
    ":!*.key",
    ":!.env",
    ":!.env.*",
    ":!*credentials*",
    ":!*auth.token*",
]


def _collect_git_diff(repo_path: Optional[str], *, stat_only: bool = False, max_chars: int = 10000) -> str:
    if not repo_path:
        return ""
    rp = str(Path(repo_path).expanduser().resolve())
    if not os.path.isdir(rp):
        return ""
    try:
        if _git_out(rp, ["rev-parse", "--is-inside-work-tree"], timeout=4) != "true":
            return ""
        parts: List[str] = []
        st = _git_out(rp, ["status", "--short"], timeout=4)
        if st:
            st, _ = redact_secrets(st)
            parts.append(("【变更文件】\n" if stat_only else "【git status --short】\n```\n") + st + ("" if stat_only else "\n```"))
        if stat_only:
            df = _git_out(rp, ["diff", "--stat"] + _DIFF_EXCLUDE_PATHSPECS, timeout=5)
            if df:
                df, _ = redact_secrets(df)
                parts.append("【Diff 统计】\n" + df)
            out = "\n\n".join(parts) if parts else "（工作树内暂无文件改动）"
            out, _ = redact_secrets(out)
            return out
        staged = _git_out(rp, ["diff", "--cached"] + _DIFF_EXCLUDE_PATHSPECS, timeout=6)
        unstaged = _git_out(rp, ["diff"] + _DIFF_EXCLUDE_PATHSPECS, timeout=6)
        if staged:
            staged, _ = redact_secrets(staged)
            parts.append("【Staged Diff】\n```diff\n" + staged + "\n```")
        if unstaged:
            unstaged, _ = redact_secrets(unstaged)
            parts.append("【Unstaged Diff】\n```diff\n" + unstaged + "\n```")
        out = "\n\n".join(parts)
        out, _ = redact_secrets(out)
        return out if len(out) <= max_chars else out[:max_chars] + "\n…（Diff 较长，已截断）"
    except Exception as exc:
        return f"（读取 Git diff 失败：{exc}）"


def _create_worktrees(run_id: str, project_path: str, agents: List[str]) -> Dict[str, str]:
    return create_run_worktrees(run_id, project_path, agents)


def _normalize_agents(
    agents: Optional[List[str]],
    *,
    specialty: str = "general",
    count: int = 2,
    exclude_self: bool = False,
    exclude_agents: Optional[List[str]] = None,
    avoid_zcode_financial: bool = False,
    include_dormant: bool = False,
) -> List[str]:
    excl = {str(x).strip().lower() for x in (exclude_agents or []) if str(x).strip()}
    if avoid_zcode_financial:
        excl.add("zcode")
    if not agents:
        return rank_agents(
            specialty,
            count=count,
            exclude_agents=list(excl),
            avoid_zcode_financial=avoid_zcode_financial,
            include_dormant=include_dormant,
        )
    order = get_agent_order()
    clean: List[str] = []
    for a in agents:
        aid = str(a).strip().lower()
        if aid in order and aid not in clean:
            if exclude_self and aid == "antigravity":
                continue
            if aid in excl:
                continue
            clean.append(aid)
    return clean or rank_agents(
        specialty,
        count=count,
        exclude_agents=list(excl),
        avoid_zcode_financial=avoid_zcode_financial,
        include_dormant=include_dormant,
    )


def _agent_role(agent_id: str, roles: Dict[str, str], budgets: Dict[str, Dict[str, Any]]) -> str:
    if roles and roles.get(agent_id):
        return roles[agent_id].strip()
    b = budgets.get(agent_id) or {}
    if b.get("role_hint"):
        return str(b["role_hint"]).strip()
    return AGENT_META.get(agent_id, {}).get("default_role", "综合协作者")


def _resolve_model(agent_id: str, budgets: Dict[str, Dict[str, Any]], overrides: Optional[Dict[str, str]]) -> str:
    if overrides and overrides.get(agent_id):
        return normalize_model_spec(agent_id, str(overrides[agent_id]))
    raw = str((budgets.get(agent_id) or {}).get("default_model") or "").strip()
    return normalize_model_spec(agent_id, raw) if raw else ""


def _run_round_parallel(
    *,
    run_id: str,
    round_num: int,
    round_label: str,
    agent_prompts: Dict[str, str],
    roles: Dict[str, str],
    budgets: Dict[str, Dict[str, Any]],
    models: Optional[Dict[str, str]],
    cwd: str,
    mode: str,
    allow_read_tools: bool,
    idle_timeout_sec: int,
    max_timeout_sec: int,
    worktrees: Optional[Dict[str, str]] = None,
    long_run: bool = False,
) -> List[Dict[str, Any]]:
    step_map: Dict[str, str] = {}
    resolved_models: Dict[str, str] = {}
    for aid in agent_prompts:
        m_spec = _resolve_model(aid, budgets, models)
        resolved_models[aid] = m_spec
        step = create_step(
            run_id=run_id,
            round_num=round_num,
            round_label=round_label,
            agent_id=aid,
            role_label=_agent_role(aid, roles, budgets),
            model=m_spec,
            worktree_path=(worktrees or {}).get(aid),
            status="queued",
        )
        step_map[aid] = step["id"]

    def _worker(aid: str) -> Dict[str, Any]:
        sid = step_map[aid]
        if is_cancelled(run_id):
            update_step(sid, status="cancelled", error_text="任务已取消", finished_at=utc_now())
            _publish_step_progress(run_id=run_id, step_id=sid, agent_id=aid, status="cancelled", elapsed_ms=0)
            return {"agent_id": aid, "ok": False, "output_text": "", "error_text": "任务已取消", "duration_ms": 0}

        target_cwd = (worktrees or {}).get(aid) or cwd
        now = utc_now()
        started_m = time.monotonic()
        update_step(sid, status="running", started_at=now, last_activity_at=now)
        _publish_step_progress(run_id=run_id, step_id=sid, agent_id=aid, status="running", elapsed_ms=0)
        last_flush = [-10.0]
        last_emit = [-10.0]

        def _on_progress(partial: str) -> None:
            now_m = time.monotonic()
            elapsed_ms = int((now_m - started_m) * 1000)
            if (now_m - last_flush[0]) >= 2.0:
                last_flush[0] = now_m
                update_step(sid, output_text=partial[:16000], last_activity_at=utc_now())
                touch_run_heartbeat(run_id)
            if (now_m - last_emit[0]) >= 0.8:
                last_emit[0] = now_m
                _publish_step_progress(
                    run_id=run_id,
                    step_id=sid,
                    agent_id=aid,
                    status="running",
                    elapsed_ms=elapsed_ms,
                    output_text=partial,
                )

        def _on_heartbeat() -> None:
            touch_run_heartbeat(run_id)
            update_step(sid, last_activity_at=utc_now())

        role_txt = _agent_role(aid, roles, budgets)
        final_prompt = apply_agent_persona(agent_prompts[aid], aid, budgets, role_label=role_txt)
        res = run_agent(
            aid,
            final_prompt,
            cwd=target_cwd,
            mode=mode,
            allow_read_tools=allow_read_tools,
            model=resolved_models[aid] or None,
            idle_timeout_sec=idle_timeout_sec,
            max_timeout_sec=max_timeout_sec,
            on_progress=_on_progress,
            on_heartbeat=_on_heartbeat,
            run_id=run_id,
            long_run=long_run,
        )
        diff_summary = _collect_git_diff(worktrees[aid], stat_only=True) if (worktrees and aid in worktrees) else ""
        final_status = "cancelled" if is_cancelled(run_id) else ("succeeded" if res.ok else "failed")
        update_step(
            sid,
            status=final_status,
            exit_code=res.exit_code,
            output_text=res.output_text,
            error_text=res.error_text,
            diff_summary=diff_summary,
            duration_ms=res.duration_ms,
            command_preview=res.command_preview,
            last_activity_at=utc_now(),
            finished_at=utc_now(),
        )
        _publish_step_progress(
            run_id=run_id,
            step_id=sid,
            agent_id=aid,
            status=final_status,
            elapsed_ms=res.duration_ms,
            output_text=res.output_text or res.error_text,
        )
        return {
            "agent_id": aid,
            "ok": res.ok,
            "output_text": res.output_text,
            "error_text": res.error_text,
            "duration_ms": res.duration_ms,
            "diff_summary": diff_summary,
            "timed_out": res.timed_out,
        }

    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, len(agent_prompts))) as pool:
        futs = [pool.submit(_worker, aid) for aid in agent_prompts]
        for fut in as_completed(futs):
            results.append(fut.result())

    order_idx = {aid: i for i, aid in enumerate(AGENT_ORDER)}
    results.sort(key=lambda r: order_idx.get(r["agent_id"], 99))
    return results


def _build_review_prompt(focus: str, review_type: str, context_blob: str, allow_read_tools: bool) -> str:
    tool_note = (
        "（允许只读查阅目标目录文件，严禁修改任何文件；请控制检索在 3–5 轮内完成并尽快输出结论）"
        if allow_read_tools
        else "（不要调用任何工具，直接基于下方材料进行严格复核）"
    )
    return (
        f"你现在作为独立复核专家（类型：{review_type}）协助主控 Agent（Antigravity）进行交付前审查。\n"
        f"审核重点：{focus.strip()}\n"
        f"{tool_note}\n\n"
        f"{context_blob}\n\n"
        "请用简洁、犀利的中文严格按以下 4 节输出：\n"
        "1. **致命问题 / 必须修改（Blocker）**（精确到文件/行号；没有则写「无」）\n"
        "2. **重要改进建议（Suggested Fixes）**\n"
        "3. **盲区与边界风险（Blind Spots）**\n"
        "4. **总体结论**（只选：`通过` / `小改后通过` / `建议返工`，一句话说明理由）\n"
    )


def _execute_single_round(
    *,
    run_id: str,
    kind: str,
    prompts: Dict[str, str],
    round_label: str,
    roles: Dict[str, str],
    models: Optional[Dict[str, str]],
    project_path: Optional[str],
    mode: str,
    allow_read_tools: bool,
    idle_timeout_sec: int,
    max_timeout_sec: int,
    specialty: str,
    exclude_agents: Optional[List[str]],
    avoid_zcode_financial: bool,
    include_dormant: bool,
    auto_fallback: bool,
) -> None:
    clear_cancel_flag(run_id)
    _update_run_and_emit(run_id, status="running")
    budgets = list_budgets()
    cwd = project_path or str(Path.cwd())
    agents = list(prompts.keys())
    worktrees: Optional[Dict[str, str]] = None

    try:
        if mode == "worktree":
            if not project_path or not os.path.isdir(project_path):
                raise ValueError("worktree 模式需要指定有效的本地 Git 项目目录")
            worktrees = _create_worktrees(run_id, project_path, agents)
        elif mode == "write" and len(agents) > 1:
            raise ValueError("直接写入模式仅支持单个 Agent，多 Agent 并发改代码请使用 worktree 模式")

        exec_mode = "write" if mode in ("write", "worktree") else "readonly"
        results = _run_round_parallel(
            run_id=run_id,
            round_num=1,
            round_label=round_label,
            agent_prompts=prompts,
            roles=roles,
            budgets=budgets,
            models=models,
            cwd=cwd,
            mode=exec_mode,
            allow_read_tools=allow_read_tools,
            idle_timeout_sec=idle_timeout_sec,
            max_timeout_sec=max_timeout_sec,
            worktrees=worktrees,
        )

        # Auto-fallback for readonly delegate/review/dispatch when an agent fails/times out with empty output
        if (
            auto_fallback
            and exec_mode == "readonly"
            and kind in ("delegate", "review", "dispatch")
            and not is_cancelled(run_id)
        ):
            failed_empty = [r for r in results if not r["ok"] and not (r.get("output_text") or "").strip()]
            if failed_empty:
                used = list(agents) + list(exclude_agents or [])
                fallback_prompts: Dict[str, str] = {}
                fallback_roles: Dict[str, str] = {}
                for fr in failed_empty:
                    cand = rank_agents(
                        specialty, count=1, exclude_agents=used,
                        avoid_zcode_financial=avoid_zcode_financial,
                        include_dormant=include_dormant,
                    )
                    if not cand:
                        break
                    fb_aid = cand[0]
                    used.append(fb_aid)
                    fallback_prompts[fb_aid] = prompts[fr["agent_id"]]
                    fallback_roles[fb_aid] = f"备援接替 {AGENT_META.get(fr['agent_id'], {}).get('short', fr['agent_id'])}"
                if fallback_prompts:
                    fb_results = _run_round_parallel(
                        run_id=run_id,
                        round_num=1,
                        round_label=f"{round_label} · 自动备援",
                        agent_prompts=fallback_prompts,
                        roles=fallback_roles,
                        budgets=budgets,
                        models=models,
                        cwd=cwd,
                        mode="readonly",
                        allow_read_tools=allow_read_tools,
                        idle_timeout_sec=idle_timeout_sec,
                        max_timeout_sec=max_timeout_sec,
                    )
                    results.extend(fb_results)

        if is_cancelled(run_id):
            _update_run_and_emit(run_id, status="cancelled", finished_at=utc_now())
        elif any(r["ok"] for r in results):
            _update_run_and_emit(run_id, status="succeeded", finished_at=utc_now())
        else:
            _update_run_and_emit(run_id, status="failed", finished_at=utc_now())
    except Exception as exc:
        step = create_step(
            run_id=run_id, round_num=1, round_label="任务启动失败",
            agent_id=agents[0] if agents else "zcode", status="failed",
        )
        update_step(step["id"], error_text=str(exc), finished_at=utc_now())
        _update_run_and_emit(run_id, status="failed", finished_at=utc_now())


def _execute_roundtable(
    *,
    run_id: str,
    topic: str,
    agents: List[str],
    roles: Dict[str, str],
    models: Optional[Dict[str, str]],
    project_path: Optional[str],
    rounds: int,
    allow_read_tools: bool,
    synthesizer: str,
    idle_timeout_sec: int,
    max_timeout_sec: int,
) -> None:
    clear_cancel_flag(run_id)
    _update_run_and_emit(run_id, status="running")
    budgets = list_budgets()
    cwd = project_path or str(Path.cwd())
    tool_hint = "（允许只读查阅当前目录文件，严禁修改任何文件）" if allow_read_tools else "（不要调用任何工具，直接基于你的专业判断输出）"

    try:
        r1_prompts = {
            aid: (
                f"你正在参加多 AI Agent 圆桌共创，身份【{AGENT_META[aid]['name']}】，视角【{_agent_role(aid, roles, budgets)}】。\n"
                f"议题：{topic}\n\n{tool_hint}\n"
                "请用简洁中文独立提出方案：1.核心定位 2.3-5条关键建议 3.风险与边界 4.最先做的1件事及理由。"
            )
            for aid in agents
        }
        r1_ok = [
            r for r in _run_round_parallel(
                run_id=run_id, round_num=1, round_label="Round 1 · 独立提案",
                agent_prompts=r1_prompts, roles=roles, budgets=budgets, models=models,
                cwd=cwd, mode="readonly", allow_read_tools=allow_read_tools,
                idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
            )
            if r["ok"]
        ]
        if is_cancelled(run_id):
            _update_run_and_emit(run_id, status="cancelled", finished_at=utc_now())
            return
        if not r1_ok:
            _update_run_and_emit(run_id, status="failed", finished_at=utc_now())
            return

        r2_ok: List[Dict[str, Any]] = []
        if rounds >= 2 and len(r1_ok) >= 2:
            digest = "\n\n---\n\n".join(
                f"### {AGENT_META[r['agent_id']]['name']}（{_agent_role(r['agent_id'], roles, budgets)}）\n{_truncate(r['output_text'], 2200)}"
                for r in r1_ok
            )
            r2_prompts = {
                r["agent_id"]: (
                    f"这是圆桌共创【第二轮：交叉互评】。\n议题：{topic}\n"
                    f"你的身份：{AGENT_META[r['agent_id']]['name']}（{_agent_role(r['agent_id'], roles, budgets)}）\n\n"
                    f"第一轮独立方案：\n\n{digest}\n\n"
                    "请输出：1.最赞同的他人亮点 2.盲区与分歧 3.融合改进建议 4.优先级 Top 2。"
                )
                for r in r1_ok
            }
            r2_ok = [
                r for r in _run_round_parallel(
                    run_id=run_id, round_num=2, round_label="Round 2 · 交叉互评与修改意见",
                    agent_prompts=r2_prompts, roles=roles, budgets=budgets, models=models,
                    cwd=cwd, mode="readonly", allow_read_tools=False,
                    idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
                )
                if r["ok"]
            ]
            if is_cancelled(run_id):
                _update_run_and_emit(run_id, status="cancelled", finished_at=utc_now())
                return

        if rounds >= 3 and synthesizer != "none" and (r2_ok or r1_ok):
            synth_id = synthesizer if synthesizer in AGENT_ORDER else (r2_ok or r1_ok)[0]["agent_id"]
            transcript = "\n\n".join(
                [f"## [R1] {AGENT_META[r['agent_id']]['name']}\n{_truncate(r['output_text'], 1600)}" for r in r1_ok]
                + [f"## [R2] {AGENT_META[r['agent_id']]['name']}\n{_truncate(r['output_text'], 1600)}" for r in r2_ok]
            )
            synth_prompt = (
                f"你是圆桌共创主持人。议题：{topic}\n\n讨论记录：\n\n{transcript}\n\n"
                "请产出最终蓝图（Markdown）：1.共识结论 2.核心分歧与取舍 3.P0/P1/P2 执行路线 4.各成员亮点归因。"
            )
            synth_res = _run_round_parallel(
                run_id=run_id, round_num=3, round_label="Round 3 · 综合收敛蓝图",
                agent_prompts={synth_id: synth_prompt}, roles={synth_id: "综合收敛主持人"},
                budgets=budgets, models=models, cwd=cwd, mode="readonly",
                allow_read_tools=False, idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
            )
            if synth_res and synth_res[0]["ok"]:
                _update_run_and_emit(run_id, synthesis_text=synth_res[0]["output_text"])

        _update_run_and_emit(run_id, status="cancelled" if is_cancelled(run_id) else "succeeded", finished_at=utc_now())
    except Exception:
        _update_run_and_emit(run_id, status="failed", finished_at=utc_now())


def _execute_followup(
    *,
    run_id: str,
    feedback: str,
    agents: List[str],
    models: Optional[Dict[str, str]],
    idle_timeout_sec: int,
    max_timeout_sec: int,
) -> None:
    clear_cancel_flag(run_id)
    run = get_run(run_id)
    if not run:
        return
    steps = run.get("steps") or []
    next_round = max((s["round_num"] for s in steps), default=0) + 1
    _update_run_and_emit(run_id, status="running", rounds_planned=max(run["rounds_planned"], next_round))
    budgets = list_budgets()
    cwd = run.get("project_path") or str(Path.cwd())

    latest = {s["agent_id"]: s for s in steps if s["status"] == "succeeded" and s["output_text"]}
    prior = "\n\n".join(
        f"### {AGENT_META.get(aid, {}).get('name', aid)}（{s['round_label']}）\n{_truncate(s['output_text'], 1600)}"
        for aid, s in latest.items()
    )
    if run.get("synthesis_text"):
        prior += f"\n\n### 上一轮综合结论\n{_truncate(run['synthesis_text'], 1600)}"

    prompts = {
        aid: (
            f"这是任务《{run['title']}》的【第 {next_round} 轮追问】。\n"
            f"原始议题：{run['prompt']}\n你的身份：{AGENT_META[aid]['name']}（{_agent_role(aid, run.get('roles') or {}, budgets)}）\n\n"
            f"上一轮结论：\n{prior}\n\n新反馈 / 追问：\n{feedback}\n\n"
            "请直接针对新反馈给出简洁、可执行的中文修订意见。"
        )
        for aid in agents
    }
    results = _run_round_parallel(
        run_id=run_id, round_num=next_round, round_label=f"Round {next_round} · 追问与再共创",
        agent_prompts=prompts, roles=run.get("roles") or {}, budgets=budgets, models=models,
        cwd=cwd, mode="readonly", allow_read_tools=False,
        idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
    )
    final_status = "cancelled" if is_cancelled(run_id) else ("succeeded" if any(r["ok"] for r in results) else "failed")
    _update_run_and_emit(run_id, status=final_status, finished_at=utc_now())


def start_run(
    *,
    kind: str = "delegate",
    prompt: str,
    title: Optional[str] = None,
    agents: Optional[List[str]] = None,
    count: int = 2,
    task_type: str = "general",
    models: Optional[Dict[str, str]] = None,
    roles: Optional[Dict[str, str]] = None,
    project_path: Optional[str] = None,
    project_id: Optional[str] = None,
    mode: str = "readonly",
    files: Optional[List[str]] = None,
    git_diff_path: Optional[str] = None,
    content: str = "",
    rounds: int = 2,
    synthesizer: str = "auto",
    allow_read_tools: Optional[bool] = None,
    exclude_agents: Optional[List[str]] = None,
    avoid_zcode_financial: bool = False,
    include_dormant: bool = False,
    auto_fallback: bool = True,
    idle_timeout_sec: int = 75,
    max_timeout_sec: int = 300,
    timeout_sec: Optional[int] = None,
    background: bool = True,
    execution_profile: str = "standard",
    loop_interval_sec: int = 15,
    stop_marker: str = "",
    min_quota_pct: float = 10.0,
    detach: bool = False,
) -> Dict[str, Any]:
    """Unified run launcher for standard, long-running single-agent, and loop orchestration."""
    prof = execution_profile if execution_profile in ("standard", "long", "loop") else "standard"
    if prof in ("long", "loop"):
        eff_max = max(60, min(int(timeout_sec if timeout_sec is not None else max(max_timeout_sec, 3600)), 43200))
        eff_idle = max(30, min(int(max(idle_timeout_sec, 600) if idle_timeout_sec == 75 else idle_timeout_sec), eff_max, 3600))
    else:
        eff_max = max(30, int(timeout_sec if timeout_sec is not None else max_timeout_sec))
        eff_idle = max(15, min(int(idle_timeout_sec), eff_max))
    norm_kind = kind if kind in ("delegate", "review", "roundtable", "dispatch", "worktree", "write") else "delegate"

    if norm_kind in ("worktree", "write"):
        norm_mode = norm_kind
        exec_kind = "dispatch"
    else:
        norm_mode = mode if mode in ("readonly", "worktree", "write") else "readonly"
        exec_kind = norm_kind

    specialty = "code_review" if (exec_kind == "review" and task_type == "code") else task_type
    safe_count = max(1, min(int(count or 2), 4))
    exclude_self = exec_kind in ("delegate", "review")
    chosen = _normalize_agents(
        agents, specialty=specialty, count=safe_count,
        exclude_self=exclude_self, exclude_agents=exclude_agents,
        avoid_zcode_financial=avoid_zcode_financial, include_dormant=include_dormant,
    )
    if not chosen:
        raise RuntimeError("当前没有符合条件且健康的外部 Agent 可供调度（已严格遵守排除与健康检查规则）")
    if norm_mode == "write":
        chosen = chosen[:1]

    base_dir = project_path or git_diff_path
    use_read_tools = (
        (norm_mode == "readonly" and bool(base_dir) and not files and not git_diff_path and exec_kind != "roundtable")
        if allow_read_tools is None
        else bool(allow_read_tools)
    )

    if prof in ("long", "loop"):
        target_agent = chosen[0]
        max_rounds = 1 if prof == "long" else max(1, min(int(rounds or 10), 100))
        final_prompt = prompt.strip()
        if files:
            files_txt = _load_files_context(files, base_dir=base_dir)
            if files_txt:
                final_prompt += "\n\n## 参考文件\n" + files_txt
        prefix = "长程：" if prof == "long" else "Loop："
        run_title = (title or f"{prefix}{prompt.strip()[:34]}").strip()
        loop_cfg = {
            "mode": norm_mode,
            "project_path": base_dir,
            "models": models or {},
            "allow_read_tools": use_read_tools,
            "max_rounds": max_rounds,
            "loop_interval_sec": max(0, min(int(loop_interval_sec), 3600)),
            "stop_marker": str(stop_marker or "").strip(),
            "min_quota_pct": max(0.0, min(float(min_quota_pct), 95.0)),
            "idle_timeout_sec": eff_idle,
            "max_timeout_sec": eff_max,
        }
        run = create_run(
            kind=("dispatch" if norm_mode in ("worktree", "write") else exec_kind),
            title=run_title,
            prompt=final_prompt,
            agents=[target_agent],
            project_id=project_id,
            project_path=base_dir,
            mode=norm_mode,
            rounds_planned=max_rounds,
            roles=roles or {target_agent: ("长程执行" if prof == "long" else "持续循环")},
            status="queued",
            owner_pid=os.getpid(),
            execution_profile=prof,
            loop_config=loop_cfg,
            control_state="running",
        )
        _publish_run_update(run)
        from .longrun import execute_worker_run, spawn_detached_worker
        if background or detach:
            spawn_detached_worker(run["id"])
            return get_run(run["id"]) or run
        execute_worker_run(run["id"])
        return get_run(run["id"]) or run

    if exec_kind == "roundtable":
        planned = max(1, min(int(rounds), 3))
        run_title = (title or prompt.strip()[:40]).strip()
        run = create_run(
            kind="roundtable", title=run_title, prompt=prompt.strip(),
            agents=chosen, project_id=project_id, project_path=project_path,
            mode="readonly", rounds_planned=planned, roles=roles or {},
            synthesizer=synthesizer or "auto", status="queued", owner_pid=os.getpid(),
        )
        _publish_run_update(run)
        kw = dict(
            run_id=run["id"], topic=prompt.strip(), agents=chosen, roles=roles or {},
            models=models, project_path=project_path, rounds=planned,
            allow_read_tools=use_read_tools, synthesizer=synthesizer or "auto",
            idle_timeout_sec=eff_idle, max_timeout_sec=eff_max,
        )
        if background:
            _EXECUTOR.submit(_execute_roundtable, **kw)
            return run
        _execute_roundtable(**kw)
        return get_run(run["id"]) or run

    if exec_kind == "review":
        review_type = task_type if task_type in ("code", "frontend", "plan", "analysis", "doc") else "code"
        ctx_parts: List[str] = []
        if content and content.strip():
            ctx_parts.append("### 待复核内容 / 摘要\n" + _truncate(content, 10000))
        if git_diff_path:
            diff_txt = _collect_git_diff(git_diff_path)
            if diff_txt:
                ctx_parts.append(diff_txt)
        if files:
            files_txt = _load_files_context(files, base_dir=base_dir)
            if files_txt:
                ctx_parts.append(files_txt)
        ctx_blob = "\n\n".join(ctx_parts) if ctx_parts else "（未附带内联文本，请结合上下文或只读工具审阅）"
        final_prompt = _build_review_prompt(prompt, review_type, ctx_blob, use_read_tools)
        round_label = f"独立复核（{review_type}）"
        run_title = (title or f"复核：{prompt.strip()[:32]}").strip()
        run_roles = roles or {aid: f"{review_type} 独立复核" for aid in chosen}
    else:
        final_prompt = prompt.strip()
        if files:
            files_txt = _load_files_context(files, base_dir=base_dir)
            if files_txt:
                final_prompt += "\n\n## 参考文件\n" + files_txt
        round_label = (
            "隔离开发（Git Worktree）" if norm_mode == "worktree"
            else "单 Agent 写入" if norm_mode == "write"
            else "并行只读分析"
        )
        default_prefix = f"委派[{task_type}]：" if exec_kind == "delegate" else ""
        run_title = (title or f"{default_prefix}{prompt.strip()[:32]}").strip()
        run_roles = roles or ({aid: f"子任务 · {task_type}" for aid in chosen} if exec_kind == "delegate" else {})

    run = create_run(
        kind=exec_kind, title=run_title, prompt=prompt.strip(),
        agents=chosen, project_id=project_id, project_path=base_dir,
        mode=norm_mode, rounds_planned=1, roles=run_roles,
        status="queued", owner_pid=os.getpid(),
    )
    _publish_run_update(run)
    kw = dict(
        run_id=run["id"], kind=exec_kind, prompts={aid: final_prompt for aid in chosen},
        round_label=round_label, roles=run_roles, models=models,
        project_path=base_dir, mode=norm_mode, allow_read_tools=use_read_tools,
        idle_timeout_sec=eff_idle, max_timeout_sec=eff_max,
        specialty=specialty, exclude_agents=exclude_agents,
        avoid_zcode_financial=avoid_zcode_financial, include_dormant=include_dormant,
        auto_fallback=auto_fallback,
    )
    if background:
        _EXECUTOR.submit(_execute_single_round, **kw)
        return run
    _execute_single_round(**kw)
    return get_run(run["id"]) or run


# Backward-compatible wrappers
def start_roundtable(
    *, title: str, topic: str, agents: Optional[List[str]] = None,
    project_path: Optional[str] = None, project_id: Optional[str] = None,
    rounds: int = 2, roles: Optional[Dict[str, str]] = None,
    models: Optional[Dict[str, str]] = None, allow_read_tools: bool = False,
    synthesizer: str = "auto", idle_timeout_sec: int = 75,
    max_timeout_sec: int = 300, timeout_sec: Optional[int] = None,
    background: bool = True, exclude_self: bool = False,
) -> Dict[str, Any]:
    return start_run(
        kind="roundtable", title=title, prompt=topic, agents=agents, count=3,
        project_path=project_path, project_id=project_id, rounds=rounds, roles=roles,
        models=models, allow_read_tools=allow_read_tools, synthesizer=synthesizer,
        idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
        timeout_sec=timeout_sec, background=background,
    )


def start_dispatch(
    *, title: str, prompt: str, agents: Optional[List[str]] = None,
    project_path: Optional[str] = None, project_id: Optional[str] = None,
    mode: str = "readonly", models: Optional[Dict[str, str]] = None,
    allow_read_tools: bool = True, auto_fallback: bool = True,
    idle_timeout_sec: int = 75, max_timeout_sec: int = 300,
    timeout_sec: Optional[int] = None, background: bool = True,
) -> Dict[str, Any]:
    return start_run(
        kind="dispatch", title=title, prompt=prompt, agents=agents,
        project_path=project_path, project_id=project_id, mode=mode, models=models,
        allow_read_tools=allow_read_tools, auto_fallback=auto_fallback,
        idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
        timeout_sec=timeout_sec, background=background,
    )


def start_review(
    *, focus: str, title: Optional[str] = None, content: str = "",
    files: Optional[List[str]] = None, git_diff_path: Optional[str] = None,
    review_type: str = "code", agents: Optional[List[str]] = None, count: int = 2,
    project_path: Optional[str] = None, models: Optional[Dict[str, str]] = None,
    allow_read_tools: bool = False, exclude_agents: Optional[List[str]] = None,
    avoid_zcode_financial: bool = False, include_dormant: bool = False,
    auto_fallback: bool = True, idle_timeout_sec: int = 75,
    max_timeout_sec: int = 300, timeout_sec: Optional[int] = None,
    background: bool = False,
) -> Dict[str, Any]:
    return start_run(
        kind="review", title=title, prompt=focus, content=content, files=files,
        git_diff_path=git_diff_path, task_type=review_type, agents=agents, count=count,
        project_path=project_path, models=models, allow_read_tools=allow_read_tools,
        exclude_agents=exclude_agents, avoid_zcode_financial=avoid_zcode_financial,
        include_dormant=include_dormant, auto_fallback=auto_fallback,
        idle_timeout_sec=idle_timeout_sec, max_timeout_sec=max_timeout_sec,
        timeout_sec=timeout_sec, background=background,
    )


def start_delegate(
    *, task: str, title: Optional[str] = None, kind: str = "research",
    agents: Optional[List[str]] = None, count: int = 1,
    project_path: Optional[str] = None, files: Optional[List[str]] = None,
    mode: str = "readonly", models: Optional[Dict[str, str]] = None,
    allow_read_tools: Optional[bool] = None, exclude_agents: Optional[List[str]] = None,
    avoid_zcode_financial: bool = False, include_dormant: bool = False,
    auto_fallback: bool = True, idle_timeout_sec: int = 75,
    max_timeout_sec: int = 300, timeout_sec: Optional[int] = None,
    background: bool = False,
) -> Dict[str, Any]:
    return start_run(
        kind="delegate", title=title, prompt=task, task_type=kind, agents=agents,
        count=count, project_path=project_path, files=files, mode=mode, models=models,
        allow_read_tools=allow_read_tools, exclude_agents=exclude_agents,
        avoid_zcode_financial=avoid_zcode_financial, include_dormant=include_dormant,
        auto_fallback=auto_fallback, idle_timeout_sec=idle_timeout_sec,
        max_timeout_sec=max_timeout_sec, timeout_sec=timeout_sec, background=background,
    )


def start_followup(
    *, run_id: str, feedback: str, agents: Optional[List[str]] = None,
    models: Optional[Dict[str, str]] = None, idle_timeout_sec: int = 75,
    max_timeout_sec: int = 300, timeout_sec: Optional[int] = None,
    background: bool = True,
) -> Optional[Dict[str, Any]]:
    run = get_run(run_id)
    if not run:
        return None
    eff_max = max(30, int(timeout_sec if timeout_sec is not None else max_timeout_sec))
    eff_idle = max(15, min(int(idle_timeout_sec), eff_max))
    chosen = _normalize_agents(agents or run.get("agents"))
    kw = dict(
        run_id=run_id, feedback=feedback.strip(), agents=chosen,
        models=models, idle_timeout_sec=eff_idle, max_timeout_sec=eff_max,
    )
    if background:
        _EXECUTOR.submit(_execute_followup, **kw)
        return get_run(run_id)
    _execute_followup(**kw)
    return get_run(run_id)


def wait_for_runs(
    run_ids: List[str],
    *,
    timeout_sec: int = 110,
    return_when: str = "all",
    poll_interval: float = 0.5,
) -> Dict[str, Any]:
    """Blocks until all (or any, when return_when='any') runs finish or timeout_sec elapses."""
    clean_ids: List[str] = []
    for rid in run_ids:
        s = str(rid).strip()
        if s and s not in clean_ids:
            clean_ids.append(s)

    deadline = time.monotonic() + max(1, int(timeout_sec))
    terminal = {"succeeded", "failed", "cancelled"}
    completed: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    pending: List[str] = []

    while True:
        pending = []
        for rid in clean_ids:
            if rid in completed or rid in missing:
                continue
            r = get_run(rid)
            if r is None:
                missing.append(rid)
            elif r.get("status") in terminal:
                completed[rid] = r
            else:
                pending.append(rid)
        if not pending:
            break
        if return_when == "any" and completed:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(max(0.2, min(poll_interval, 2.0)))

    return {
        "completed": [completed[rid] for rid in clean_ids if rid in completed],
        "pending": pending,
        "missing": missing,
        "all_done": len(pending) == 0 and len(missing) == 0,
    }


def cancel_run(run_id: str) -> Dict[str, Any]:
    killed = cancel_run_processes(run_id)
    run = get_run(run_id)
    if run and run["status"] in ("queued", "running", "paused"):
        _update_run_and_emit(run_id, status="cancelled", control_state="stopped", finished_at=utc_now())
        owner_pid = run.get("owner_pid")
        if owner_pid and int(owner_pid) != os.getpid() and run.get("execution_profile") in ("long", "loop"):
            try:
                import signal as _sig
                os.kill(int(owner_pid), _sig.SIGTERM)
                killed += 1
            except Exception:
                pass
    return {"run_id": run_id, "killed": killed, "run": get_run(run_id)}


def quick_ping(agent_id: str) -> Dict[str, Any]:
    token = f"{agent_id.upper()}_OK"
    res = run_agent(
        agent_id,
        f"请只回复：{token}（不要调用任何工具）",
        mode="readonly",
        allow_read_tools=False,
        idle_timeout_sec=35,
        max_timeout_sec=45,
        record_cooldown=True,
    )
    if res.ok:
        clear_cooldown(agent_id)
    return {
        "agent_id": agent_id,
        "ok": res.ok,
        "exit_code": res.exit_code,
        "output_text": res.output_text,
        "error_text": res.error_text,
        "duration_ms": res.duration_ms,
        "rate_limited": res.rate_limited,
        "cooldown_until": res.cooldown_until,
        "cooldown_reason": res.cooldown_reason,
    }
