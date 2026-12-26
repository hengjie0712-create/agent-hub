"""Complete Git Worktree lifecycle: atomic create + rollback, diff, merge (abort on conflict), discard, prune."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .db import (
    create_worktree_record,
    get_run,
    get_worktree,
    list_worktrees,
    update_worktree,
    utc_now,
)
from .verifier import verify_target


def _git(repo_path: str, args: List[str], timeout: int = 15) -> Tuple[int, str, str]:
    proc = subprocess.run(
        ["git", "-C", repo_path] + args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _remove_worktree_and_branch(project_path: str, wt_path: str, branch_name: str) -> List[str]:
    notes: List[str] = []
    p = Path(wt_path)
    if p.exists() or os.path.islink(wt_path):
        rc, _, err = _git(project_path, ["worktree", "remove", "--force", wt_path], timeout=15)
        if rc != 0:
            try:
                shutil.rmtree(wt_path, ignore_errors=True)
                notes.append(f"fallback rmtree ({err or 'worktree remove failed'})")
            except Exception as exc:
                notes.append(f"rmtree error: {exc}")
    _git(project_path, ["worktree", "prune"], timeout=10)
    if branch_name:
        rc, _, err = _git(project_path, ["branch", "-D", branch_name], timeout=10)
        if rc != 0 and err and "not found" not in err.lower():
            notes.append(f"branch delete note: {err}")
    return notes


def create_run_worktrees(run_id: str, project_path: str, agents: List[str]) -> Dict[str, str]:
    """Creates isolated git worktrees for all agents; rolls back everything on any failure."""
    rp = str(Path(project_path).expanduser().resolve())
    rc, out, _ = _git(rp, ["rev-parse", "--is-inside-work-tree"], timeout=5)
    if rc != 0 or out != "true":
        raise ValueError("worktree 隔离模式要求目标项目是 Git 仓库")

    _, base_branch, _ = _git(rp, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=5)
    _, base_commit, _ = _git(rp, ["rev-parse", "HEAD"], timeout=5)
    wt_root = Path(rp) / ".agenthub-worktrees"
    wt_root.mkdir(parents=True, exist_ok=True)

    created_paths: Dict[str, str] = {}
    created_meta: List[Tuple[str, str, str]] = []  # (wt_id, wt_path, branch)

    try:
        for aid in agents:
            wt_path = wt_root / f"{run_id}-{aid}"
            branch = f"agenthub/{run_id}/{aid}"
            rc, out, err = _git(rp, ["worktree", "add", "-b", branch, str(wt_path)], timeout=20)
            if rc != 0:
                raise RuntimeError(f"为 {aid} 创建 worktree 失败：{err or out}")
            rec = create_worktree_record(
                run_id=run_id,
                agent_id=aid,
                project_path=rp,
                worktree_path=str(wt_path),
                branch_name=branch,
                base_branch=base_branch or "HEAD",
                base_commit=base_commit or "",
                status="active",
            )
            created_paths[aid] = str(wt_path)
            created_meta.append((rec["id"], str(wt_path), branch))
        return created_paths
    except Exception:
        # Atomic rollback of all previously created worktrees & branches in this run
        for wt_id, wt_path, branch in reversed(created_meta):
            _remove_worktree_and_branch(rp, wt_path, branch)
            update_worktree(wt_id, status="discarded", cleaned_at=utc_now())
        raise


def get_worktree_diff(wt_id: str, max_chars: int = 40000) -> Dict[str, Any]:
    rec = get_worktree(wt_id)
    if not rec:
        raise KeyError(f"未找到 worktree: {wt_id}")

    wt_path = rec["worktree_path"]
    exists = os.path.isdir(wt_path)
    if not exists:
        return {
            **rec,
            "exists": False,
            "files": [],
            "stat": rec.get("diff_stat") or "",
            "diff": "",
            "ahead_commits": 0,
        }

    base_ref = rec.get("base_commit") or rec.get("base_branch") or "HEAD"
    status_proc = subprocess.run(
        ["git", "-C", wt_path, "status", "--porcelain"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=6,
    )
    status_lines = [ln for ln in (status_proc.stdout or "").splitlines() if ln.strip()]
    status_out = "\n".join(status_lines)
    _, stat_committed, _ = _git(wt_path, ["diff", "--stat", f"{base_ref}..HEAD"], timeout=8)
    _, stat_working, _ = _git(wt_path, ["diff", "--stat"], timeout=8)
    _, ahead_raw, _ = _git(wt_path, ["rev-list", "--count", f"{base_ref}..HEAD"], timeout=5)
    try:
        ahead_commits = int(ahead_raw or 0)
    except ValueError:
        ahead_commits = 0

    _, diff_committed, _ = _git(wt_path, ["diff", f"{base_ref}..HEAD"], timeout=10)
    _, diff_staged, _ = _git(wt_path, ["diff", "--cached"], timeout=10)
    _, diff_unstaged, _ = _git(wt_path, ["diff"], timeout=10)

    files: List[str] = []
    for ln in status_lines:
        path_part = ln[3:].strip() if len(ln) > 3 else ln.strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part and path_part not in files:
            files.append(path_part)
    _, committed_files, _ = _git(wt_path, ["diff", "--name-only", f"{base_ref}..HEAD"], timeout=6)
    for fn in committed_files.splitlines():
        s = fn.strip()
        if s and s not in files:
            files.append(s)

    diff_parts: List[str] = []
    if diff_committed:
        diff_parts.append(diff_committed)
    if diff_staged:
        diff_parts.append(diff_staged)
    if diff_unstaged:
        diff_parts.append(diff_unstaged)
    full_diff = "\n\n".join(diff_parts)
    if len(full_diff) > max_chars:
        full_diff = full_diff[:max_chars] + f"\n…（原长 {len(full_diff)} 字符，已截断）"

    stat_parts = [p for p in (stat_committed, stat_working) if p]
    stat_text = "\n".join(stat_parts)
    if status_out and not stat_text:
        stat_text = status_out
    if stat_text:
        update_worktree(wt_id, diff_stat=stat_text[:4000])

    return {
        **rec,
        "exists": True,
        "files": files,
        "stat": stat_text,
        "diff": full_diff,
        "ahead_commits": ahead_commits,
    }


def verify_worktree(
    wt_id: str,
    *,
    verify_cmd: Optional[str] = None,
    verify_agent: Optional[str] = None,
    goal_prompt: str = "",
    timeout_sec: int = 180,
) -> Dict[str, Any]:
    """Runs independent acceptance gates inside a worktree and persists verdict to SQLite."""
    rec = get_worktree(wt_id)
    if not rec:
        return {"ok": False, "error": f"未找到 worktree: {wt_id}"}
    wt_path = rec["worktree_path"]
    if not os.path.isdir(wt_path):
        return {"ok": False, "error": f"工作树目录不存在: {wt_path}"}

    run = get_run(rec["run_id"])
    eff_cmd = (verify_cmd if verify_cmd is not None else (run.get("verify_cmd") if run else "")) or ""
    eff_agent = (verify_agent or "").strip().lower() or None
    if not eff_cmd.strip() and not eff_agent:
        return {"ok": False, "error": "请提供验收命令 verify_cmd 或独立复核 Agent verify_agent"}

    res = verify_target(
        target_dir=wt_path,
        verify_cmd=eff_cmd or None,
        verify_agent=eff_agent,
        writer_agent=rec["agent_id"],
        goal_prompt=goal_prompt or (run.get("prompt") if run else "") or "",
        base_commit=rec.get("base_commit") or "",
        timeout_sec=timeout_sec,
    )
    updated = update_worktree(
        wt_id,
        verification_status=res["status"],
        verification_json=json.dumps(res, ensure_ascii=False),
    )
    return {
        "ok": res["status"] == "passed",
        "verification": res,
        "worktree": updated,
    }


def merge_worktree(
    wt_id: str,
    *,
    strategy: str = "merge",
    commit_message: Optional[str] = None,
    cleanup: bool = True,
    verify_cmd: Optional[str] = None,
    verify_agent: Optional[str] = None,
    require_verified: bool = False,
) -> Dict[str, Any]:
    """Commits dirty worktree edits, runs optional acceptance gate, merges into main repo, aborts cleanly on conflict."""
    rec = get_worktree(wt_id)
    if not rec:
        return {"ok": False, "conflict": False, "error": f"未找到 worktree: {wt_id}"}
    if rec["status"] == "merged":
        return {"ok": False, "conflict": False, "error": "该 worktree 已合并"}
    if rec["status"] == "discarded":
        return {"ok": False, "conflict": False, "error": "该 worktree 已丢弃"}

    proj = rec["project_path"]
    wt_path = rec["worktree_path"]
    branch = rec["branch_name"]
    if not os.path.isdir(wt_path):
        return {"ok": False, "conflict": False, "error": f"工作树目录不存在: {wt_path}"}

    if (verify_cmd and verify_cmd.strip()) or (verify_agent and verify_agent.strip()):
        vres = verify_worktree(wt_id, verify_cmd=verify_cmd, verify_agent=verify_agent)
        if not vres.get("ok"):
            return {
                "ok": False,
                "conflict": False,
                "verification_failed": True,
                "error": "独立验收未通过，已阻止合并到主分支",
                "verification": vres.get("verification"),
                "worktree": vres.get("worktree"),
            }
    elif require_verified and rec.get("verification_status") != "passed":
        return {
            "ok": False,
            "conflict": False,
            "verification_failed": True,
            "error": "合并门禁：该 worktree 尚未通过独立验收，请先运行验收",
            "worktree": rec,
        }

    # Ensure main repository working tree is clean before merging
    _, main_status, _ = _git(proj, ["status", "--porcelain", "--untracked-files=no"], timeout=6)
    if main_status:
        return {
            "ok": False,
            "conflict": False,
            "error": "主仓库存在未提交改动，请先提交或暂存后再合并",
        }

    # Commit any uncommitted changes inside the agent's worktree
    _, wt_status, _ = _git(wt_path, ["status", "--porcelain"], timeout=6)
    if wt_status:
        _git(wt_path, ["add", "-A"], timeout=15)
        msg = (commit_message or f"agenthub: {rec['agent_id']} changes ({rec['run_id']})").strip()
        rc, out, err = _git(wt_path, ["commit", "-m", msg], timeout=15)
        if rc != 0:
            return {"ok": False, "conflict": False, "error": f"提交 worktree 改动失败：{err or out}"}

    norm_strategy = "squash" if strategy == "squash" else "merge"
    if norm_strategy == "squash":
        rc, out, err = _git(proj, ["merge", "--squash", branch], timeout=20)
        if rc != 0:
            _git(proj, ["merge", "--abort"], timeout=10)
            _git(proj, ["reset", "--merge"], timeout=10)
            return {
                "ok": False,
                "conflict": True,
                "error": f"Squash 合并冲突已自动中止：{err or out}",
            }
        _, staged, _ = _git(proj, ["diff", "--cached", "--name-only"], timeout=6)
        if staged:
            msg = (commit_message or f"agenthub squash: {rec['agent_id']} ({rec['run_id']})").strip()
            crc, cout, cerr = _git(proj, ["commit", "-m", msg], timeout=15)
            if crc != 0:
                return {"ok": False, "conflict": False, "error": f"Squash 提交失败：{cerr or cout}"}
    else:
        msg = (commit_message or f"Merge {branch} from Agent Hub").strip()
        rc, out, err = _git(proj, ["merge", "--no-ff", "-m", msg, branch], timeout=20)
        if rc != 0:
            _git(proj, ["merge", "--abort"], timeout=10)
            return {
                "ok": False,
                "conflict": True,
                "error": f"合并冲突已自动中止：{err or out}",
            }

    cleanup_notes: List[str] = []
    now = utc_now()
    if cleanup:
        cleanup_notes = _remove_worktree_and_branch(proj, wt_path, branch)
    updated = update_worktree(
        wt_id,
        status="merged",
        merged_at=now,
        cleaned_at=(now if cleanup else None),
    )
    return {
        "ok": True,
        "conflict": False,
        "strategy": norm_strategy,
        "cleaned": cleanup,
        "notes": cleanup_notes,
        "worktree": updated,
    }


def discard_worktree(wt_id: str) -> Dict[str, Any]:
    """Removes worktree directory + branch and marks DB record discarded."""
    rec = get_worktree(wt_id)
    if not rec:
        return {"ok": False, "error": f"未找到 worktree: {wt_id}"}
    notes = _remove_worktree_and_branch(rec["project_path"], rec["worktree_path"], rec["branch_name"])
    updated = update_worktree(wt_id, status="discarded", cleaned_at=utc_now())
    return {"ok": True, "notes": notes, "worktree": updated}


def prune_worktrees(project_path: Optional[str] = None, dry_run: bool = False) -> Dict[str, Any]:
    """Cleans up stale/completed/orphaned worktree records and disk folders."""
    norm_proj = str(Path(project_path).expanduser().resolve()) if project_path else None
    records = list_worktrees(project_path=norm_proj, limit=500)
    pruned: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    known_paths = set()

    for rec in records:
        wt_path = rec["worktree_path"]
        known_paths.add(str(Path(wt_path).resolve()) if os.path.exists(wt_path) else wt_path)
        run = get_run(rec["run_id"])
        run_active = bool(run and run.get("status") in ("queued", "running"))
        exists = os.path.exists(wt_path)

        should_prune = (
            rec["status"] in ("merged", "discarded")
            or (not exists and rec["status"] == "active")
            or (not run_active and rec["status"] == "active" and run is not None and run.get("status") in ("failed", "cancelled"))
        )
        if not should_prune:
            skipped.append({"id": rec["id"], "worktree_path": wt_path, "reason": "run_active" if run_active else rec["status"]})
            continue

        if not dry_run:
            _remove_worktree_and_branch(rec["project_path"], wt_path, rec["branch_name"])
            update_worktree(rec["id"], status="pruned" if rec["status"] == "active" else rec["status"], cleaned_at=utc_now())
        pruned.append({"id": rec["id"], "worktree_path": wt_path, "branch_name": rec["branch_name"], "source": "db"})

    # Check orphaned directories on disk under project_path/.agenthub-worktrees
    if norm_proj:
        wt_root = Path(norm_proj) / ".agenthub-worktrees"
        if wt_root.is_dir():
            for child in sorted(wt_root.iterdir()):
                if not child.is_dir():
                    continue
                resolved = str(child.resolve())
                if resolved in known_paths:
                    continue
                if not dry_run:
                    _remove_worktree_and_branch(norm_proj, resolved, "")
                pruned.append({"id": None, "worktree_path": resolved, "branch_name": "", "source": "orphan_disk"})

    return {"ok": True, "dry_run": bool(dry_run), "pruned": pruned, "skipped": skipped}
