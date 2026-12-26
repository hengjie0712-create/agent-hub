"""Proactive cross-agent reflection engine and anti-annoyance scheduler for the Desktop Pet."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import events
from .adapters import run_agent
from .companion import get_companion_config, pick_economy_target, send_message
from .db import _ensure_db, utc_now, with_write_retry
from .handoff import redact_secrets
from .logging_util import get_logger
from .memory import index_all_memories

_LOG = get_logger("proactive")

_EXPENSIVE_AGENTS = {"claude", "codex", "antigravity"}
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False


def _parse_iso(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _in_quiet_hours(now_local_hour: int, start_h: int, end_h: int) -> bool:
    if start_h == end_h:
        return False
    if start_h < end_h:
        return start_h <= now_local_hour < end_h
    return now_local_hour >= start_h or now_local_hour < end_h


def _normalize_error_sig(text: str) -> str:
    s = (text or "").lower()
    s = re.sub(r"/[^\s'\"]+", "<path>", s)
    s = re.sub(r"\b[0-9a-f]{7,}\b", "<id>", s)
    s = re.sub(r"\d+", "<n>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:90]


def _row_to_insight(row: Any) -> Dict[str, Any]:
    try:
        refs = json.loads(row["source_refs_json"] or "[]")
        if not isinstance(refs, list):
            refs = []
    except Exception:
        refs = []
    return {
        "id": row["id"],
        "dedup_key": row["dedup_key"],
        "category": row["category"],
        "title": row["title"],
        "body": row["body"],
        "suggested_prompt": row["suggested_prompt"] or "",
        "suggested_project": row["suggested_project"] or "",
        "source_refs": refs,
        "status": row["status"] or "unread",
        "feedback": row["feedback"] or "",
        "model_used": row["model_used"] or "local-rules",
        "created_at": row["created_at"],
        "shown_at": row["shown_at"],
        "acted_at": row["acted_at"],
    }


def list_insights(limit: int = 30, include_dismissed: bool = False, db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    safe_lim = max(1, min(int(limit), 100))
    where = "" if include_dismissed else "WHERE status != 'dismissed'"
    rows = conn.execute(
        f"SELECT * FROM proactive_insights {where} ORDER BY created_at DESC LIMIT ?",
        (safe_lim,),
    ).fetchall()
    unread_row = conn.execute(
        "SELECT COUNT(*) AS c FROM proactive_insights WHERE status = 'unread'"
    ).fetchone()
    return {
        "insights": [_row_to_insight(r) for r in rows],
        "unread_count": int(unread_row["c"] or 0) if unread_row else 0,
    }


def _suppressed_categories(conn: Any) -> set:
    rows = conn.execute(
        """
        SELECT category, COUNT(*) AS c
        FROM proactive_insights
        WHERE feedback = 'less_like_this'
        GROUP BY category
        HAVING c >= 2
        """
    ).fetchall()
    return {str(r["category"]) for r in rows}


def _today_insight_count(conn: Any, now_dt: datetime) -> int:
    day_prefix = now_dt.strftime("%Y-%m-%d")
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM proactive_insights WHERE created_at LIKE ?",
        (f"{day_prefix}%",),
    ).fetchone()
    return int(row["c"] or 0) if row else 0


def _detect_candidates(
    conn: Any,
    *,
    now_dt: datetime,
    overview: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    week_key = now_dt.strftime("%G-W%V")
    cutoff_7d = now_dt - timedelta(days=7)
    cutoff_24h = now_dt - timedelta(hours=24)

    rows = conn.execute(
        "SELECT * FROM memory_entries ORDER BY session_updated_at DESC LIMIT 120"
    ).fetchall()
    entries: List[Dict[str, Any]] = []
    for r in rows:
        dt = _parse_iso(r["session_updated_at"]) or now_dt
        if dt < cutoff_7d:
            continue
        try:
            todos = json.loads(r["open_todos_json"] or "[]")
        except Exception:
            todos = []
        try:
            errs = json.loads(r["errors_json"] or "[]")
        except Exception:
            errs = []
        entries.append({
            "id": r["id"],
            "agent": r["source_agent"],
            "title": r["title"] or "",
            "project_name": r["project_name"] or "",
            "project_path": r["project_path"] or "",
            "summary": r["summary_text"] or "",
            "todos": todos if isinstance(todos, list) else [],
            "errors": errs if isinstance(errs, list) else [],
            "dt": dt,
        })

    candidates: List[Dict[str, Any]] = []

    # 1. Forgotten threads: stale (24h-7d) entries with open todos and no newer session in same project
    newest_by_proj: Dict[str, datetime] = {}
    for e in entries:
        pn = e["project_name"]
        if pn and (pn not in newest_by_proj or e["dt"] > newest_by_proj[pn]):
            newest_by_proj[pn] = e["dt"]

    for e in entries:
        if e["todos"] and e["dt"] <= cutoff_24h:
            pn = e["project_name"]
            if pn and newest_by_proj.get(pn, e["dt"]) > e["dt"] + timedelta(hours=2):
                continue
            age_days = max(1, int((now_dt - e["dt"]).total_seconds() // 86400))
            todo_txt = str(e["todos"][0])[:90]
            anchor = hashlib.sha1(f"{e['agent']}:{e['title']}".encode("utf-8", errors="ignore")).hexdigest()[:8]
            candidates.append({
                "category": "forgotten_thread",
                "dedup_key": f"forgotten_thread:{week_key}:{anchor}",
                "title": f"遗忘线头：{e['title'][:26]}",
                "body": f"{age_days} 天前你在 {e['agent']}（{pn or '未归类'}）留下待办「{todo_txt}」，之后还没收尾。要我后台用便宜模型先整理一版草稿或清单吗？",
                "suggested_prompt": f"帮我回顾「{e['title']}」的未完待办「{todo_txt}」，并给出可直接落地的推进草稿与检查清单。",
                "suggested_project": e["project_path"],
                "source_refs": [{"id": e["id"], "agent": e["agent"], "title": e["title"]}],
            })
            break

    # 2. Recurring pitfall: error signatures seen >= 2 times across distinct sessions
    sig_hits: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for e in entries:
        seen_in_entry = set()
        for err in e["errors"]:
            sig = _normalize_error_sig(str(err))
            if len(sig) < 12 or sig in seen_in_entry:
                continue
            seen_in_entry.add(sig)
            sig_hits[sig].append({"entry": e, "raw": str(err)[:110]})

    for sig, hits in sorted(sig_hits.items(), key=lambda kv: len(kv[1]), reverse=True):
        if len(hits) < 2:
            continue
        agents_involved = sorted({h["entry"]["agent"] for h in hits})
        sample = hits[0]["raw"]
        anchor = hashlib.sha1(sig.encode("utf-8", errors="ignore")).hexdigest()[:8]
        candidates.append({
            "category": "recurring_pitfall",
            "dedup_key": f"recurring_pitfall:{week_key}:{anchor}",
            "title": f"重复踩坑提醒（出现 {len(hits)} 次）",
            "body": f"近 7 天你在 {' / '.join(agents_involved)} 里反复碰到类似报错：「{sample}」。要不要让便宜模型帮你沉淀成一条避坑规则？",
            "suggested_prompt": f"基于近 7 天反复出现的报错「{sample}」，请帮我分析可能根因并起草一份简短的排查清单与避坑规则（Markdown）。",
            "suggested_project": hits[0]["entry"]["project_path"],
            "source_refs": [{"id": h["entry"]["id"], "agent": h["entry"]["agent"], "title": h["entry"]["title"]} for h in hits[:4]],
        })
        break

    # 3. Cost efficiency: expensive agents dominate weekly spend
    ov = overview
    if ov is None:
        try:
            from .telemetry import get_overview
            ov = get_overview(force=False)
        except Exception:
            ov = None
    if ov and isinstance(ov.get("agents"), list):
        exp_usd = 0.0
        total_usd = 0.0
        for a in ov["agents"]:
            usd = float(((a.get("costEstimate") or {}).get("weekUSD")) or 0.0)
            total_usd += usd
            if str(a.get("id") or "") in _EXPENSIVE_AGENTS:
                exp_usd += usd
        light_count = sum(1 for e in entries if e["agent"] in _EXPENSIVE_AGENTS)
        if total_usd >= 0.5 and (exp_usd / total_usd) >= 0.70 and light_count >= 3:
            pct = int(round((exp_usd / total_usd) * 100))
            candidates.append({
                "category": "cost_efficiency",
                "dedup_key": f"cost_efficiency:{week_key}",
                "title": f"高价模型占比 {pct}%（可省钱分流）",
                "body": f"本周估算花费约 ${total_usd:.2f}，其中 {pct}% 来自主力高价模型。以后不急的整理、调研和初稿可以直接点开我切「省钱自动」后台跑。",
                "suggested_prompt": "请帮我盘点最近一周哪些任务适合用低成本 Flash 模型后台完成，并给出一份省钱分流小建议。",
                "suggested_project": "",
                "source_refs": [{"agent": "hub", "title": f"周估算 ${total_usd:.2f}"}],
            })

    # 4. Cross-agent link: >= 2 agents touched the same project within 7 days
    proj_agents: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for e in entries:
        pn = e["project_name"]
        if pn and pn != "未归类项目":
            proj_agents[pn].append(e)
    for pn, group in sorted(proj_agents.items(), key=lambda kv: len({x["agent"] for x in kv[1]}), reverse=True):
        distinct = sorted({x["agent"] for x in group})
        if len(distinct) < 2:
            continue
        titles = "、".join(x["title"][:20] for x in group[:2])
        anchor = hashlib.sha1(pn.encode("utf-8", errors="ignore")).hexdigest()[:8]
        candidates.append({
            "category": "cross_agent_link",
            "dedup_key": f"cross_agent_link:{week_key}:{anchor}",
            "title": f"跨工具关联：{pn}",
            "body": f"本周你同时用 {' 和 '.join(distinct)} 处理过「{pn}」（如：{titles}）。要不要让我后台把两边结论串起来做个对齐摘要？",
            "suggested_prompt": f"请帮我整合本周在 {' / '.join(distinct)} 关于项目「{pn}」的进展与结论（参考：{titles}），列出一致项、分歧点和下一步优先级。",
            "suggested_project": group[0]["project_path"],
            "source_refs": [{"id": x["id"], "agent": x["agent"], "title": x["title"]} for x in group[:4]],
        })
        break

    return candidates


def _polish_with_cheap_llm(
    candidate: Dict[str, Any],
    cfg: Dict[str, Any],
    *,
    runner: Optional[Callable[..., Any]] = None,
    db: Optional[Path] = None,
) -> Tuple[str, str, str, str]:
    """Optional light LLM polish using the cheapest healthy CLI. Returns (title, body, prompt, model_used)."""
    if runner is None:
        target = pick_economy_target(cfg, db=db)
        aid = target.get("agent_id")
        mspec = str(target.get("model_spec") or "")
        if not aid or target.get("budget_exceeded"):
            return candidate["title"], candidate["body"], candidate["suggested_prompt"], "local-rules"
        exec_fn = run_agent
    else:
        aid = "mock"
        mspec = "mock-flash"
        exec_fn = runner

    raw_payload = json.dumps({
        "category": candidate["category"],
        "title": candidate["title"],
        "body": candidate["body"],
        "suggested_prompt": candidate["suggested_prompt"],
    }, ensure_ascii=False)
    safe_payload, _ = redact_secrets(raw_payload)
    prompt = (
        "你是桌面精灵伴侣。请把下面一条结构化反馈润色得更像贴心搭子的一句简短提醒，"
        "严格只输出 JSON（含 title/body/suggested_prompt 三个字符串字段，body ≤ 80 字，不要 Markdown 代码块）：\n"
        f"{safe_payload[:2800]}"
    )
    try:
        res = exec_fn(
            aid,
            prompt,
            cwd=None,
            mode="readonly",
            allow_read_tools=False,
            model=(mspec or None),
            timeout_preset="fast",
        )
        if not getattr(res, "ok", False):
            return candidate["title"], candidate["body"], candidate["suggested_prompt"], "local-rules"
        txt = str(getattr(res, "output_text", "") or "").strip()
        m = re.search(r"\{[\s\S]*\}", txt)
        if not m:
            return candidate["title"], candidate["body"], candidate["suggested_prompt"], "local-rules"
        parsed = json.loads(m.group(0))
        t = str(parsed.get("title") or candidate["title"]).strip()[:48]
        b = str(parsed.get("body") or candidate["body"]).strip()[:180]
        sp = str(parsed.get("suggested_prompt") or candidate["suggested_prompt"]).strip()[:400]
        return t, b, sp, (f"{aid}/{mspec}" if mspec else aid)
    except Exception as exc:
        _LOG.debug("proactive LLM polish fallback to local-rules: %s", exc)
        return candidate["title"], candidate["body"], candidate["suggested_prompt"], "local-rules"


def generate_proactive_insights(
    *,
    manual: bool = False,
    use_llm: bool = True,
    now_dt: Optional[datetime] = None,
    overview: Optional[Dict[str, Any]] = None,
    runner: Optional[Callable[..., Any]] = None,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    """Generates deduplicated proactive insights respecting quiet hours, daily caps, and feedback."""
    cfg = get_companion_config(db=db)
    if not manual and not cfg.get("proactive_enabled", True):
        return {"ok": True, "skipped": True, "reason": "disabled", "created": []}

    now = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    conn = _ensure_db(db)

    if not manual:
        local_hour = now.astimezone().hour
        if _in_quiet_hours(local_hour, int(cfg.get("quiet_hours_start", 23)), int(cfg.get("quiet_hours_end", 8))):
            return {"ok": True, "skipped": True, "reason": "quiet_hours", "created": []}
        cap = max(0, int(cfg.get("proactive_max_per_day", 2)))
        already = _today_insight_count(conn, now)
        if cap == 0 or already >= cap:
            return {"ok": True, "skipped": True, "reason": "daily_cap", "created": []}
        remaining_quota = cap - already
    else:
        remaining_quota = 4

    suppressed = set() if manual else _suppressed_categories(conn)
    candidates = _detect_candidates(conn, now_dt=now, overview=overview)
    created: List[Dict[str, Any]] = []

    for cand in candidates:
        if len(created) >= remaining_quota:
            break
        if cand["category"] in suppressed:
            continue
        exists = conn.execute(
            "SELECT 1 FROM proactive_insights WHERE dedup_key = ?",
            (cand["dedup_key"],),
        ).fetchone()
        if exists:
            continue

        allow_polish = bool(use_llm and cfg.get("proactive_allow_external_polish", False))
        title, body, sprompt, model_used = (
            _polish_with_cheap_llm(cand, cfg, runner=runner, db=db)
            if allow_polish
            else (cand["title"], cand["body"], cand["suggested_prompt"], "local-rules")
        )
        title, _ = redact_secrets(title)
        body, _ = redact_secrets(body)
        sprompt, _ = redact_secrets(sprompt)
        iid = f"pi_{uuid.uuid4().hex[:10]}"
        created_iso = now.isoformat(timespec="seconds").replace("+00:00", "Z")

        def _ins() -> None:
            conn.execute(
                """
                INSERT OR IGNORE INTO proactive_insights (
                    id, dedup_key, category, title, body, suggested_prompt,
                    suggested_project, source_refs_json, status, feedback,
                    model_used, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unread', '', ?, ?)
                """,
                (
                    iid,
                    cand["dedup_key"],
                    cand["category"],
                    title,
                    body,
                    sprompt,
                    cand.get("suggested_project") or "",
                    json.dumps(cand.get("source_refs") or [], ensure_ascii=False),
                    model_used,
                    created_iso,
                ),
            )
            conn.commit()

        with_write_retry(_ins)
        row = conn.execute("SELECT * FROM proactive_insights WHERE id = ?", (iid,)).fetchone()
        if row:
            obj = _row_to_insight(row)
            created.append(obj)
            events.publish("proactive_insight", obj)

    return {"ok": True, "created": created, "unread_count": list_insights(db=db)["unread_count"]}


def act_on_insight(insight_id: str, action: str, db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    row = conn.execute("SELECT * FROM proactive_insights WHERE id = ?", (str(insight_id),)).fetchone()
    if not row:
        return {"ok": False, "error": f"未找到洞察记录: {insight_id}"}
    insight = _row_to_insight(row)
    act = (action or "").strip().lower()
    now = utc_now()

    if act == "dismiss":
        with_write_retry(lambda: (
            conn.execute("UPDATE proactive_insights SET status = 'dismissed', acted_at = ? WHERE id = ?", (now, insight_id)),
            conn.commit(),
        ))
    elif act == "mark_shown":
        with_write_retry(lambda: (
            conn.execute("UPDATE proactive_insights SET shown_at = COALESCE(shown_at, ?) WHERE id = ?", (now, insight_id)),
            conn.commit(),
        ))
    elif act == "helpful":
        with_write_retry(lambda: (
            conn.execute("UPDATE proactive_insights SET status = 'read', feedback = 'helpful', acted_at = ? WHERE id = ?", (now, insight_id)),
            conn.commit(),
        ))
    elif act == "less_like_this":
        with_write_retry(lambda: (
            conn.execute("UPDATE proactive_insights SET status = 'dismissed', feedback = 'less_like_this', acted_at = ? WHERE id = ?", (now, insight_id)),
            conn.commit(),
        ))
    elif act == "dispatch":
        prompt = insight.get("suggested_prompt") or insight.get("body") or insight.get("title")
        res = send_message(
            prompt,
            mode="background",
            routing_mode="economy",
            project_path=(insight.get("suggested_project") or None),
            db=db,
        )
        if not res.get("ok"):
            return res
        with_write_retry(lambda: (
            conn.execute("UPDATE proactive_insights SET status = 'acted', feedback = 'helpful', acted_at = ? WHERE id = ?", (now, insight_id)),
            conn.commit(),
        ))
        updated_row = conn.execute("SELECT * FROM proactive_insights WHERE id = ?", (insight_id,)).fetchone()
        return {"ok": True, "insight": _row_to_insight(updated_row), "companion": res}
    else:
        return {"ok": False, "error": f"不支持的操作: {act}"}

    updated_row = conn.execute("SELECT * FROM proactive_insights WHERE id = ?", (insight_id,)).fetchone()
    return {"ok": True, "insight": _row_to_insight(updated_row)}


def start_proactive_scheduler(stop_event: Optional[threading.Event] = None) -> Optional[threading.Thread]:
    """Starts a daemon thread for periodic incremental memory indexing and proactive reflection."""
    global _SCHEDULER_STARTED
    if os.environ.get("AGENTHUB_DISABLE_PROACTIVE") == "1":
        return None
    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return None
        _SCHEDULER_STARTED = True

    stop = stop_event or threading.Event()

    def _loop() -> None:
        # Short initial delay so HTTP server boots instantly with zero contention.
        if stop.wait(8.0):
            return
        last_index = 0.0
        last_reflect = 0.0
        import time as _t
        while not stop.is_set():
            now_m = _t.monotonic()
            try:
                cfg = get_companion_config()
                if cfg.get("memory_enabled", True) and (last_index == 0.0 or (now_m - last_index) >= 600.0):
                    index_all_memories(limit_per_agent=20)
                    last_index = now_m
                interval_sec = max(900.0, float(cfg.get("proactive_interval_min") or 180) * 60.0)
                if cfg.get("proactive_enabled", True) and (now_m - last_reflect) >= interval_sec:
                    generate_proactive_insights(manual=False, use_llm=True)
                    last_reflect = now_m
            except Exception as exc:
                _LOG.warning("proactive scheduler tick error: %s", exc)
            stop.wait(60.0)

    t = threading.Thread(target=_loop, name="agenthub-proactive", daemon=True)
    t.start()
    return t
