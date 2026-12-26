"""Adaptive timeout policy engine and lightweight process-tree liveness probe."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

SILENT_THINKING_AGENTS = {"codex", "qoder", "zcode", "antigravity"}
STREAMING_AGENTS = {"workbuddy", "minimax", "claude"}

EFFORT_MULTIPLIER: Dict[str, float] = {
    "disabled": 0.85,
    "minimal": 0.85,
    "low": 0.85,
    "": 1.0,
    "default": 1.0,
    "medium": 1.0,
    "high": 1.45,
    "xhigh": 1.85,
    "max": 1.85,
    "ultra": 1.85,
    "persistent": 1.85,
}

PARTIAL_MIN_CHARS = 500
_TIER_CN = {
    "quick": "轻量",
    "standard": "常规",
    "complex": "复杂",
    "heavy": "重型",
    "long": "长程",
}
_PROFILE_CN = {
    "streaming": "流式型",
    "silent_thinking": "静默思考型",
}
_PRESET_CN = {
    "auto": "自适应",
    "fast": "快速",
    "relaxed": "深度宽松",
}


@dataclass
class TimeoutPolicy:
    tier: str
    preset: str
    stream_profile: str
    complexity_score: int
    effort: str
    first_byte_timeout_sec: int
    idle_timeout_sec: int
    soft_wall_timeout_sec: int
    hard_wall_timeout_sec: int
    extend_step_sec: int
    active_window_sec: int
    max_readonly_turns: Optional[int]
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tier": self.tier,
            "preset": self.preset,
            "stream_profile": self.stream_profile,
            "complexity_score": self.complexity_score,
            "effort": self.effort,
            "first_byte_timeout_sec": self.first_byte_timeout_sec,
            "idle_timeout_sec": self.idle_timeout_sec,
            "soft_wall_timeout_sec": self.soft_wall_timeout_sec,
            "hard_wall_timeout_sec": self.hard_wall_timeout_sec,
            "extend_step_sec": self.extend_step_sec,
            "active_window_sec": self.active_window_sec,
            "max_readonly_turns": self.max_readonly_turns,
            "summary": self.summary,
        }


def compute_timeout_policy(
    agent_id: str,
    *,
    effort: str = "",
    kind: str = "delegate",
    mode: str = "readonly",
    allow_read_tools: bool = False,
    prompt_chars: int = 0,
    files_count: int = 0,
    has_git_diff: bool = False,
    execution_profile: str = "standard",
    timeout_preset: str = "auto",
    explicit_idle_sec: Optional[int] = None,
    explicit_max_sec: Optional[int] = None,
) -> TimeoutPolicy:
    """Computes adaptive first-byte, idle, soft-wall, hard-wall timeouts and readonly step caps."""
    aid = str(agent_id or "").strip().lower()
    eff_low = str(effort or "").strip().lower()
    preset = timeout_preset if timeout_preset in ("auto", "fast", "relaxed") else "auto"
    stream_profile = "streaming" if aid in STREAMING_AGENTS else "silent_thinking"

    if execution_profile in ("long", "loop"):
        soft = max(60, min(int(explicit_max_sec if explicit_max_sec is not None else 7200), 43200))
        hard = min(43200, max(soft, int(soft * 1.25)))
        idle = max(30, min(int(explicit_idle_sec if explicit_idle_sec is not None else 600), hard, 3600))
        first_byte = min(hard, max(idle, 600))
        extend_step = min(600, max(120, int(soft * 0.1)))
        summary = f"长程({eff_low or 'default'}/{_PROFILE_CN[stream_profile]}) · 空闲{idle}s · 软限{soft}s/硬顶{hard}s"
        return TimeoutPolicy(
            tier="long",
            preset=preset,
            stream_profile=stream_profile,
            complexity_score=100,
            effort=eff_low,
            first_byte_timeout_sec=first_byte,
            idle_timeout_sec=idle,
            soft_wall_timeout_sec=soft,
            hard_wall_timeout_sec=hard,
            extend_step_sec=extend_step,
            active_window_sec=120,
            max_readonly_turns=None,
            summary=summary,
        )

    # Task complexity scoring
    if mode in ("worktree", "write"):
        score = 45
    elif kind == "review":
        score = 25
    elif kind == "roundtable":
        score = 20
    else:
        score = 15

    if allow_read_tools:
        score += 20
    if prompt_chars >= 12000:
        score += 20
    elif prompt_chars >= 4000:
        score += 12
    elif prompt_chars >= 1500:
        score += 6
    score += min(20, max(0, int(files_count)) * 5)
    if has_git_diff:
        score += 12

    if score < 25:
        tier, fb, idle, soft, hard, turns = "quick", 90.0, 75.0, 240.0, 480.0, 12
    elif score < 50:
        tier, fb, idle, soft, hard, turns = "standard", 130.0, 100.0, 360.0, 720.0, 18
    elif score < 75:
        tier, fb, idle, soft, hard, turns = "complex", 180.0, 135.0, 480.0, 960.0, 24
    else:
        tier, fb, idle, soft, hard, turns = "heavy", 240.0, 180.0, 600.0, 1200.0, 32

    eff_mult = EFFORT_MULTIPLIER.get(eff_low, 1.0)
    fb *= eff_mult
    idle *= eff_mult
    soft *= eff_mult
    hard *= eff_mult

    if stream_profile == "silent_thinking":
        fb *= 2.0
        idle *= 1.5
        soft *= 1.15
        hard *= 1.15

    if preset == "fast":
        fb *= 0.65
        idle *= 0.65
        soft *= 0.65
        hard *= 0.65
        turns = max(10, turns - 4)
    elif preset == "relaxed":
        fb *= 1.55
        idle *= 1.55
        soft *= 1.55
        hard *= 1.55
        turns = min(40, turns + 8)

    fb_i = int(max(45, min(round(fb), 720)))
    idle_i = int(max(35, min(round(idle), 540)))
    soft_i = int(max(120, min(round(soft), 1500)))
    hard_i = int(max(max(soft_i, 240), min(round(hard), 2400)))

    if explicit_max_sec is not None:
        exp_max = max(15, int(explicit_max_sec))
        soft_i = exp_max
        if exp_max <= 60:
            hard_i = exp_max
        else:
            hard_i = min(2400, max(soft_i, int(round(soft_i * 1.5))))

    if explicit_idle_sec is not None:
        exp_idle = max(10, min(int(explicit_idle_sec), hard_i))
        idle_i = exp_idle
        if exp_idle <= 45:
            fb_i = exp_idle
        else:
            fb_i = min(hard_i, max(exp_idle, fb_i))

    # Guarantee sane ordering
    fb_i = min(fb_i, hard_i)
    idle_i = min(idle_i, hard_i)
    extend_step = max(30, min(180, int(round(soft_i * 0.25)))) if hard_i > soft_i else 0
    active_window = max(25, min(90, int(round(idle_i * 0.6))))

    eff_lbl = eff_low or "default"
    preset_tag = f"/{_PRESET_CN[preset]}" if preset != "auto" else ""
    summary = f"{_TIER_CN[tier]}({eff_lbl}/{_PROFILE_CN[stream_profile]}{preset_tag}) · 首字{fb_i}s · 空闲{idle_i}s · 软限{soft_i}s/硬顶{hard_i}s"

    return TimeoutPolicy(
        tier=tier,
        preset=preset,
        stream_profile=stream_profile,
        complexity_score=score,
        effort=eff_low,
        first_byte_timeout_sec=fb_i,
        idle_timeout_sec=idle_i,
        soft_wall_timeout_sec=soft_i,
        hard_wall_timeout_sec=hard_i,
        extend_step_sec=extend_step,
        active_window_sec=active_window,
        max_readonly_turns=turns if mode == "readonly" else None,
        summary=summary,
    )


def parse_ps_cputime(raw: str) -> float:
    """Parses macOS/POSIX `ps` cputime strings: MM:SS.cc, HH:MM:SS, D-HH:MM:SS."""
    s = str(raw or "").strip()
    if not s:
        return 0.0
    days = 0
    if "-" in s:
        d_part, s = s.split("-", 1)
        try:
            days = int(d_part)
        except ValueError:
            days = 0
    parts = s.split(":")
    try:
        if len(parts) == 2:
            mins, secs = int(parts[0]), float(parts[1])
            return days * 86400.0 + mins * 60.0 + secs
        if len(parts) == 3:
            hrs, mins, secs = int(parts[0]), int(parts[1]), float(parts[2])
            return days * 86400.0 + hrs * 3600.0 + mins * 60.0 + secs
        return float(s)
    except ValueError:
        return 0.0


def sample_process_group(root_pid: int) -> Dict[str, Any]:
    """Samples live process tree/group CPU time and child count via `ps` (zero external deps)."""
    try:
        pid_int = int(root_pid)
    except (TypeError, ValueError):
        return {"alive": False, "proc_count": 0, "child_count": 0, "total_cpu_sec": 0.0}
    if pid_int <= 0:
        return {"alive": False, "proc_count": 0, "child_count": 0, "total_cpu_sec": 0.0}

    try:
        proc = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,pgid=,stat=,time="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=1.5,
        )
        if proc.returncode != 0:
            return {"alive": False, "proc_count": 0, "child_count": 0, "total_cpu_sec": 0.0}
    except Exception:
        return {"alive": False, "proc_count": 0, "child_count": 0, "total_cpu_sec": 0.0}

    rows: List[Dict[str, Any]] = []
    by_pid: Dict[int, Dict[str, Any]] = {}
    children_map: Dict[int, List[int]] = {}
    for line in (proc.stdout or "").splitlines():
        cols = line.split()
        if len(cols) < 5:
            continue
        try:
            p = int(cols[0])
            pp = int(cols[1])
            pg = int(cols[2])
        except ValueError:
            continue
        stat = cols[3]
        if "Z" in stat.upper():
            continue
        cpu = parse_ps_cputime(cols[4])
        item = {"pid": p, "ppid": pp, "pgid": pg, "stat": stat, "cpu": cpu}
        rows.append(item)
        by_pid[p] = item
        children_map.setdefault(pp, []).append(p)

    root_info = by_pid.get(pid_int)
    if root_info is None:
        return {"alive": False, "proc_count": 0, "child_count": 0, "total_cpu_sec": 0.0}

    target_pgid = root_info["pgid"]
    tree_pids: Set[int] = {pid_int}
    stack = [pid_int]
    while stack:
        cur = stack.pop()
        for ch in children_map.get(cur, []):
            if ch not in tree_pids:
                tree_pids.add(ch)
                stack.append(ch)

    matched = [r for r in rows if r["pid"] in tree_pids or (target_pgid > 0 and r["pgid"] == target_pgid)]
    total_cpu = sum(float(r["cpu"]) for r in matched)
    child_count = max(0, len(matched) - 1)
    return {
        "alive": True,
        "proc_count": len(matched),
        "child_count": child_count,
        "total_cpu_sec": round(total_cpu, 3),
    }


class ProcessLivenessTracker:
    """Rate-limited liveness checker telling silence timeouts apart from genuine deep work."""

    def __init__(self, min_interval_sec: float = 15.0, cpu_delta_threshold: float = 0.15) -> None:
        self.min_interval_sec = max(1.0, float(min_interval_sec))
        self.cpu_delta_threshold = max(0.01, float(cpu_delta_threshold))
        self._last_probe_at = 0.0
        self._last_cpu_sec: Optional[float] = None
        self._last_result: Dict[str, Any] = {
            "alive": True,
            "active": False,
            "child_count": 0,
            "cpu_delta": 0.0,
            "total_cpu_sec": 0.0,
        }

    def check(self, root_pid: int, *, force: bool = False) -> Dict[str, Any]:
        now = time.monotonic()
        if not force and self._last_probe_at > 0 and (now - self._last_probe_at) < self.min_interval_sec:
            return dict(self._last_result)

        snap = sample_process_group(root_pid)
        self._last_probe_at = now
        if not snap["alive"]:
            self._last_result = {
                "alive": False,
                "active": False,
                "child_count": 0,
                "cpu_delta": 0.0,
                "total_cpu_sec": 0.0,
            }
            return dict(self._last_result)

        cur_cpu = float(snap["total_cpu_sec"])
        cpu_delta = 0.0 if self._last_cpu_sec is None else max(0.0, cur_cpu - self._last_cpu_sec)
        self._last_cpu_sec = cur_cpu
        active = bool(snap["child_count"] > 0 or cpu_delta >= self.cpu_delta_threshold)
        self._last_result = {
            "alive": True,
            "active": active,
            "child_count": int(snap["child_count"]),
            "cpu_delta": round(cpu_delta, 3),
            "total_cpu_sec": cur_cpu,
        }
        return dict(self._last_result)
