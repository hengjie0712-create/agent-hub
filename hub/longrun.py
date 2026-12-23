"""Detached single-agent Long-Run & Loop orchestration with guardrails, pause/resume, and steering."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import AGENT_META, events, resolve_python
from .adapters import apply_agent_persona, cancel_run_processes, clear_cancel_flag, is_cancelled, normalize_model_spec, run_agent
from .db import (
    consume_steering,
    create_step,
    enqueue_steering,
    get_run,
    list_budgets,
    touch_run_heartbeat,
    update_run,
    update_step,
    utc_now,
)
from .telemetry import _cached_native_usage_map, compute_agent_quota
from .worktree import create_run_worktrees

_STOP_CHECK_SLICE = 1.0
_MAX_LONG_TIMEOUT_SEC = 43200  # 12h
_MAX_IDLE_TIMEOUT_SEC = 3600   # 1h
_MAX_LOOP_ROUNDS = 100
_PAUSED_RUNS_LOCK = threading.Lock()
_PAUSED_RUNS = set()


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _is_pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _emit_run(run: Optional[Dict[str, Any]]) -> None:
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


def _emit_step(
    *,
    run_id: str,
    step_id: str,
    agent_id: str,
    status: str,
    elapsed_ms: int,
    output_text: str = "",
) -> None:
    capped = (output_text or "")[:16000]
    clean = " ".join(capped.split())
    snippet = clean if len(clean) <= 220 else clean[-220:]
    events.publish(
        "step_progress",
        {
            "run_id": run_id,
            "step_id": step_id,
            "agent_id": agent_id,
            "status": status,
            "elapsed_ms": int(max(0, elapsed_ms)),
            "snippet": snippet,
            "output_text": capped,
        },
    )


def _check_guardrail(agent_id: str, budgets: Dict[str, Dict[str, Any]], min_quota_pct: float) -> Tuple[bool, str]:
    """Returns (should_pause, reason) if agent is in cooldown or below min_quota_pct."""
    b = budgets.get(agent_id) or {}
    now_utc = datetime.now(timezone.utc)
    cd_until = _parse_iso_utc(b.get("cooldown_until"))
    if cd_until and cd_until > now_utc:
        reason = b.get("cooldown_reason") or "平台限流冷却中"
        return True, f"{agent_id} 处于冷却保护中：{reason}"

    if min_quota_pct > 0:
        try:
            native_map, agy_wins = _cached_native_usage_map()
            usage = (native_map.get(agent_id) or {}).get("usage") or {}
            windows = agy_wins if (agent_id == "antigravity" and agy_wins) else list(usage.get("windows") or [])
            quota = compute_agent_quota(agent_id, usage, windows, b)
            rem = quota.get("remainingPercent")
            if rem is not None and float(rem) < float(min_quota_pct):
                return True, f"{agent_id} 剩余额度 {rem:g}% 低于保护阈值 {min_quota_pct:g}%，已自动暂停"
        except Exception:
            pass
    return False, ""


def _build_loop_round_prompt(
    *,
    base_prompt: str,
    round_num: int,
    max_rounds: int,
    prior_output: str,
    steering_notes: List[str],
    stop_marker: str,
) -> str:
    if round_num <= 1 and not steering_notes and not prior_output:
        tail = f"\n\n（如果任务已完全完成，请在输出末尾单独一行写 `{stop_marker}`）" if stop_marker else ""
        return base_prompt + tail

    parts = [f"这是持续循环任务（第 {round_num} / {max_rounds} 轮）。", f"原始目标：{base_prompt}"]
    if prior_output:
        excerpt = prior_output.strip()
        if len(excerpt) > 3600:
            excerpt = excerpt[:1200] + "\n…（中间省略）…\n" + excerpt[-2200:]
        parts.append(f"上一轮关键进展（来自 hub.db 检查点）：\n{excerpt}")
    if steering_notes:
        joined = "\n".join(f"- {s}" for s in steering_notes)
        parts.append(f"【用户最新纠偏 / 补充指令，优先执行】：\n{joined}")
    if stop_marker:
        parts.append(f"请基于上述进展继续推进下一步；若目标已全部达成，请在末尾单独一行输出 `{stop_marker}`。")
    else:
        parts.append("请基于上述进展继续推进下一步，给出清晰结果与下一步计划。")
    return "\n\n".join(parts)


def spawn_detached_worker(run_id: str) -> int:
    """Launches a detached `python -m hub _worker <run_id>` process surviving UI/MCP closure."""
    py = resolve_python()
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    env["PYTHONPATH"] = pkg_parent + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.Popen(
        [py, "-m", "hub", "_worker", run_id],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    update_run(run_id, owner_pid=proc.pid)
    return int(proc.pid)


def _mark_paused_local(run_id: str) -> None:
    with _PAUSED_RUNS_LOCK:
        _PAUSED_RUNS.add(run_id)


def _clear_paused_local(run_id: str) -> None:
    with _PAUSED_RUNS_LOCK:
        _PAUSED_RUNS.discard(run_id)


def _is_paused_local(run_id: str) -> bool:
    with _PAUSED_RUNS_LOCK:
        return run_id in _PAUSED_RUNS


def _is_paused_or_stopped(run_id: str) -> Optional[str]:
    if _is_paused_local(run_id):
        return "paused"
    run = get_run(run_id)
    if not run:
        return "stopped"
    cs = run.get("control_state") or "running"
    if cs in ("paused", "pausing"):
        return "paused"
    if cs == "stopped" or run.get("status") == "cancelled":
        return "stopped"
    return None


def execute_worker_run(run_id: str) -> int:
    """Runs a `long` or `loop` task inside the current (typically detached `_worker`) process."""
    run = get_run(run_id)
    if not run:
        return 1

    clear_cancel_flag(run_id)
    _clear_paused_local(run_id)

    def _on_pause_signal(_signum: int, _frame: Any) -> None:
        _mark_paused_local(run_id)
        cancel_run_processes(run_id)

    try:
        signal.signal(signal.SIGUSR1, _on_pause_signal)
    except Exception:
        pass

    profile = run.get("execution_profile") or "long"
    cfg = dict(run.get("loop_config") or {})
    agents = list(run.get("agents") or [])
    if not agents:
        _emit_run(update_run(run_id, status="failed", synthesis_text="无可用目标 Agent", finished_at=utc_now()))
        return 1

    agent_id = agents[0]
    mode = str(cfg.get("mode") or run.get("mode") or "readonly")
    exec_mode = "write" if mode in ("write", "worktree") else "readonly"
    allow_read_tools = bool(cfg.get("allow_read_tools", True))
    project_path = cfg.get("project_path") or run.get("project_path")
    models = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
    idle_timeout_sec = max(30, min(int(cfg.get("idle_timeout_sec") or 600), _MAX_IDLE_TIMEOUT_SEC))
    max_timeout_sec = max(60, min(int(cfg.get("max_timeout_sec") or 7200), _MAX_LONG_TIMEOUT_SEC))
    max_rounds = 1 if profile == "long" else max(1, min(int(cfg.get("max_rounds") or run.get("rounds_planned") or 10), _MAX_LOOP_ROUNDS))
    interval_sec = max(0, min(int(cfg.get("loop_interval_sec") if cfg.get("loop_interval_sec") is not None else 15), 3600))
    stop_marker = str(cfg.get("stop_marker") or "").strip()
    min_quota_pct = max(0.0, min(float(cfg.get("min_quota_pct") if cfg.get("min_quota_pct") is not None else 10.0), 95.0))

    run = update_run(
        run_id,
        owner_pid=os.getpid(),
        status="running",
        control_state="running",
        pause_reason="",
        rounds_planned=max_rounds,
    )
    _emit_run(run)

    # Reuse existing worktree path on resume, or create a fresh one on round 1.
    cwd = project_path or str(Path.cwd())
    wt_path = cfg.get("worktree_path")
    if mode == "worktree" and not (wt_path and os.path.isdir(wt_path)):
        if project_path and os.path.isdir(project_path):
            try:
                created = create_run_worktrees(run_id, project_path, [agent_id])
                wt_path = created.get(agent_id)
                if wt_path:
                    cfg["worktree_path"] = wt_path
                    import json as _json
                    update_run(run_id, loop_config_json=_json.dumps(cfg, ensure_ascii=False))
            except Exception as exc:
                st = create_step(run_id=run_id, round_num=1, round_label="Worktree 初始化失败", agent_id=agent_id, status="failed")
                update_step(st["id"], error_text=str(exc), finished_at=utc_now())
                _emit_run(update_run(run_id, status="failed", finished_at=utc_now()))
                return 1
    if wt_path and os.path.isdir(wt_path):
        cwd = wt_path

    # Determine resume round & latest succeeded output checkpoint from hub.db
    existing_steps = (get_run(run_id) or {}).get("steps") or []
    completed_rounds = [int(s["round_num"]) for s in existing_steps if s.get("status") == "succeeded"]
    start_round = (max(completed_rounds) + 1) if completed_rounds else 1
    last_output = ""
    for s in reversed(existing_steps):
        if s.get("status") == "succeeded" and s.get("output_text"):
            last_output = str(s["output_text"])
            break

    any_succeeded = bool(completed_rounds)
    for round_num in range(start_round, max_rounds + 1):
        ctrl = _is_paused_or_stopped(run_id)
        if ctrl == "paused":
            _emit_run(update_run(run_id, status="paused", control_state="paused"))
            return 0
        if ctrl == "stopped":
            _emit_run(update_run(run_id, status="cancelled", control_state="stopped", finished_at=utc_now()))
            return 0

        budgets = list_budgets()
        should_pause, pause_reason = _check_guardrail(agent_id, budgets, min_quota_pct)
        if should_pause:
            _emit_run(update_run(run_id, status="paused", control_state="paused", pause_reason=pause_reason))
            return 0

        steering = consume_steering(run_id)
        prompt = _build_loop_round_prompt(
            base_prompt=str(run.get("prompt") or ""),
            round_num=round_num,
            max_rounds=max_rounds,
            prior_output=last_output,
            steering_notes=steering,
            stop_marker=stop_marker,
        )
        m_spec = normalize_model_spec(agent_id, str(models.get(agent_id) or (budgets.get(agent_id) or {}).get("default_model") or ""))
        rlabel = (
            f"长程单次 · {AGENT_META.get(agent_id, {}).get('short', agent_id)}"
            if profile == "long"
            else f"Loop 第 {round_num}/{max_rounds} 轮"
        )
        step = create_step(
            run_id=run_id,
            round_num=round_num,
            round_label=rlabel,
            agent_id=agent_id,
            role_label=("长程执行" if profile == "long" else "持续循环"),
            model=m_spec,
            worktree_path=wt_path,
            status="running",
        )
        sid = step["id"]
        started_m = time.monotonic()
        update_step(sid, started_at=utc_now(), last_activity_at=utc_now())
        touch_run_heartbeat(run_id)
        _emit_step(run_id=run_id, step_id=sid, agent_id=agent_id, status="running", elapsed_ms=0)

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
                _emit_step(run_id=run_id, step_id=sid, agent_id=agent_id, status="running", elapsed_ms=elapsed_ms, output_text=partial)

        def _on_heartbeat() -> None:
            touch_run_heartbeat(run_id)
            update_step(sid, last_activity_at=utc_now())
            ctrl_mid = _is_paused_or_stopped(run_id)
            if ctrl_mid == "paused":
                _mark_paused_local(run_id)
                cancel_run_processes(run_id)

        final_prompt = apply_agent_persona(
            prompt,
            agent_id,
            budgets,
            role_label=str((budgets.get(agent_id) or {}).get("role_hint") or ""),
        )
        res = run_agent(
            agent_id,
            final_prompt,
            cwd=cwd,
            mode=exec_mode,
            allow_read_tools=allow_read_tools,
            model=m_spec or None,
            idle_timeout_sec=idle_timeout_sec,
            max_timeout_sec=max_timeout_sec,
            on_progress=_on_progress,
            on_heartbeat=_on_heartbeat,
            run_id=run_id,
            long_run=True,
        )

        # Check if paused mid-round (via SIGUSR1 or DB control_state)
        ctrl_after = _is_paused_or_stopped(run_id)
        if ctrl_after == "paused":
            update_step(
                sid,
                status="cancelled",
                output_text=res.output_text,
                error_text="任务已暂停，恢复时将从本轮重新继续",
                duration_ms=res.duration_ms,
                finished_at=utc_now(),
            )
            _emit_step(run_id=run_id, step_id=sid, agent_id=agent_id, status="cancelled", elapsed_ms=res.duration_ms, output_text=res.output_text)
            _emit_run(update_run(run_id, status="paused", control_state="paused"))
            return 0
        if ctrl_after == "stopped" or is_cancelled(run_id):
            update_step(sid, status="cancelled", output_text=res.output_text, error_text="任务已取消", duration_ms=res.duration_ms, finished_at=utc_now())
            _emit_run(update_run(run_id, status="cancelled", control_state="stopped", finished_at=utc_now()))
            return 0

        if res.rate_limited:
            update_step(
                sid,
                status="failed",
                exit_code=res.exit_code,
                output_text=res.output_text,
                error_text=res.error_text or "触发平台限流，已自动暂停",
                duration_ms=res.duration_ms,
                finished_at=utc_now(),
            )
            _emit_step(run_id=run_id, step_id=sid, agent_id=agent_id, status="failed", elapsed_ms=res.duration_ms, output_text=res.error_text)
            _emit_run(update_run(
                run_id,
                status="paused",
                control_state="paused",
                pause_reason=res.cooldown_reason or "触发平台限流，已自动暂停保护",
            ))
            return 0

        st_status = "succeeded" if res.ok else "failed"
        update_step(
            sid,
            status=st_status,
            exit_code=res.exit_code,
            output_text=res.output_text,
            error_text=res.error_text,
            duration_ms=res.duration_ms,
            command_preview=res.command_preview,
            last_activity_at=utc_now(),
            finished_at=utc_now(),
        )
        _emit_step(
            run_id=run_id,
            step_id=sid,
            agent_id=agent_id,
            status=st_status,
            elapsed_ms=res.duration_ms,
            output_text=res.output_text or res.error_text,
        )

        if res.ok:
            any_succeeded = True
            last_output = res.output_text
            if stop_marker and stop_marker in (res.output_text or ""):
                _emit_run(update_run(
                    run_id,
                    status="succeeded",
                    control_state="stopped",
                    synthesis_text=f"第 {round_num} 轮检测到完成标记 `{stop_marker}`，已提前收敛完成。",
                    finished_at=utc_now(),
                ))
                return 0
        elif profile == "long":
            _emit_run(update_run(run_id, status="failed", control_state="stopped", finished_at=utc_now()))
            return 1

        # Wait between loop rounds in 1-second slices for instant Pause / Cancel response
        if round_num < max_rounds and interval_sec > 0:
            touch_run_heartbeat(run_id)
            _emit_run(update_run(run_id, status="running", pause_reason=f"第 {round_num} 轮已完成，{interval_sec}s 后启动第 {round_num + 1} 轮"))
            slept = 0.0
            while slept < interval_sec:
                time.sleep(min(_STOP_CHECK_SLICE, interval_sec - slept))
                slept += _STOP_CHECK_SLICE
                touch_run_heartbeat(run_id)
                ctrl_sl = _is_paused_or_stopped(run_id)
                if ctrl_sl == "paused":
                    _emit_run(update_run(run_id, status="paused", control_state="paused"))
                    return 0
                if ctrl_sl == "stopped":
                    _emit_run(update_run(run_id, status="cancelled", control_state="stopped", finished_at=utc_now()))
                    return 0
            update_run(run_id, pause_reason="")

    final_status = "succeeded" if any_succeeded else "failed"
    _emit_run(update_run(run_id, status=final_status, control_state="stopped", finished_at=utc_now()))
    return 0 if any_succeeded else 1


def pause_run(run_id: str, reason: str = "用户手动暂停") -> Dict[str, Any]:
    run = get_run(run_id)
    if not run:
        return {"ok": False, "error": f"未找到任务: {run_id}"}
    if run.get("status") not in ("queued", "running", "paused"):
        return {"ok": False, "error": f"当前状态 `{run.get('status')}` 不支持暂停"}

    updated = update_run(run_id, status="paused", control_state="paused", pause_reason=reason or "用户手动暂停")
    _mark_paused_local(run_id)
    pid = run.get("owner_pid")
    if pid == os.getpid():
        cancel_run_processes(run_id)
    elif pid and _is_pid_alive(pid):
        try:
            os.kill(int(pid), signal.SIGUSR1)
        except Exception:
            pass
    _emit_run(updated)
    return {"ok": True, "run": updated}


def resume_run(run_id: str, feedback: Optional[str] = None, *, detach: bool = True) -> Dict[str, Any]:
    run = get_run(run_id)
    if not run:
        return {"ok": False, "error": f"未找到任务: {run_id}"}
    if feedback and feedback.strip():
        enqueue_steering(run_id, feedback.strip())
    updated = update_run(run_id, status="queued", control_state="running", pause_reason="", finished_at=None)
    _emit_run(updated)
    if detach:
        pid = spawn_detached_worker(run_id)
        return {"ok": True, "worker_pid": pid, "run": get_run(run_id)}
    execute_worker_run(run_id)
    return {"ok": True, "run": get_run(run_id)}


def steer_run(run_id: str, instruction: str, *, auto_resume: bool = False) -> Dict[str, Any]:
    clean = (instruction or "").strip()
    if not clean:
        return {"ok": False, "error": "纠偏指令不能为空"}
    run = get_run(run_id)
    if not run:
        return {"ok": False, "error": f"未找到任务: {run_id}"}
    updated = enqueue_steering(run_id, clean)
    if auto_resume and run.get("status") == "paused":
        return resume_run(run_id, detach=True)
    return {"ok": True, "run": updated, "queued": len((updated or {}).get("steering_queue") or [])}
