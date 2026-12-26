"""Pet Companion chat engine, economy cost-tier router, and background task bridge."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import AGENT_META, events, get_agent_order
from .adapters import _zcode_is_ready, locate_cli, run_agent
from .db import _ensure_db, list_budgets, utc_now, with_write_retry
from .logging_util import get_logger
from .memory import DEFAULT_MEMORY_AGENTS, search_memories
from .pricing import economy_model_for, estimate_blended_rate, estimate_message_cost_usd
from .telemetry import _cached_native_usage_map, _evaluate_agent_health, compute_agent_quota, rank_agents

_LOG = get_logger("companion")
_COMPANION_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agenthub-companion")

_BACKGROUND_CUES = (
    "后台", "慢慢", "持续", "长期", "定期", "调研", "整理周报", "批量", "循环",
    "写草稿", "梳理一下", "深入研究", "monitor", "background", "long-run", "research",
)


def _row_to_config(row: Any) -> Dict[str, Any]:
    try:
        mem_agents = json.loads(row["memory_agents_json"] or "[]")
        if not isinstance(mem_agents, list):
            mem_agents = list(DEFAULT_MEMORY_AGENTS)
    except Exception:
        mem_agents = list(DEFAULT_MEMORY_AGENTS)
    try:
        excl = json.loads(row["memory_exclude_projects_json"] or "[]")
        if not isinstance(excl, list):
            excl = []
    except Exception:
        excl = []
    return {
        "routing_mode": str(row["routing_mode"] or "economy"),
        "preferred_agent": str(row["preferred_agent"] or ""),
        "preferred_model": str(row["preferred_model"] or ""),
        "daily_budget_usd": round(float(row["daily_budget_usd"] if row["daily_budget_usd"] is not None else 0.50), 4),
        "min_quota_pct": round(float(row["min_quota_pct"] if row["min_quota_pct"] is not None else 30.0), 1),
        "memory_enabled": bool(row["memory_enabled"]),
        "memory_cross_project": bool(row["memory_cross_project"]) if "memory_cross_project" in row.keys() else False,
        "memory_agents": [str(a) for a in mem_agents],
        "memory_exclude_projects": [str(p) for p in excl],
        "proactive_enabled": bool(row["proactive_enabled"]),
        "proactive_allow_external_polish": bool(row["proactive_allow_external_polish"]) if "proactive_allow_external_polish" in row.keys() else False,
        "proactive_interval_min": int(row["proactive_interval_min"] or 180),
        "proactive_max_per_day": int(row["proactive_max_per_day"] if row["proactive_max_per_day"] is not None else 2),
        "quiet_hours_start": int(row["quiet_hours_start"] if row["quiet_hours_start"] is not None else 23),
        "quiet_hours_end": int(row["quiet_hours_end"] if row["quiet_hours_end"] is not None else 8),
        "updated_at": row["updated_at"],
    }


def get_companion_config(db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    row = conn.execute("SELECT * FROM companion_config WHERE id = 1").fetchone()
    if not row:
        now = utc_now()
        with_write_retry(lambda: (
            conn.execute("INSERT OR IGNORE INTO companion_config (id, updated_at) VALUES (1, ?)", (now,)),
            conn.commit(),
        ))
        row = conn.execute("SELECT * FROM companion_config WHERE id = 1").fetchone()
    return _row_to_config(row)


def update_companion_config(db: Optional[Path] = None, **fields: Any) -> Dict[str, Any]:
    conn = _ensure_db(db)
    get_companion_config(db=db)
    updates: List[str] = []
    params: List[Any] = []

    if "routing_mode" in fields and fields["routing_mode"] is not None:
        rm = str(fields["routing_mode"]).strip().lower()
        if rm in ("economy", "balanced", "manual"):
            updates.append("routing_mode = ?")
            params.append(rm)
    for skey in ("preferred_agent", "preferred_model"):
        if skey in fields and fields[skey] is not None:
            updates.append(f"{skey} = ?")
            params.append(str(fields[skey]).strip())
    if "daily_budget_usd" in fields and fields["daily_budget_usd"] is not None:
        try:
            updates.append("daily_budget_usd = ?")
            params.append(max(0.0, min(50.0, float(fields["daily_budget_usd"]))))
        except (TypeError, ValueError):
            pass
    if "min_quota_pct" in fields and fields["min_quota_pct"] is not None:
        try:
            updates.append("min_quota_pct = ?")
            params.append(max(0.0, min(95.0, float(fields["min_quota_pct"]))))
        except (TypeError, ValueError):
            pass
    for bkey in ("memory_enabled", "memory_cross_project", "proactive_enabled", "proactive_allow_external_polish"):
        if bkey in fields and fields[bkey] is not None:
            updates.append(f"{bkey} = ?")
            params.append(1 if bool(fields[bkey]) else 0)
    if "memory_agents" in fields and isinstance(fields["memory_agents"], list):
        clean_agents = [str(a).strip().lower() for a in fields["memory_agents"] if str(a).strip()]
        updates.append("memory_agents_json = ?")
        params.append(json.dumps(clean_agents, ensure_ascii=False))
    if "memory_exclude_projects" in fields and isinstance(fields["memory_exclude_projects"], list):
        clean_excl = [str(p).strip() for p in fields["memory_exclude_projects"] if str(p).strip()]
        updates.append("memory_exclude_projects_json = ?")
        params.append(json.dumps(clean_excl, ensure_ascii=False))

    int_ranges = {
        "proactive_interval_min": (15, 1440),
        "proactive_max_per_day": (0, 20),
        "quiet_hours_start": (0, 23),
        "quiet_hours_end": (0, 23),
    }
    for ikey, (lo, hi) in int_ranges.items():
        if ikey in fields and fields[ikey] is not None:
            try:
                updates.append(f"{ikey} = ?")
                params.append(max(lo, min(hi, int(fields[ikey]))))
            except (TypeError, ValueError):
                pass

    if updates:
        updates.append("updated_at = ?")
        params.append(utc_now())
        with_write_retry(lambda: (
            conn.execute(f"UPDATE companion_config SET {', '.join(updates)} WHERE id = 1", params),
            conn.commit(),
        ))
    return get_companion_config(db=db)


def today_companion_spend_usd(db: Optional[Path] = None) -> float:
    conn = _ensure_db(db)
    day_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COALESCE(SUM(est_cost_usd), 0.0) AS s FROM companion_messages WHERE created_at LIKE ?",
        (f"{day_prefix}%",),
    ).fetchone()
    return round(float(row["s"] or 0.0), 6) if row else 0.0


def pick_economy_target(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    exclude_agents: Optional[List[str]] = None,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    """Selects the lowest-cost healthy CLI agent with remaining quota above `min_quota_pct`."""
    eff_cfg = cfg if cfg is not None else get_companion_config(db=db)
    excl = {str(a).strip().lower() for a in (exclude_agents or []) if str(a).strip()}
    excl.add("antigravity")
    min_quota = float(eff_cfg.get("min_quota_pct") if eff_cfg.get("min_quota_pct") is not None else 30.0)
    daily_budget = float(eff_cfg.get("daily_budget_usd") if eff_cfg.get("daily_budget_usd") is not None else 0.50)
    today_spend = today_companion_spend_usd(db=db)
    budget_exceeded = daily_budget > 0 and today_spend >= daily_budget

    budgets = list_budgets(path=db)
    native_map, agy_wins = _cached_native_usage_map()
    candidates: List[Tuple[int, float, float, str, str, Optional[float]]] = []

    for aid in get_agent_order():
        if aid in excl:
            continue
        b = budgets.get(aid) or {}
        if not b.get("enabled", True) or b.get("dormant", False):
            continue
        if not locate_cli(aid):
            continue
        needs_setup = (aid == "zcode" and not _zcode_is_ready())
        if needs_setup:
            continue
        nitem = native_map.get(aid) or {}
        usage = nitem.get("usage") or {}
        windows = agy_wins if (aid == "antigravity" and agy_wins) else list(usage.get("windows") or [])
        health_status, _, _ = _evaluate_agent_health({"available": True, "needsSetup": False}, b, usage, windows)
        if health_status not in ("ready", "budget_warn"):
            continue
        rem_pct: Optional[float] = None
        try:
            q = compute_agent_quota(aid, usage, windows, b)
            raw_rem = q.get("remainingPercent")
            if raw_rem is not None:
                rem_pct = float(raw_rem)
        except Exception:
            rem_pct = None
        below_guard = 1 if (rem_pct is not None and rem_pct < min_quota) else 0
        econ_model, blended_rate = economy_model_for(aid)
        if not econ_model:
            econ_model = str(b.get("default_model") or "")
            blended_rate = estimate_blended_rate(aid, econ_model)
        score_rem = -(rem_pct if rem_pct is not None else 50.0)
        candidates.append((below_guard, blended_rate, score_rem, aid, econ_model, rem_pct))

    if not candidates:
        return {
            "agent_id": None,
            "model_spec": "",
            "display_name": "无可用省钱 CLI",
            "est_usd_per_1m": None,
            "remaining_percent": None,
            "reason": "未检测到就绪且未冷却的外部 CLI（可安装 ollama 或配置 zcode/minimax/gemini）",
            "today_spend_usd": today_spend,
            "daily_budget_usd": daily_budget,
            "budget_exceeded": budget_exceeded,
        }

    candidates.sort()
    below_guard, rate, _, aid, model_spec, rem_pct = candidates[0]
    short = AGENT_META.get(aid, {}).get("short", aid)
    model_short = model_spec.split("/", 1)[-1] if model_spec else "默认模型"
    if rate == 0.0:
        reason = f"本地零成本模型 · {short} / {model_short}"
    elif below_guard:
        reason = f"全部候选低于额度保护线({min_quota:g}%)，暂选最低价 {short} / {model_short}"
    else:
        rem_txt = f" · 剩 {rem_pct:.0f}%" if rem_pct is not None else ""
        reason = f"省钱自动 · {short} / {model_short} (~${rate:g}/1M){rem_txt}"

    return {
        "agent_id": aid,
        "model_spec": model_spec,
        "display_name": f"{short} · {model_short}",
        "est_usd_per_1m": rate,
        "remaining_percent": round(rem_pct, 1) if rem_pct is not None else None,
        "reason": reason,
        "today_spend_usd": today_spend,
        "daily_budget_usd": daily_budget,
        "budget_exceeded": budget_exceeded,
    }


def classify_mode(message: str, explicit_mode: str = "auto") -> str:
    m = (explicit_mode or "auto").strip().lower()
    if m in ("chat", "background", "loop"):
        return m
    txt = (message or "").strip().lower()
    if any(cue in txt for cue in _BACKGROUND_CUES):
        return "background"
    if len(txt) >= 360 and ("1." in txt or "步骤" in txt or "分步" in txt):
        return "background"
    return "chat"


def _row_to_thread(row: Any) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"] or "新对话",
        "project_path": row["project_path"] or "",
        "routing_mode": row["routing_mode"] or "economy",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_message(row: Any) -> Dict[str, Any]:
    try:
        refs = json.loads(row["memory_refs_json"] or "[]")
        if not isinstance(refs, list):
            refs = []
    except Exception:
        refs = []
    return {
        "id": row["id"],
        "thread_id": row["thread_id"],
        "role": row["role"],
        "content": row["content"] or "",
        "mode": row["mode"] or "chat",
        "agent_id": row["agent_id"] or "",
        "model_spec": row["model_spec"] or "",
        "run_id": row["run_id"],
        "status": row["status"] or "done",
        "est_cost_usd": float(row["est_cost_usd"] or 0.0),
        "memory_refs": refs,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_threads(limit: int = 30, db: Optional[Path] = None) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    safe_lim = max(1, min(int(limit), 100))
    rows = conn.execute(
        """
        SELECT t.*,
               (SELECT COUNT(*) FROM companion_messages m WHERE m.thread_id = t.id) AS msg_count,
               (SELECT content FROM companion_messages m WHERE m.thread_id = t.id ORDER BY m.created_at DESC LIMIT 1) AS last_preview
        FROM companion_threads t
        ORDER BY t.updated_at DESC
        LIMIT ?
        """,
        (safe_lim,),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        item = _row_to_thread(r)
        item["message_count"] = int(r["msg_count"] or 0)
        item["last_preview"] = str(r["last_preview"] or "")[:80]
        out.append(item)
    return out


def get_thread(thread_id: str, db: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    conn = _ensure_db(db)
    row = conn.execute("SELECT * FROM companion_threads WHERE id = ?", (str(thread_id),)).fetchone()
    if not row:
        return None
    msg_rows = conn.execute(
        "SELECT * FROM companion_messages WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC",
        (str(thread_id),),
    ).fetchall()
    thread = _row_to_thread(row)
    thread["messages"] = [_row_to_message(m) for m in msg_rows]
    return thread


def delete_thread(thread_id: str, db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)

    def _del() -> int:
        cur = conn.execute("DELETE FROM companion_threads WHERE id = ?", (str(thread_id),))
        conn.commit()
        return int(cur.rowcount or 0)

    deleted = with_write_retry(_del)
    return {"ok": deleted > 0, "deleted": deleted}


def _build_chat_prompt(
    user_message: str,
    history: List[Dict[str, Any]],
    mem_hits: List[Dict[str, Any]],
    project_path: str,
) -> str:
    parts = [
        "你是 Agent Hub 的桌面精灵伴侣（轻聊与后台慢跑副手）。"
        "请用简洁、自然、直接可执行的中文回答，避免长篇寒暄与重复背景。"
    ]
    if project_path:
        parts.append(f"当前关联项目目录：{project_path}")
    if mem_hits:
        mem_lines = []
        for h in mem_hits[:3]:
            src = h.get("source_agent") or "unknown"
            proj = h.get("project_name") or "未归类"
            mem_lines.append(f"- [{src}/{proj}] {h.get('title','')}: {str(h.get('summary_text') or '')[:180]}")
        parts.append("【跨工具本地记忆参考（已脱敏，按需引用）】\n" + "\n".join(mem_lines))
    if history:
        h_lines = []
        for m in history[-6:]:
            who = "用户" if m.get("role") == "user" else "精灵"
            h_lines.append(f"{who}: {str(m.get('content') or '')[:320]}")
        parts.append("【近期对话】\n" + "\n".join(h_lines))
    parts.append(f"【用户当前消息】\n{user_message}")
    return "\n\n".join(parts)


def sync_run_completion(run_id: str, status: str, final_output: str = "", db: Optional[Path] = None) -> None:
    """Updates any companion assistant message linked to a background/loop run and notifies UI."""
    conn = _ensure_db(db)
    rows = conn.execute(
        "SELECT id, thread_id, agent_id, model_spec, content FROM companion_messages WHERE run_id = ?",
        (str(run_id),),
    ).fetchall()
    if not rows:
        return
    now = utc_now()
    msg_status = "done" if status == "succeeded" else ("cancelled" if status == "cancelled" else "failed")
    clean_out = (final_output or "").strip()
    if len(clean_out) > 6000:
        clean_out = clean_out[:6000] + "\n…（完整输出请在工作台查看）"
    for r in rows:
        prefix = "后台任务已完成" if msg_status == "done" else ("后台任务已取消" if msg_status == "cancelled" else "后台任务失败")
        body = f"**{prefix}**（`{run_id}`）\n\n{clean_out}" if clean_out else f"**{prefix}**（`{run_id}`），点击打开工作台查看详情。"
        cost = estimate_message_cost_usd(r["agent_id"] or "", r["model_spec"] or "", 200, len(clean_out))
        with_write_retry(lambda rid=r["id"], b=body, c=cost: (
            conn.execute(
                "UPDATE companion_messages SET content = ?, status = ?, est_cost_usd = est_cost_usd + ?, updated_at = ? WHERE id = ?",
                (b, msg_status, c, now, rid),
            ),
            conn.execute("UPDATE companion_threads SET updated_at = ? WHERE id = ?", (now, r["thread_id"])),
            conn.commit(),
        ))
        events.publish(
            "companion_reply",
            {
                "thread_id": r["thread_id"],
                "message_id": r["id"],
                "run_id": run_id,
                "agent_id": r["agent_id"] or "",
                "status": msg_status,
                "preview": (clean_out or prefix)[:140],
                "is_background": True,
            },
        )


def _resolve_target(
    cfg: Dict[str, Any],
    routing_mode: str,
    explicit_agent: Optional[str],
    explicit_model: Optional[str],
    db: Optional[Path],
) -> Dict[str, Any]:
    if routing_mode == "manual" and explicit_agent:
        aid = explicit_agent.strip().lower()
        mspec = (explicit_model or "").strip()
        rate = estimate_blended_rate(aid, mspec)
        return {
            "agent_id": aid,
            "model_spec": mspec,
            "est_usd_per_1m": rate,
            "reason": f"指定成员 · {aid}",
            "today_spend_usd": today_companion_spend_usd(db=db),
            "daily_budget_usd": float(cfg.get("daily_budget_usd") or 0.50),
            "budget_exceeded": False,
        }
    if routing_mode == "balanced":
        picks = rank_agents("general", count=1)
        if picks:
            aid = picks[0]
            mspec = (explicit_model or "").strip()
            return {
                "agent_id": aid,
                "model_spec": mspec,
                "est_usd_per_1m": estimate_blended_rate(aid, mspec),
                "reason": f"均衡路由 · {aid}",
                "today_spend_usd": today_companion_spend_usd(db=db),
                "daily_budget_usd": float(cfg.get("daily_budget_usd") or 0.50),
                "budget_exceeded": False,
            }
    return pick_economy_target(cfg, db=db)


def send_message(
    message: str,
    *,
    thread_id: Optional[str] = None,
    mode: str = "auto",
    routing_mode: Optional[str] = None,
    agent_id: Optional[str] = None,
    model_spec: Optional[str] = None,
    project_path: Optional[str] = None,
    max_rounds: int = 5,
    ignore_budget: bool = False,
    sync: bool = False,
    runner: Optional[Callable[..., Any]] = None,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    """Sends a message to the Pet Companion (inline quick chat or detached economy background run)."""
    clean_msg = (message or "").strip()
    if not clean_msg:
        return {"ok": False, "error": "消息不能为空"}

    cfg = get_companion_config(db=db)
    eff_routing = str(routing_mode or cfg.get("routing_mode") or "economy").strip().lower()
    if eff_routing not in ("economy", "balanced", "manual"):
        eff_routing = "economy"
    eff_agent = agent_id or (cfg.get("preferred_agent") if eff_routing == "manual" else None)
    eff_model = model_spec if model_spec is not None else (cfg.get("preferred_model") if eff_routing == "manual" else None)
    resolved_mode = classify_mode(clean_msg, explicit_mode=mode)

    target = _resolve_target(cfg, eff_routing, eff_agent, eff_model, db=db)
    if eff_routing == "economy" and target.get("budget_exceeded") and not ignore_budget and (target.get("est_usd_per_1m") or 0.0) > 0.0:
        return {
            "ok": False,
            "budget_exceeded": True,
            "today_spend_usd": target.get("today_spend_usd"),
            "daily_budget_usd": target.get("daily_budget_usd"),
            "error": f"今日经济预算已达上限 (${target['today_spend_usd']:.4f} / ${target['daily_budget_usd']:.2f})，可在设置中调高上限或切换本地模型。",
        }

    chosen_agent = target.get("agent_id")
    chosen_model = str(target.get("model_spec") or "")
    if not chosen_agent and runner is None:
        return {"ok": False, "error": target.get("reason") or "当前没有可用的 CLI Agent"}
    if not chosen_agent:
        chosen_agent = "zcode"

    conn = _ensure_db(db)
    now = utc_now()
    proj = (project_path or "").strip()

    # Create or load thread
    tid = (thread_id or "").strip()
    history: List[Dict[str, Any]] = []
    if tid:
        existing_thread = get_thread(tid, db=db)
        if existing_thread:
            history = list(existing_thread.get("messages") or [])
            if not proj:
                proj = existing_thread.get("project_path") or ""
        else:
            tid = ""
    if not tid:
        tid = f"ct_{uuid.uuid4().hex[:10]}"
        title = clean_msg.splitlines()[0][:36]
        with_write_retry(lambda: (
            conn.execute(
                "INSERT INTO companion_threads (id, title, project_path, routing_mode, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (tid, title, proj, eff_routing, now, now),
            ),
            conn.commit(),
        ))

    mem_hits: List[Dict[str, Any]] = []
    if cfg.get("memory_enabled", True):
        try:
            proj_filter = (proj or None) if not cfg.get("memory_cross_project", False) else None
            mem_hits = search_memories(clean_msg, project=proj_filter, limit=3, db=db)
        except Exception as exc:
            _LOG.debug("memory lookup skipped: %s", exc)
    mem_refs = [
        {"id": h["id"], "agent": h["source_agent"], "project": h["project_name"], "title": h["title"]}
        for h in mem_hits
    ]

    user_mid = f"cm_{uuid.uuid4().hex[:10]}"
    asst_mid = f"cm_{uuid.uuid4().hex[:10]}"

    def _insert_pair(asst_content: str, run_id: Optional[str]) -> None:
        conn.execute(
            """
            INSERT INTO companion_messages (id, thread_id, role, content, mode, agent_id, model_spec, run_id, status, est_cost_usd, memory_refs_json, created_at, updated_at)
            VALUES (?, ?, 'user', ?, ?, '', '', NULL, 'done', 0.0, '[]', ?, ?)
            """,
            (user_mid, tid, clean_msg, resolved_mode, now, now),
        )
        conn.execute(
            """
            INSERT INTO companion_messages (id, thread_id, role, content, mode, agent_id, model_spec, run_id, status, est_cost_usd, memory_refs_json, created_at, updated_at)
            VALUES (?, ?, 'assistant', ?, ?, ?, ?, ?, 'running', 0.0, ?, ?, ?)
            """,
            (asst_mid, tid, asst_content, resolved_mode, chosen_agent, chosen_model, run_id, json.dumps(mem_refs, ensure_ascii=False), now, now),
        )
        conn.execute("UPDATE companion_threads SET updated_at = ? WHERE id = ?", (now, tid))
        conn.commit()

    # Background / Loop mode -> detached longrun worker
    if resolved_mode in ("background", "loop"):
        from .orchestrator import start_run
        full_prompt = _build_chat_prompt(clean_msg, history, mem_hits, proj)
        model_map = {chosen_agent: chosen_model} if chosen_model else None
        run_obj = start_run(
            kind="delegate",
            title=clean_msg.splitlines()[0][:40],
            prompt=full_prompt,
            agents=[chosen_agent],
            models=model_map,
            mode="readonly",
            project_path=(proj or None),
            execution_profile=("loop" if resolved_mode == "loop" else "long"),
            rounds=max(1, min(int(max_rounds), 20)),
            min_quota_pct=float(cfg.get("min_quota_pct") or 10.0),
            detach=True,
            background=True,
            enforce_priority=False,
        )
        rid = str(run_obj.get("id") or "")
        short = AGENT_META.get(chosen_agent, {}).get("short", chosen_agent)
        model_lbl = chosen_model.split("/", 1)[-1] if chosen_model else "默认模型"
        mode_lbl = "后台持续循环" if resolved_mode == "loop" else "后台慢跑"
        placeholder = f"已交给 **{short} · {model_lbl}** 在{mode_lbl}执行（`{rid}`），完成后我会冒泡告诉你。"
        with_write_retry(lambda: _insert_pair(placeholder, rid))
        events.publish(
            "companion_message_update",
            {"thread_id": tid, "message_id": asst_mid, "status": "running", "content": placeholder, "run_id": rid},
        )
        return {
            "ok": True,
            "thread_id": tid,
            "user_message_id": user_mid,
            "assistant_message_id": asst_mid,
            "mode": resolved_mode,
            "run_id": rid,
            "agent_id": chosen_agent,
            "model_spec": chosen_model,
            "memory_refs": mem_refs,
            "status": "running",
        }

    # Quick chat mode
    full_prompt = _build_chat_prompt(clean_msg, history, mem_hits, proj)
    with_write_retry(lambda: _insert_pair("思考中…", None))

    def _run_chat_job() -> Dict[str, Any]:
        exec_fn = runner or run_agent
        last_emit = [0.0]

        def _on_prog(partial: str) -> None:
            import time as _t
            now_m = _t.monotonic()
            if now_m - last_emit[0] < 0.8:
                return
            last_emit[0] = now_m
            events.publish(
                "companion_message_update",
                {"thread_id": tid, "message_id": asst_mid, "status": "running", "content": partial[:8000]},
            )

        try:
            res = exec_fn(
                chosen_agent,
                full_prompt,
                cwd=(proj or None),
                mode="readonly",
                allow_read_tools=bool(proj),
                model=(chosen_model or None),
                timeout_preset="fast",
                on_progress=_on_prog,
            )
            ok = bool(getattr(res, "ok", False))
            out_text = str(getattr(res, "output_text", "") or "").strip()
            err_text = str(getattr(res, "error_text", "") or "").strip()
            final_text = out_text if ok else (err_text or out_text or "调用失败，请稍后重试")
            final_status = "done" if ok else "failed"
        except Exception as exc:
            _LOG.warning("companion chat failed (%s): %s", chosen_agent, exc)
            final_text = f"调用 {chosen_agent} 出错：{exc}"
            final_status = "failed"

        cost = estimate_message_cost_usd(chosen_agent, chosen_model, len(full_prompt), len(final_text))
        done_at = utc_now()
        with_write_retry(lambda: (
            conn.execute(
                "UPDATE companion_messages SET content = ?, status = ?, est_cost_usd = ?, updated_at = ? WHERE id = ?",
                (final_text, final_status, cost, done_at, asst_mid),
            ),
            conn.execute("UPDATE companion_threads SET updated_at = ? WHERE id = ?", (done_at, tid)),
            conn.commit(),
        ))
        events.publish(
            "companion_reply",
            {
                "thread_id": tid,
                "message_id": asst_mid,
                "agent_id": chosen_agent,
                "model_spec": chosen_model,
                "status": final_status,
                "preview": final_text[:140],
                "is_background": False,
                "est_cost_usd": cost,
            },
        )
        return {"status": final_status, "content": final_text, "est_cost_usd": cost}

    if sync:
        outcome = _run_chat_job()
        return {
            "ok": outcome["status"] == "done",
            "thread_id": tid,
            "user_message_id": user_mid,
            "assistant_message_id": asst_mid,
            "mode": resolved_mode,
            "agent_id": chosen_agent,
            "model_spec": chosen_model,
            "memory_refs": mem_refs,
            **outcome,
        }

    _COMPANION_POOL.submit(_run_chat_job)
    return {
        "ok": True,
        "thread_id": tid,
        "user_message_id": user_mid,
        "assistant_message_id": asst_mid,
        "mode": resolved_mode,
        "agent_id": chosen_agent,
        "model_spec": chosen_model,
        "memory_refs": mem_refs,
        "status": "running",
    }
