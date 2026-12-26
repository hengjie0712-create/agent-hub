#!/usr/bin/env python3
"""Verification suite for Agent Hub v0.6: providers, pricing/pace, worktree lifecycle, /v1/limits, modular UI, MCP, and Python 3.9 compat."""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _isolated_data_dir(tmp: str) -> dict:
    env = dict(os.environ)
    env["AGENTHUB_DATA_DIR"] = tmp
    env["PYTHONPATH"] = str(ROOT)
    return env


def test_python39_ast_compat() -> None:
    targets = (
        sorted((ROOT / "hub").glob("*.py"))
        + sorted((ROOT / "scripts").glob("*.py"))
        + sorted((ROOT / "tests" / "e2e").glob("*.py"))
    )
    for p in targets:
        src = p.read_text(encoding="utf-8")
        ast.parse(src, filename=str(p), feature_version=(3, 9))
    print(f"✓ Python 3.9 AST compatibility passed ({len(targets)} files)")


def test_db_dormant_migration_and_reconcile() -> None:
    from hub import get_agent_order
    from hub.db import (
        active_step_counts,
        clear_cooldown,
        create_run,
        create_step,
        create_worktree_record,
        get_run,
        get_worktree,
        init_db,
        list_budgets,
        list_runs,
        list_worktrees,
        reconcile_stale_runs,
        set_cooldown,
        update_budget,
        update_run,
        update_step,
        update_worktree,
    )

    with tempfile.TemporaryDirectory(prefix="agenthub_db_") as tmp:
        db = Path(tmp) / "hub.db"
        init_db(db)

        conn = sqlite3.connect(str(db))
        step_cols = {r[1] for r in conn.execute("PRAGMA table_info(run_steps)").fetchall()}
        run_cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
        budget_cols = {r[1] for r in conn.execute("PRAGMA table_info(budgets)").fetchall()}
        wt_cols = {r[1] for r in conn.execute("PRAGMA table_info(worktrees)").fetchall()}
        conn.close()
        assert "last_activity_at" in step_cols
        assert "owner_pid" in run_cols
        assert "dormant" in budget_cols and "quota_preset" in budget_cols
        assert {"id", "run_id", "branch_name", "status"}.issubset(wt_cols)

        budgets = list_budgets(db)
        assert set(get_agent_order()).issubset(set(budgets.keys())), f"missing agents: {budgets.keys()}"
        assert bool(budgets["qoder"]["dormant"]) is True
        assert bool(budgets["claude"]["dormant"]) is False
        assert {"gemini", "aider", "opencode"}.issubset(set(budgets.keys()))

        b = update_budget("zcode", default_model="GLM-5.3$high", role_hint="审查", quota_preset="max-60e", db=db)
        assert b["default_model"] == "GLM-5.3$high" and b["quota_preset"] == "max-60e"
        b2 = update_budget("qoder", dormant=False, db=db)
        assert bool(b2["dormant"]) is False

        set_cooldown("codex", "2099-01-01T00:00:00Z", "test", db=db)
        assert list_budgets(db)["codex"]["cooldown_until"] == "2099-01-01T00:00:00Z"
        clear_cooldown("codex", db=db)
        assert list_budgets(db)["codex"]["cooldown_until"] is None

        r = create_run(kind="delegate", title="Active", prompt="P", agents=["zcode", "workbuddy"], owner_pid=os.getpid(), db=db)
        s1 = create_step(run_id=r["id"], round_num=1, round_label="R1", agent_id="zcode", db=db)
        s2 = create_step(run_id=r["id"], round_num=1, round_label="R1", agent_id="workbuddy", db=db)
        update_step(s1["id"], status="running", last_activity_at="2026-12-23T00:00:00Z", db=db)
        update_step(s2["id"], status="succeeded", output_text="ok", duration_ms=100, db=db)
        assert active_step_counts(db=db).get("zcode", 0) == 1

        wt = create_worktree_record(
            run_id=r["id"], agent_id="zcode", project_path="/tmp/p",
            worktree_path="/tmp/p/.agenthub-worktrees/1", branch_name="agenthub/1/zcode", db=db,
        )
        assert get_worktree(wt["id"], db=db)["status"] == "active"
        update_worktree(wt["id"], status="merged", db=db)
        assert list_worktrees(run_id=r["id"], db=db)[0]["status"] == "merged"

        rows = list_runs(limit=10, db=db)
        assert rows and rows[0]["step_summary"]["total"] == 2 and rows[0]["step_summary"]["succeeded"] == 1

        dead = create_run(kind="delegate", title="Dead", prompt="P", agents=["zcode"], owner_pid=999999, db=db)
        ds = create_step(run_id=dead["id"], round_num=1, round_label="R1", agent_id="zcode", db=db)
        update_run(dead["id"], status="running", db=db)
        update_step(ds["id"], status="running", db=db)
        reconcile_stale_runs(db=db)
        assert get_run(dead["id"], db=db)["status"] == "failed"
        assert get_run(r["id"], db=db)["status"] != "failed"

        # Legacy migration (missing dormant & quota_preset)
        legacy_db = Path(tmp) / "legacy.db"
        lconn = sqlite3.connect(str(legacy_db))
        lconn.execute(
            """CREATE TABLE budgets (
                agent_id TEXT PRIMARY KEY,
                daily_token_limit INTEGER,
                weekly_token_limit INTEGER,
                monthly_credit_limit REAL,
                default_model TEXT NOT NULL DEFAULT '',
                role_hint TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                cooldown_until TEXT,
                cooldown_reason TEXT,
                updated_at TEXT NOT NULL DEFAULT ''
            )"""
        )
        lconn.execute("INSERT INTO budgets (agent_id) VALUES ('qoder')")
        lconn.execute("INSERT INTO budgets (agent_id) VALUES ('zcode')")
        lconn.commit()
        lconn.close()
        init_db(legacy_db)
        lbudgets = list_budgets(legacy_db)
        assert bool(lbudgets["qoder"]["dormant"]) is True
        assert bool(lbudgets["zcode"]["dormant"]) is False
    print("✓ DB v0.6 migration (10 providers, worktrees table, qoder default dormant) and reconcile passed")


def test_declarative_providers_and_dropin() -> None:
    from hub import get_agent_order, providers, reload_registry
    from hub.adapters import build_command

    reg = providers.load_registry(force=True)
    expected_builtin = {"antigravity", "zcode", "workbuddy", "minimax", "codex", "claude", "qoder"}
    expected_eco = {"gemini", "aider", "opencode"}
    assert expected_builtin.issubset(set(reg.keys())), reg.keys()
    assert expected_eco.issubset(set(reg.keys())), reg.keys()
    for pid, m in reg.items():
        errs = providers.validate_manifest(m)
        assert not errs, f"{pid} invalid: {errs}"

    # Verify declarative usage parsing against synthetic golden fixtures
    fix_dir = ROOT / "tests/fixtures/providers"
    exp = json.loads((fix_dir / "expected.json").read_text(encoding="utf-8"))
    for pid in ("gemini", "aider", "opencode"):
        u = providers.collect_declarative_usage(reg[pid], home=fix_dir)
        all_b = u["all"]
        e = exp[pid]
        for k in ("calls", "input", "cached", "cacheWrite", "output", "reasoning", "total"):
            assert all_b[k] == e[k], f"{pid}.{k}: got {all_b[k]}, expected {e[k]}"
        if "costUSD" in e:
            assert abs(all_b["costUSD"] - e["costUSD"]) < 1e-6, f"{pid}.costUSD: {all_b['costUSD']}"

    # Verify declarative command builder for ecosystem providers
    for pid, must_contain in (
        ("gemini", ["-p", "hello", "-m", "gemini-2.5-pro"]),
        ("aider", ["--message", "hello", "--chat-mode", "ask", "--model", "sonnet"]),
        ("opencode", ["run", "--format", "json", "hello", "-m", "openai/gpt-4o"]),
    ):
        model = must_contain[-1]
        with patch("hub.adapters.locate_cli", return_value=([f"/usr/local/bin/{pid}"], {}, "1.0")):
            argv, _, _ = build_command(pid, "hello", cwd="/tmp", mode="readonly", model=model)
            for tok in must_contain:
                assert tok in argv, f"{pid} argv missing {tok}: {argv}"

    # Verify zero-code user drop-in provider loading
    with tempfile.TemporaryDirectory(prefix="agenthub_dropin_") as tmp:
        udir = Path(tmp) / "providers"
        udir.mkdir(parents=True)
        tpl = providers.scaffold_manifest("custom_bot", name="Custom Bot", binary="cbot")
        (udir / "custom_bot.json").write_text(json.dumps(tpl), encoding="utf-8")
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp}):
            reload_registry()
            assert "custom_bot" in get_agent_order(force=True)
            with patch("hub.adapters.locate_cli", return_value=(["/usr/local/bin/cbot"], {}, "0.1")):
                argv, _, _ = build_command("custom_bot", "hi", cwd="/tmp", mode="readonly", model="m1")
                assert "hi" in argv and "--model" in argv and "m1" in argv
        reload_registry()
    print("✓ Declarative provider registry (10 manifests, golden usage, cmd builder, drop-in plugin) passed")


def test_pricing_and_pace_telemetry() -> None:
    from hub.pricing import compute_agent_pace, estimate_usage_cost

    usage = {
        "today": {"input": 1_000_000, "cached": 1_000_000, "cacheWrite": 0, "output": 200_000, "total": 2_200_000},
        "week": {"input": 3_000_000, "cached": 2_000_000, "cacheWrite": 0, "output": 500_000, "total": 5_500_000},
        "month": {"input": 3_000_000, "cached": 2_000_000, "cacheWrite": 0, "output": 500_000, "total": 5_500_000},
        "all": {"input": 3_000_000, "cached": 2_000_000, "cacheWrite": 0, "output": 500_000, "total": 5_500_000},
    }
    cost = estimate_usage_cost("claude", usage, "claude-sonnet-4-6$high")
    # today = 1M*$3 + 1M*$0.3 + 0.2M*$15 = $6.30
    assert abs(cost["todayUSD"] - 6.30) < 1e-4, cost
    assert cost["isEstimated"] is True and cost["currency"] == "USD" and "非厂商官方账单" in cost["disclaimer"]

    quota_plan = {"source": "estimated", "used": 2_000_000_000, "limit": 2_800_000_000, "unit": "tokens", "period": "week"}
    usage_hot = {"today": {"total": 500_000_000}, "week": {"total": 2_000_000_000}}
    pace_plan = compute_agent_pace("zcode", quota_plan, usage_hot, [])
    assert pace_plan["kind"] == "plan_budget" and pace_plan["etaHours"] is not None and "触顶" in pace_plan["etaText"], pace_plan

    now = datetime.now(timezone.utc)
    reset_iso = (now + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    pace_off = compute_agent_pace(
        "codex",
        {"source": "official"},
        {},
        [{"label": "5 小时额度", "usedPercent": 60.0, "resetsAt": reset_iso}],
        now=now,
    )
    assert pace_off["kind"] == "official_window" and pace_off["paceMultiplier"] == 1.0 and "重置" in pace_off["etaText"], pace_off
    print("✓ Cost estimation (USD) and burn-rate / exhaustion pace telemetry passed")


def test_worktree_lifecycle() -> None:
    from hub.db import create_run, init_db, list_worktrees
    from hub.worktree import create_run_worktrees, discard_worktree, get_worktree_diff, merge_worktree, prune_worktrees

    def git(cwd: str, *args: str) -> str:
        proc = subprocess.run(["git", "-C", cwd, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        return proc.stdout.strip()

    with tempfile.TemporaryDirectory(prefix="agenthub_wt_") as tmp:
        data = Path(tmp) / "data"
        repo = Path(tmp) / "repo"
        repo.mkdir()
        git(str(repo), "init", "-b", "main")
        git(str(repo), "config", "user.email", "test@agenthub.local")
        git(str(repo), "config", "user.name", "Test")
        (repo / "app.txt").write_text("hello\n", encoding="utf-8")
        git(str(repo), "add", ".")
        git(str(repo), "commit", "-m", "init")

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data)}):
            init_db(data / "hub.db")

            # 1. Atomic rollback on partial failure (duplicate agent id fails 2nd worktree)
            r_fail = create_run(kind="dispatch", title="Rollback", prompt="P", agents=["zcode", "zcode"], mode="worktree", project_path=str(repo))
            try:
                create_run_worktrees(r_fail["id"], str(repo), ["zcode", "zcode"])
                raise AssertionError("expected duplicate worktree creation to fail")
            except RuntimeError:
                pass
            assert not (repo / ".agenthub-worktrees" / f"{r_fail['id']}-zcode").exists(), "rollback failed to remove dir"

            # 2. Full happy path: create -> edit -> diff -> squash merge + cleanup
            r_ok = create_run(kind="dispatch", title="Merge", prompt="P", agents=["zcode"], mode="worktree", project_path=str(repo))
            wt_map = create_run_worktrees(r_ok["id"], str(repo), ["zcode"])
            wt_dir = Path(wt_map["zcode"])
            (wt_dir / "app.txt").write_text("hello\nworld\n", encoding="utf-8")
            wt_rec = list_worktrees(run_id=r_ok["id"])[0]
            diff = get_worktree_diff(wt_rec["id"])
            assert "+world" in diff["diff"] and "app.txt" in diff["files"]
            mres = merge_worktree(wt_rec["id"], strategy="squash", cleanup=True)
            assert mres["ok"] is True and not wt_dir.exists()
            assert "world" in (repo / "app.txt").read_text(encoding="utf-8")

            # 3. Conflict auto-abort
            r_cf = create_run(kind="dispatch", title="Conflict", prompt="P", agents=["codex"], mode="worktree", project_path=str(repo))
            cf_map = create_run_worktrees(r_cf["id"], str(repo), ["codex"])
            cf_dir = Path(cf_map["codex"])
            (cf_dir / "app.txt").write_text("conflict-branch\n", encoding="utf-8")
            (repo / "app.txt").write_text("conflict-main\n", encoding="utf-8")
            git(str(repo), "add", "app.txt")
            git(str(repo), "commit", "-m", "main diverge")
            cf_rec = list_worktrees(run_id=r_cf["id"])[0]
            cres = merge_worktree(cf_rec["id"], strategy="merge", cleanup=True)
            assert cres["ok"] is False and cres["conflict"] is True
            assert not (repo / ".git" / "MERGE_HEAD").exists(), "merge must abort cleanly"

            # 4. Discard + prune orphan disk folder
            dres = discard_worktree(cf_rec["id"])
            assert dres["ok"] is True and not cf_dir.exists()
            orphan = repo / ".agenthub-worktrees" / "orphan-dir"
            orphan.mkdir(parents=True, exist_ok=True)
            pres = prune_worktrees(project_path=str(repo), dry_run=False)
            assert any(p["source"] == "orphan_disk" for p in pres["pruned"]) and not orphan.exists()
    print("✓ Git Worktree lifecycle (rollback, diff, squash merge, conflict abort, discard, prune) passed")


def test_claude_adapter_and_probe_cache() -> None:
    from hub import AGENT_META
    from hub.adapters import build_command, extract_stream_text, get_model_catalog, normalize_model_spec, probe_all_clis

    assert "claude" in AGENT_META
    assert normalize_model_spec("zcode", "glm5.3 high") == "GLM-5.3$high"
    assert normalize_model_spec("claude", "claude-sonnet-4-6", effort="high") == "claude-sonnet-4-6$high"

    cat = get_model_catalog(force=False)
    for aid in ("zcode", "workbuddy", "minimax", "codex", "claude", "qoder", "gemini", "aider", "opencode"):
        assert aid in cat, f"missing catalog for {aid}"

    with patch("hub.adapters.locate_cli", return_value=(["/usr/local/bin/claude"], {}, "2.1.0")):
        argv, env, _ = build_command("claude", "review this", cwd="/tmp", model="claude-sonnet-4-6$high", mode="readonly", allow_read_tools=True)
        assert "-p" in argv and "stream-json" in argv and "--verbose" in argv and "plan" in argv
        assert isinstance(env, dict)

    assert "delta text" in extract_stream_text("claude", json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "delta text"}}))
    assert "final result" in extract_stream_text("claude", json.dumps({"type": "result", "result": "final result"}))

    with tempfile.TemporaryDirectory(prefix="agenthub_probe_") as tmp:
        fake_bin = Path(tmp) / "fake_cli"
        fake_bin.write_text("#!/bin/sh\necho 9.9.9\n", encoding="utf-8")
        fake_bin.chmod(0o755)
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp}):
            with patch("hub.adapters.locate_cli", return_value=([str(fake_bin)], {}, "9.9.9")):
                first = probe_all_clis(force=True)
                assert first["claude"]["available"] is True
            assert (Path(tmp) / "cli-probe-cache.json").is_file()
    print("✓ Claude adapter, 9+ catalogs, stream-json parser, and disk CLI probe cache passed")


def test_native_snapshot_fast_path() -> None:
    from hub.telemetry import collect_native_status

    with tempfile.TemporaryDirectory(prefix="agenthub_snap_") as tmp:
        snap = Path(tmp) / "native-snapshot.json"
        snap.write_text(
            json.dumps({
                "generatedAt": "2026-12-23T00:00:00Z",
                "agents": [{"id": "antigravity", "name": "Antigravity", "installed": True, "running": True, "usage": {"today": {"total": 100}, "week": {"total": 500}, "windows": []}}],
            }),
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp}):
            t0 = time.perf_counter()
            data = collect_native_status(force=False)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert data and data["agents"][0]["id"] == "antigravity"
            assert elapsed_ms < 10.0
    print(f"✓ Native snapshot fast-path passed ({elapsed_ms:.2f}ms < 10ms)")


def test_unified_quota_and_3tier_sorting() -> None:
    from hub.db import init_db
    from hub.telemetry import compute_agent_quota, get_overview, rank_agents

    q_ag = compute_agent_quota("antigravity", {}, [{"label": "5h", "remainingPercent": 80}, {"label": "周", "remainingPercent": 33}], {})
    assert q_ag["source"] == "official" and q_ag["remainingPercent"] == 33.0
    q_wb = compute_agent_quota("workbuddy", {"month": {"credits": 500}}, [], {"quota_preset": "pro-2000"})
    assert q_wb["remainingPercent"] == 75.0 and q_wb["presetId"] == "pro-2000"

    with tempfile.TemporaryDirectory(prefix="agenthub_ov_") as tmp:
        init_db(Path(tmp) / "hub.db")
        fake_snap = {
            "generatedAt": "2026-12-23T00:00:00Z",
            "agents": [
                {"id": "antigravity", "name": "Antigravity", "installed": True, "running": True, "usage": {"windows": [{"label": "5h", "remainingPercent": 80}]}},
                {"id": "zcode", "name": "ZCode", "installed": True, "running": False, "usage": {"week": {"total": 700_000_000}}},
                {"id": "workbuddy", "name": "WorkBuddy", "installed": True, "running": False, "usage": {"month": {"credits": 500}}},
                {"id": "qoder", "name": "Qoder CN", "installed": True, "running": False, "usage": {"month": {"credits": 100}}},
            ],
        }
        fake_probes = {
            "zcode": {"available": True, "version": "1.0"},
            "workbuddy": {"available": True, "version": "1.0"},
            "qoder": {"available": True, "version": "1.0"},
        }
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp}), \
             patch("hub.telemetry.collect_native_status", return_value=fake_snap), \
             patch("hub.telemetry.probe_all_clis", return_value=fake_probes), \
             patch("hub.telemetry.active_step_counts", return_value={"workbuddy": 1}):
            ov = get_overview(force=False)
            assert len(ov["agents"]) == 11
            by_id = {a["id"]: a for a in ov["agents"]}
            assert by_id["antigravity"]["tier"] == "core"
            assert by_id["workbuddy"]["tier"] == "active"
            assert by_id["qoder"]["tier"] == "dormant"
            assert by_id["gemini"]["tier"] == "uninstalled"
            assert "costEstimate" in by_id["zcode"] and "pace" in by_id["zcode"]
            assert ov["agents"][1]["id"] == "workbuddy"
            ranked = rank_agents(task_kind="code", exclude_agents=["zcode"])
            assert "zcode" not in ranked and "qoder" not in ranked
    print("✓ Unified quota, cost/pace, 10-provider 3-tier sorting, and exclude_agents passed")


def test_events_and_sse_server() -> None:
    from hub import events
    from hub.db import append_event, init_db
    from hub.server import HubHTTPServer, HubHandler, get_or_create_auth_token

    with tempfile.TemporaryDirectory(prefix="agenthub_sse_") as tmp:
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp, "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            init_db(Path(tmp) / "hub.db")
            q = events.subscribe(maxsize=2)
            try:
                events.publish("run_update", {"n": 1})
                events.publish("run_update", {"n": 2})
                events.publish("run_update", {"n": 3})
                assert [q.get_nowait()["data"]["n"], q.get_nowait()["data"]["n"]] == [2, 3]
            finally:
                events.unsubscribe(q)

            token = get_or_create_auth_token()
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            received = []
            err = []

            def reader() -> None:
                try:
                    url = f"http://127.0.0.1:{port}/api/events?token={urllib.parse.quote(token)}"
                    with urllib.request.urlopen(url, timeout=5) as resp:
                        for _ in range(12):
                            line = resp.readline().decode("utf-8")
                            if not line:
                                break
                            received.append(line.strip())
                            if '"sse_ok": true' in line or '"sse_ok":true' in line:
                                break
                except Exception as exc:
                    err.append(exc)

            rt = threading.Thread(target=reader, daemon=True)
            rt.start()
            time.sleep(0.25)
            events.publish("run_update", {"sse_ok": True})
            rt.join(timeout=3.0)

            # Verify Last-Event-ID replay returns previously persisted event with zero race
            append_event("run_update", {"replay_ok": True}, origin_pid=os.getpid() + 999, db=Path(tmp) / "hub.db")
            replayed = []
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/events?token={urllib.parse.quote(token)}",
                headers={"Last-Event-ID": "0"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                for _ in range(25):
                    line = resp.readline().decode("utf-8")
                    if not line:
                        break
                    replayed.append(line.strip())
                    if "replay_ok" in line:
                        break

            server.shutdown()
            server.server_close()
            assert not err and "event: hello" in "\n".join(received) and "sse_ok" in "\n".join(received)
            assert "replay_ok" in "\n".join(replayed), f"Last-Event-ID replay missing: {replayed}"
    print("✓ SSE broker, /api/events handshake, live event delivery, Last-Event-ID replay, and clean shutdown passed")


def test_http_api_and_cli() -> None:
    from hub.db import init_db
    from hub.server import HubHTTPServer, HubHandler, get_or_create_auth_token

    with tempfile.TemporaryDirectory(prefix="agenthub_http_") as tmp:
        init_db(Path(tmp) / "hub.db")
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp, "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            token = get_or_create_auth_token()
            auth_headers = {"X-AgentHub-Token": token}
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
                    html = resp.read().decode("utf-8")
                    assert "Agent Hub" in html and "/assets/tokens.css" in html and "/assets/app.js" in html
                    assert f'<meta name="agenthub-token" content="{token}" />' in html
                with urllib.request.urlopen(f"{base}/assets/tokens.css", timeout=5) as resp:
                    css = resp.read().decode("utf-8")
                    assert 'data-theme="dark"' in css and 'data-theme="light"' in css
                with urllib.request.urlopen(f"{base}/assets/api.js", timeout=5) as resp:
                    js = resp.read().decode("utf-8")
                    assert "EventSource" in js and "X-AgentHub-Token" in js
                with urllib.request.urlopen(f"{base}/api/health", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    assert data["ok"] is True and data["version"] == "0.10.1" and data["service"] == "agent-hub", data
                with urllib.request.urlopen(f"{base}/assets/markdown.js", timeout=5) as resp:
                    assert "AgentHubMD" in resp.read().decode("utf-8")
                with urllib.request.urlopen(f"{base}/assets/topology.js", timeout=5) as resp:
                    assert "AgentHubTopology" in resp.read().decode("utf-8")
                with urllib.request.urlopen(urllib.request.Request(f"{base}/api/providers", headers=auth_headers), timeout=5) as resp:
                    pdata = json.loads(resp.read().decode("utf-8"))
                    assert pdata["schemaVersion"] == 2 and len(pdata["providers"]) == 11
                with urllib.request.urlopen(f"{base}/v1/limits?tier=core", timeout=20) as resp:
                    lim = json.loads(resp.read().decode("utf-8"))
                    assert lim["schemaVersion"] == "1" and len(lim["providers"]) == 1
                    assert lim["providers"][0]["id"] == "antigravity"
                # Security gate checks
                def expect_status(req_obj: urllib.request.Request, code: int, label: str) -> None:
                    try:
                        urllib.request.urlopen(req_obj, timeout=5)
                        raise AssertionError(f"expected HTTP {code} for {label}")
                    except urllib.error.HTTPError as he:
                        assert he.code == code, f"{label}: expected {code}, got {he.code}"

                expect_status(urllib.request.Request(f"{base}/v1/limits", headers={"Host": "evil.example"}), 403, "bad Host /v1/limits")
                expect_status(urllib.request.Request(f"{base}/api/health", headers={"Host": "evil.example"}), 403, "bad Host /api/health")
                expect_status(urllib.request.Request(f"{base}/api/overview"), 401, "unauth GET /api/overview")
                expect_status(
                    urllib.request.Request(f"{base}/api/runs/start", data=b"{}", method="POST", headers={"Content-Type": "application/json"}),
                    401, "unauth POST /api/runs/start",
                )
                expect_status(
                    urllib.request.Request(
                        f"{base}/api/runs/start", data=b"{}", method="POST",
                        headers={"Content-Type": "application/json", "X-AgentHub-Token": token, "Origin": "https://evil.example"},
                    ),
                    403, "cross-origin POST",
                )
                expect_status(
                    urllib.request.Request(
                        f"{base}/api/runs/start", data=b"{}", method="POST",
                        headers={"Content-Type": "application/json", "X-AgentHub-Token": token, "Sec-Fetch-Site": "cross-site"},
                    ),
                    403, "cross-site Sec-Fetch-Site POST",
                )
                expect_status(
                    urllib.request.Request(
                        f"{base}/api/runs/start", data=b"{}", method="POST",
                        headers={"Content-Type": "text/plain", "X-AgentHub-Token": token},
                    ),
                    415, "non-JSON Content-Type POST",
                )
                with urllib.request.urlopen(urllib.request.Request(f"{base}/api/overview", headers=auth_headers), timeout=20) as resp:
                    assert resp.status == 200
                with urllib.request.urlopen(urllib.request.Request(f"{base}/api/worktrees", headers=auth_headers), timeout=5) as resp:
                    assert isinstance(json.loads(resp.read().decode("utf-8"))["worktrees"], list)
                with urllib.request.urlopen(f"{base}/api/icon/gemini", timeout=5) as resp:
                    assert "image/" in resp.headers.get("Content-Type", "")
            finally:
                server.shutdown()
                server.server_close()

        env = _isolated_data_dir(tmp)
        for cmd in (
            [sys.executable, "-m", "hub", "provider", "validate"],
            [sys.executable, "-m", "hub", "limits", "--json"],
            [sys.executable, "-m", "hub", "worktree", "list", "--json"],
            [sys.executable, "-m", "hub", "ctl", "--help"],
        ):
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, timeout=20)
            assert proc.returncode == 0, f"{cmd} failed: {proc.stderr}"
    print("✓ HTTP API (v0.8.1, auth/CSRF gate, /assets/*, /api/providers, /v1/limits, /api/worktrees) and CLI passed")


def test_mcp_stdio_concurrent() -> None:
    with tempfile.TemporaryDirectory(prefix="agenthub_mcp_") as tmp:
        env = _isolated_data_dir(tmp)
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "agenthub_status", "arguments": {"action": "set_dormant", "agent_id": "qoder", "dormant": False}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "agenthub_status", "arguments": {"action": "set_quota_preset", "agent_id": "gemini", "quota_preset": "pro-3e"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "agenthub_jobs", "arguments": {"action": "list", "limit": 5}}},
        ]
        payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "hub.mcp_server"],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        by_id = {json.loads(ln)["id"]: json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()}
        tools = {t["name"]: t for t in by_id[2]["result"]["tools"]}
        assert set(tools.keys()) == {"agenthub_status", "agenthub_ask", "agenthub_jobs"}
        ask_props = tools["agenthub_ask"]["inputSchema"]["properties"]
        assert "exclude_agents" in ask_props and "avoid_zcode_financial" not in ask_props
        for mid in (3, 4, 5):
            assert "structuredContent" not in by_id[mid]["result"] and by_id[mid]["result"]["isError"] is False
    print("✓ Stdio 3-tool MCP server (v0.6 dynamic enum, public schema, concurrent) passed")


def test_cross_process_events_and_longrun() -> None:
    from hub import events
    from hub.adapters import AgentExecutionResult, build_command
    from hub.db import append_event, create_run, get_run, init_db, reconcile_stale_runs, set_cooldown, update_run
    from hub.longrun import execute_worker_run, pause_run, resume_run, steer_run
    from hub.server import HubHTTPServer, HubHandler

    with tempfile.TemporaryDirectory(prefix="agenthub_v07_") as tmp:
        db = Path(tmp) / "hub.db"
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp, "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            init_db(db)

            # 1. Reconcile must NOT kill a live owner_pid even with an old updated_at, nor a paused run
            live_old = create_run(
                kind="delegate", title="LiveOld", prompt="P", agents=["zcode"],
                owner_pid=os.getpid(), execution_profile="long", db=db,
            )
            update_run(live_old["id"], status="running", db=db)
            conn = sqlite3.connect(str(db))
            conn.execute("UPDATE runs SET updated_at = '2020-01-01T00:00:00Z' WHERE id = ?", (live_old["id"],))
            conn.commit()
            conn.close()
            paused_old = create_run(
                kind="delegate", title="Paused", prompt="P", agents=["zcode"],
                owner_pid=999999, execution_profile="loop", status="paused", control_state="paused", db=db,
            )
            reconcile_stale_runs(db=db, stale_minutes=1)
            assert get_run(live_old["id"], db=db)["status"] == "running", "live owner must never be reaped"
            assert get_run(paused_old["id"], db=db)["status"] == "paused", "paused run must be preserved"

            # 2. long_run=True lifts 8-turn/step cap on readonly commands
            with patch("hub.adapters.locate_cli", return_value=(["/usr/local/bin/claude"], {}, "2.1")):
                argv_std, _, _ = build_command("claude", "hi", cwd="/tmp", mode="readonly", long_run=False)
                argv_lng, _, _ = build_command("claude", "hi", cwd="/tmp", mode="readonly", long_run=True)
                assert "--max-turns" in argv_std and "--max-turns" not in argv_lng
            with patch("hub.adapters.locate_cli", return_value=(["/usr/local/bin/mcode"], {}, "0.8")):
                argv_std, _, _ = build_command("minimax", "hi", cwd="/tmp", mode="readonly", long_run=False)
                argv_lng, _, _ = build_command("minimax", "hi", cwd="/tmp", mode="readonly", long_run=True)
                assert "--max-steps" in argv_std and "--max-steps" not in argv_lng

            # 3. Cross-process SQLite event bus reaches SSE tailer from a different origin_pid
            from hub.server import get_or_create_auth_token
            sse_token = get_or_create_auth_token()
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            got = []

            def sse_reader() -> None:
                try:
                    url = f"http://127.0.0.1:{port}/api/events?token={urllib.parse.quote(sse_token)}"
                    with urllib.request.urlopen(url, timeout=5) as resp:
                        for _ in range(15):
                            ln = resp.readline().decode("utf-8")
                            if not ln:
                                break
                            got.append(ln.strip())
                            if "xproc_ok" in ln:
                                break
                except Exception:
                    pass

            rt = threading.Thread(target=sse_reader, daemon=True)
            rt.start()
            time.sleep(0.35)
            append_event("run_update", {"xproc_ok": True}, origin_pid=os.getpid() + 12345, db=db)
            rt.join(timeout=3.0)
            server.shutdown()
            server.server_close()
            assert "xproc_ok" in "\n".join(got), f"cross-process event missing: {got}"

            # 4. Loop mode: steer injection + stop_marker early convergence
            seen_prompts = []

            def fake_run_agent(aid, prompt, **kwargs):
                seen_prompts.append(prompt)
                if len(seen_prompts) == 1:
                    steer_run(loop_run["id"], "请改用中文输出并检查边界")
                    return AgentExecutionResult(aid, True, 0, "round 1 ok", "", 50, "cmd")
                return AgentExecutionResult(aid, True, 0, "done\nTASK_DONE", "", 50, "cmd")

            loop_run = create_run(
                kind="delegate", title="LoopTest", prompt="start task", agents=["codex"],
                mode="readonly", rounds_planned=5, execution_profile="loop",
                loop_config={"mode": "readonly", "max_rounds": 5, "loop_interval_sec": 0, "stop_marker": "TASK_DONE", "min_quota_pct": 0},
                db=db,
            )
            with patch("hub.longrun.run_agent", side_effect=fake_run_agent):
                rc = execute_worker_run(loop_run["id"])
            assert rc == 0 and len(seen_prompts) == 2, f"expected early stop at R2: rc={rc}, n={len(seen_prompts)}"
            assert "请改用中文输出并检查边界" in seen_prompts[1], "steering instruction not injected"
            final_r = get_run(loop_run["id"], db=db)
            assert final_r["status"] == "succeeded" and "TASK_DONE" in final_r["synthesis_text"]

            # 5. Guardrail auto-pause on cooldown + manual pause/resume API check
            set_cooldown("codex", "2099-01-01T00:00:00Z", "rate limit test", db=db)
            g_run = create_run(
                kind="delegate", title="GuardTest", prompt="go", agents=["codex"],
                execution_profile="loop", loop_config={"max_rounds": 3, "min_quota_pct": 10}, db=db,
            )
            execute_worker_run(g_run["id"])
            gr = get_run(g_run["id"], db=db)
            assert gr["status"] == "paused" and "冷却" in gr["pause_reason"], gr
            pr = pause_run(g_run["id"], reason="manual pause")
            assert pr["ok"] is True and pr["run"]["status"] == "paused"
            rr = resume_run(g_run["id"], feedback="continue now", detach=False)
            assert rr["ok"] is True
    print("✓ v0.7 cross-process SQLite SSE, safe reconcile, long-run caps, loop steer/stop_marker, and guardrails passed")


def _make_fake_agy_db(root: Path, rows: list) -> None:
    db_file = root / "conversation_summaries.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            preview TEXT NOT NULL DEFAULT '',
            step_count INTEGER NOT NULL DEFAULT 0,
            last_modified_time datetime NOT NULL,
            workspace_uris TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT '',
            project_id TEXT NOT NULL DEFAULT '',
            parent_conversation_id TEXT NOT NULL DEFAULT '',
            nesting_depth INTEGER NOT NULL DEFAULT 0,
            not_fully_idle numeric NOT NULL DEFAULT false,
            killed numeric NOT NULL DEFAULT false
        )
        """
    )
    for r in rows:
        conn.execute(
            """
            INSERT INTO conversation_summaries (
                conversation_id, title, preview, step_count, last_modified_time,
                workspace_uris, status, project_id, parent_conversation_id,
                nesting_depth, not_fully_idle, killed
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            r,
        )
    conn.commit()
    conn.close()


def _write_jsonl(path: Path, objs: list, trailing_partial: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(o, ensure_ascii=False) for o in objs) + "\n" + trailing_partial
    path.write_text(text, encoding="utf-8")


def test_watchdog_incremental_and_checkpoint() -> None:
    from hub.db import get_watchdog_session, init_db, list_watchdog_sessions, update_watchdog_config
    from hub.watchdog import poll_once

    with tempfile.TemporaryDirectory(prefix="agenthub_wd_") as tmp:
        data_dir = Path(tmp) / "data"
        agy_root = Path(tmp) / "agy"
        data_dir.mkdir()
        agy_root.mkdir()
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        cid = "11111111-aaaa-bbbb-cccc-111111111111"
        sub_cid = "22222222-aaaa-bbbb-cccc-222222222222"

        _make_fake_agy_db(agy_root, [
            (cid, "Main Session", "", 20, now_str, '["file:///Users/test/ProjectA"]', "IDLE", "proj-a", "", 0, 0, 0),
            (sub_cid, "Subagent", "", 5, now_str, '["file:///Users/test/ProjectA"]', "IDLE", "proj-a", cid, 1, 0, 0),
        ])
        tpath = agy_root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        t0 = now_dt - timedelta(minutes=10)

        def ts(sec: int) -> str:
            return (t0 + timedelta(seconds=sec)).isoformat(timespec="seconds").replace("+00:00", "Z")

        _write_jsonl(tpath, [
            {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": ts(0), "content": "start"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts(0), "model": "gemini-4-neon-high", "input_tokens": 120000, "cache_read_tokens": 110000, "output_tokens": 500, "tool_calls": [{"name": "read_file", "args": {"Path": "/a.py"}}]},
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "created_at": ts(50), "content": "file content"},
            # Huge gap to next USER_INPUT must NOT be counted as LLM latency!
            {"step_index": 3, "type": "USER_INPUT", "status": "DONE", "created_at": ts(500), "content": "continue"},
            {"step_index": 4, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts(500), "model": "gemini-4-neon-high", "input_tokens": 40000, "cache_read_tokens": 230000, "output_tokens": 600, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls"}}]},
            {"step_index": 5, "type": "GENERIC", "status": "DONE", "created_at": ts(546), "content": "ok"},
        ], trailing_partial='{"step_index": 6, "type": "PLANNER_RESPONSE"')

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_ANTIGRAVITY_DIR": str(agy_root), "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            db = data_dir / "hub.db"
            init_db(db)
            update_watchdog_config(db=db, auto_compress=False, yellow_tokens=220000, red_tokens=350000, notify_yellow=True, notify_red=True)

            r1 = poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)
            assert r1["updated"] == 1 and r1["alerts"] == 1, r1  # Yellow alert (Option B)
            sessions = list_watchdog_sessions(db=db)
            assert len(sessions) == 1  # subagent filtered out!
            s = sessions[0]
            assert s["context_tokens"] == 270000, s
            assert s["alert_level"] == "yellow", s
            assert s["recent_latencies"] == [50.0, 46.0], s["recent_latencies"]  # human gap ignored!
            assert s["latest_step_index"] == 5, s  # partial trailing line safely ignored!

            # Append step 6 pushing to red (360K), then verify red upgrade triggers alert
            _write_jsonl(tpath, [
                {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": ts(0), "content": "start"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts(0), "model": "gemini-4-neon-high", "input_tokens": 120000, "cache_read_tokens": 110000, "output_tokens": 500, "tool_calls": [{"name": "read_file", "args": {"Path": "/a.py"}}]},
                {"step_index": 2, "type": "GENERIC", "status": "DONE", "created_at": ts(50), "content": "file content"},
                {"step_index": 3, "type": "USER_INPUT", "status": "DONE", "created_at": ts(500), "content": "continue"},
                {"step_index": 4, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts(500), "model": "gemini-4-neon-high", "input_tokens": 40000, "cache_read_tokens": 230000, "output_tokens": 600, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls"}}]},
                {"step_index": 5, "type": "GENERIC", "status": "DONE", "created_at": ts(546), "content": "ok"},
                {"step_index": 6, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts(550), "model": "gemini-4-neon-high", "input_tokens": 90000, "cache_read_tokens": 270000, "output_tokens": 700, "tool_calls": [{"name": "edit_file", "args": {"Path": "/b.py"}}]},
                {"step_index": 7, "type": "GENERIC", "status": "DONE", "created_at": ts(645), "content": "done"},
            ])
            r2 = poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)
            assert r2["alerts"] == 1, r2  # upgraded yellow -> red
            s2 = get_watchdog_session(cid, db=db)
            assert s2["alert_level"] == "red" and s2["context_tokens"] == 360000, s2

            # Append CHECKPOINT dropping context to 30K -> resets alert to green!
            with open(tpath, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"step_index": 8, "type": "CHECKPOINT", "status": "DONE", "created_at": ts(650), "content": "Summary after compact"}) + "\n")
                fh.write(json.dumps({"step_index": 9, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts(652), "model": "gemini-4-neon-high", "input_tokens": 30000, "cache_read_tokens": 0, "output_tokens": 100}) + "\n")
            poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)
            s3 = get_watchdog_session(cid, db=db)
            assert s3["alert_level"] == "green" and s3["last_checkpoint_step"] == 8 and s3["context_tokens"] == 30000, s3

    print("✓ v0.8 watchdog incremental tailer, latency accuracy, Option B alerts, and CHECKPOINT reset passed")


def test_handoff_sanitizer_redaction_and_chain() -> None:
    from hub.adapters import AgentExecutionResult
    from hub.db import init_db
    from hub.handoff import (
        build_handoff_prompt,
        compress_session,
        detect_handoff_reference,
        distill_transcript_delta,
        project_slug,
        redact_secrets,
    )
    from hub.watchdog import link_session_parent, poll_once

    raw_secret = (
        "header Authorization: Bearer super_secret_token_123456\n"
        "OPENAI_API_KEY=sk-proj1234567890abcdef1234567890\n"
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
    )
    masked, cnt = redact_secrets(raw_secret)
    assert cnt >= 3 and "super_secret_token" not in masked and "sk-proj123" not in masked and "BEGIN RSA PRIVATE KEY" not in masked, masked

    with tempfile.TemporaryDirectory(prefix="agenthub_ho_") as tmp:
        data_dir = Path(tmp) / "data"
        agy_root = Path(tmp) / "agy"
        data_dir.mkdir()
        agy_root.mkdir()
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        cid_a = "aaaa1111-0000-0000-0000-000000000001"
        cid_b = "bbbb2222-0000-0000-0000-000000000002"
        cid_other = "cccc3333-0000-0000-0000-000000000003"

        _make_fake_agy_db(agy_root, [
            (cid_a, "Task A1", "", 15, now_str, '["file:///Users/test/Alpha"]', "IDLE", "proj-alpha", "", 0, 0, 0),
            (cid_b, "Task A2", "", 12, now_str, '["file:///Users/test/Alpha"]', "IDLE", "proj-alpha", "", 0, 0, 0),
            (cid_other, "Task Beta", "", 12, now_str, '["file:///Users/test/Beta"]', "IDLE", "proj-beta", "", 0, 0, 0),
        ])

        tp_a = agy_root / "brain" / cid_a / ".system_generated" / "logs" / "transcript.jsonl"
        huge_stdout = "ok line\n" * 4000
        _write_jsonl(tp_a, [
            {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": now_str, "content": "Refactor auth module with key sk-abcdef1234567890abcdef"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": now_str, "input_tokens": 230000, "cache_read_tokens": 0, "output_tokens": 300, "content": "Editing auth.py now", "tool_calls": [{"name": "edit_file", "args": {"Path": "/Users/test/Alpha/auth.py"}}]},
            {"step_index": 2, "type": "GENERIC", "status": "DONE", "created_at": now_str, "exit_code": 0, "content": huge_stdout},
            {"step_index": 3, "type": "GENERIC", "status": "DONE", "created_at": now_str, "exit_code": 1, "content": "AssertionError: token check failed"},
        ])

        delta = distill_transcript_delta(tp_a, since_step=-1, max_chars=12000)
        assert len(delta["delta_text"]) <= 12000
        assert "sk-abcdef" not in delta["delta_text"]
        assert "ok line\nok line\nok line\nok line\nok line" not in delta["delta_text"]
        assert "/Users/test/Alpha/auth.py" in delta["touched_files"]
        assert delta["errors"] and "AssertionError" in delta["errors"][0]

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_ANTIGRAVITY_DIR": str(agy_root), "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            db = data_dir / "hub.db"
            init_db(db)
            poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)

            # Mock external compressor matching exact adapters.run_agent keyword signature (no **kw!)
            def fake_ok_runner(aid, prompt, *, cwd=None, mode="readonly", allow_read_tools=False, model=None, idle_timeout_sec=45, max_timeout_sec=90):
                return AgentExecutionResult(aid, True, 0, "## 1. 当前核心目标\n完成 auth 重构\n## 2. 已确认的架构与关键决策\n保持只读扫描\n## 3. 已修改 / 涉及的关键文件与进展\n- auth.py\n## 4. 未完待办（按优先级）\n1. 修复测试\n## 5. 踩过的坑与约束（新窗口务必遵守）\n- 无\n## 6. 建议新窗口首句执行动作\n先读 auth.py", "", 100, "cmd")

            with patch("hub.handoff.pick_compressor_agent", return_value=("zcode", "GLM-5.3-Flash")):
                res_a = compress_session(cid_a, manual=True, db=db, runner=fake_ok_runner)
            assert res_a["ok"] and res_a["compress_status"] == "ready" and res_a["compressor_used"] == "zcode/GLM-5.3-Flash", res_a
            hp_a = Path(res_a["handoff_path"])
            assert hp_a.is_file() and project_slug("proj-alpha", "/Users/test/Alpha") in str(hp_a)

            # Verify fallback when external CLI fails
            def fake_fail_runner(aid, prompt, **kw):
                return AgentExecutionResult(aid, False, 1, "", "boom timeout", 100, "cmd")

            with patch("hub.handoff.pick_compressor_agent", return_value=("zcode", "")):
                res_fb = compress_session(cid_a, manual=True, db=db, runner=fake_fail_runner)
            assert res_fb["ok"] and res_fb["compress_status"] == "fallback", res_fb
            assert hp_a.with_name("HANDOFF.prev.md").is_file()

            # Auto-detect same-project relay chain A -> B
            tp_b = agy_root / "brain" / cid_b / ".system_generated" / "logs" / "transcript.jsonl"
            _write_jsonl(tp_b, [
                {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": now_str, "content": build_handoff_prompt(cid_a, str(hp_a), "Task A1")},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": now_str, "input_tokens": 25000, "cache_read_tokens": 0, "output_tokens": 100},
            ])
            poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)
            from hub.db import get_watchdog_session
            sb = get_watchdog_session(cid_b, db=db)
            assert sb["parent_conv_id"] == cid_a and sb["chain_depth"] == 2 and sb["chain_link_source"] == "auto", sb

            # Reject cross-project manual link (Alpha -> Beta)
            bad_link = link_session_parent(cid_other, cid_a, db=db)
            assert not bad_link["ok"], bad_link
            assert detect_handoff_reference(tp_b, cid_b, [{"conversation_id": cid_other}]) is None

    print("✓ v0.8 handoff sanitizer, secret redaction, fallback, project isolation, and relay chain passed")


def test_watchdog_http_api_and_mcp() -> None:
    from hub.db import init_db
    from hub.mcp_server import _handle_tool_call
    from hub.server import HubHandler, HubHTTPServer

    with tempfile.TemporaryDirectory(prefix="agenthub_wdapi_") as tmp:
        data_dir = Path(tmp) / "data"
        agy_root = Path(tmp) / "agy"
        data_dir.mkdir()
        agy_root.mkdir()
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        cid = "dddd4444-0000-0000-0000-000000000004"

        _make_fake_agy_db(agy_root, [
            (cid, "API Watchdog Window", "", 15, now_str, '["file:///Users/test/Gamma"]', "IDLE", "proj-gamma", "", 0, 0, 0),
        ])
        tp = agy_root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        _write_jsonl(tp, [
            {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": now_str, "content": "Build feature X"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": now_str, "input_tokens": 250000, "cache_read_tokens": 0, "output_tokens": 200, "content": "Done step 1"},
        ])

        env_patch = {
            "AGENTHUB_DATA_DIR": str(data_dir),
            "AGENTHUB_ANTIGRAVITY_DIR": str(agy_root),
            "AGENTHUB_DISABLE_OSASCRIPT": "1",
            "AGENTHUB_DISABLE_OPEN_APP": "1",
            "AGENTHUB_DISABLE_WATCHDOG": "1",
        }
        with patch.dict(os.environ, env_patch):
            init_db(data_dir / "hub.db")
            from hub.server import get_or_create_auth_token
            api_token = get_or_create_auth_token()
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def req(method: str, path: str, body=None):
                    data = json.dumps(body).encode("utf-8") if body is not None else None
                    hdrs = {"X-AgentHub-Token": api_token}
                    if data:
                        hdrs["Content-Type"] = "application/json"
                    r = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}",
                        data=data, method=method,
                        headers=hdrs,
                    )
                    with urllib.request.urlopen(r, timeout=8) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                # Disable auto_compress before testing explicit sync compress to avoid racing background queue
                from hub.db import update_watchdog_config
                update_watchdog_config(db=data_dir / "hub.db", auto_compress=False)

                # Default config: zcode, 300K/400K thresholds, red-only alerts, 3-day auto-archive
                sess = req("GET", "/api/watchdog/sessions?refresh=1")
                assert sess["config"]["compressor_agent"] == "zcode"
                assert sess["config"]["yellow_tokens"] == 300000 and sess["config"]["red_tokens"] == 400000
                assert sess["config"]["notify_yellow"] is False and sess["config"]["notify_red"] is True
                assert sess["config"]["archive_after_days"] == 3
                assert len(sess["sessions"]) == 1 and sess["sessions"][0]["alert_level"] == "green"

                # Update compressor agent/model + thresholds + archive_after_days
                cfg = req("POST", "/api/watchdog/config", {"compressor_agent": "minimax", "yellow_tokens": 200000, "notify_yellow": False, "archive_after_days": 5})
                assert cfg["ok"] and cfg["config"]["compressor_agent"] == "minimax" and cfg["config"]["yellow_tokens"] == 200000 and cfg["config"]["archive_after_days"] == 5

                # Sync compress (falls back cleanly when CLI mocked unavailable)
                with patch("hub.handoff.pick_compressor_agent", return_value=(None, "")):
                    cmp_res = req("POST", f"/api/watchdog/sessions/{cid}/compress", {"async": False})
                assert cmp_res["ok"] and Path(cmp_res["handoff_path"]).is_file()

                ho = req("GET", f"/api/watchdog/sessions/{cid}/handoff")
                assert ho["ok"] and ho["exists"] and "Build feature X" in ho["markdown"]

                mute = req("POST", f"/api/watchdog/sessions/{cid}/mute", {"minutes": 60})
                assert mute["ok"] and mute["session"]["muted_active"] is True

                # MCP agenthub_status(action="watchdog")
                md = _handle_tool_call("agenthub_status", {"action": "watchdog", "project_path": "/Users/test/Gamma"})
                assert "API Watchdog Window" in md and "HANDOFF.md" in md, md
            finally:
                server.shutdown()
                server.server_close()

    print("✓ v0.8 watchdog HTTP API and MCP agenthub_status(action='watchdog') passed")


def test_watchdog_active_first_archive_and_red_only() -> None:
    from hub.db import get_watchdog_config, init_db, list_watchdog_sessions
    from hub.watchdog import get_watchdog_summary, poll_once

    with tempfile.TemporaryDirectory(prefix="agenthub_wd_ux_") as tmp:
        data_dir = Path(tmp) / "data"
        agy_root = Path(tmp) / "agy"
        data_dir.mkdir()
        agy_root.mkdir()
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
        t_1d = (now_dt - timedelta(days=1)).isoformat(timespec="seconds").replace("+00:00", "Z")
        t_4d = (now_dt - timedelta(days=4)).isoformat(timespec="seconds").replace("+00:00", "Z")

        cid_busy = "busy-1111-0000-0000-000000000001"
        cid_yellow = "yell-2222-0000-0000-000000000002"
        cid_red = "redd-3333-0000-0000-000000000003"
        cid_stale = "oldd-4444-0000-0000-000000000004"

        _make_fake_agy_db(agy_root, [
            (cid_busy, "Active Window", "", 15, t_1d, '["file:///Users/test/P"]', "RUNNING", "proj-p", "", 0, 1, 0),
            (cid_yellow, "Yellow 380K", "", 15, now_str, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_red, "Red 700K", "", 15, t_1d, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_stale, "Stale 4d Old", "", 15, t_4d, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
        ])
        for cid, tok, ts_val in (
            (cid_busy, 120000, t_1d),
            (cid_yellow, 380000, now_str),
            (cid_red, 700000, t_1d),
            (cid_stale, 750000, t_4d),
        ):
            tp = agy_root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            _write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": ts_val, "content": "hi"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": ts_val, "input_tokens": tok, "cache_read_tokens": 0, "output_tokens": 100},
            ])

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_ANTIGRAVITY_DIR": str(agy_root), "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            db = data_dir / "hub.db"
            init_db(db)
            cfg = get_watchdog_config(db=db)
            assert cfg["yellow_tokens"] == 300000 and cfg["red_tokens"] == 400000
            assert cfg["notify_yellow"] is False and cfg["archive_after_days"] == 3

            with patch("hub.watchdog.enqueue_compression") as mock_cmp:
                res = poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=True)
                # Only cid_red triggers alert + auto-compress (cid_yellow is silent, cid_stale is ignored/archived)
                assert res["alerts"] == 1, res
                assert res["compress_queued"] == 1, res
                mock_cmp.assert_called_once()
                assert mock_cmp.call_args[0][0] == cid_red

            active = list_watchdog_sessions(db=db)
            ids = [s["conversation_id"] for s in active]
            assert cid_stale not in ids, f"stale session should not be listed: {ids}"
            assert ids[0] == cid_busy, f"active busy session must be first: {ids}"
            assert ids[1] == cid_yellow, f"most recently modified must precede older red: {ids}"

            summary = get_watchdog_summary(db=db)
            assert summary["redCount"] == 1 and summary["yellowCount"] == 1 and summary["notifyYellow"] is False
            assert summary["topAlert"] and summary["topAlert"]["conversation_id"] == cid_red

            # Also verify an already-tracked row older than 3 days gets archived by poll_once
            from hub.db import upsert_watchdog_session
            upsert_watchdog_session(cid_stale, {
                "title": "Stale 4d Old", "last_modified_at": t_4d, "is_busy": 0, "alert_level": "red", "archived": 0,
            }, db=db)
            res2 = poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)
            assert res2["archived"] >= 1, res2
            assert cid_stale not in [s["conversation_id"] for s in list_watchdog_sessions(db=db)]
            all_rows = list_watchdog_sessions(db=db, include_archived=True)
            stale_row = next(r for r in all_rows if r["conversation_id"] == cid_stale)
            assert stale_row["archived"] is True

    print("✓ v0.8 watchdog active-first sorting, 3-day auto-archive, red-only alerts/compress, and 300K/400K defaults passed")


def test_orchestrator_security_and_handoff_xml() -> None:
    from hub.handoff import build_local_fallback_handoff, distill_transcript_delta
    from hub.orchestrator import _collect_git_diff, _is_sensitive_path, _load_files_context

    # 1. Sensitive path hardening
    assert _is_sensitive_path(Path("/repo/my_secret.py")) is True
    assert _is_sensitive_path(Path("/repo/api_token.js")) is True
    assert _is_sensitive_path(Path("/repo/.env.local")) is True
    assert _is_sensitive_path(Path("/repo/auth.token")) is True
    assert _is_sensitive_path(Path("/repo/hub/web/assets/tokens.css")) is False
    assert _is_sensitive_path(Path("/repo/app.py")) is False

    # 2. _load_files_context refuses absolute paths without project_path and redacts secrets
    denied = _load_files_context(["/etc/hosts"], base_dir=None)
    assert "禁止读取本地文件" in denied, denied

    with tempfile.TemporaryDirectory(prefix="agenthub_sec_") as tmp:
        repo = Path(tmp)
        src = repo / "app.py"
        src.write_text('KEY = "sk-proj1234567890abcdef1234567890"\n', encoding="utf-8")
        ctx = _load_files_context(["app.py"], base_dir=str(repo))
        assert "sk-proj1234567890" not in ctx and "[REDACTED_API_KEY]" in ctx, ctx

        # 3. _collect_git_diff redacts secrets and excludes .env files
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
        env_file = repo / ".env"
        env_file.write_text("SECRET_TOKEN=sk-envsecret9999999999999999\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", ".env"], check=True)
        diff = _collect_git_diff(str(repo))
        assert "sk-proj1234567890" not in diff and "sk-envsecret999999" not in diff, diff
        assert "[REDACTED_API_KEY]" in diff, diff

        # 4. Handoff XML tag stripping (<USER_REQUEST> / <ADDITIONAL_METADATA>)
        tp = repo / "transcript.jsonl"
        _write_jsonl(tp, [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "status": "DONE",
                "content": "<USER_REQUEST>\n帮我做竞品分析\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal time: 2026-12-23\n</ADDITIONAL_METADATA>",
            },
            {
                "step_index": 1,
                "type": "USER_INPUT",
                "status": "DONE",
                "content": "<USER_REQUEST>\n帮我做竞品分析\n</USER_REQUEST>",
            },
        ])
        delta = distill_transcript_delta(tp, since_step=-1)
        assert delta["user_goals"] and "帮我做竞品分析" in delta["user_goals"][0]
        assert "<USER_REQUEST>" not in delta["delta_text"] and "<ADDITIONAL_METADATA>" not in delta["delta_text"]
        md = build_local_fallback_handoff(
            {"conversation_id": "conv-xml-1234", "project_name": "Test"},
            "",
            delta,
        )
        assert "- 帮我做竞品分析" in md and "<USER_REQUEST>" not in md, md

    print("✓ Orchestrator security (sensitive paths, redaction, git diff) and handoff XML stripping passed")


def test_agent_persona_and_cockpit_ia() -> None:
    from hub.adapters import apply_agent_persona
    from hub.db import init_db, list_budgets, update_budget
    from hub.server import HubHTTPServer, HubHandler, get_or_create_auth_token

    # 1. Empty persona leaves prompt byte-for-byte unchanged
    assert apply_agent_persona("Hello world", "zcode", {"zcode": {"role_hint": "审查", "system_prompt": ""}}) == "Hello world"
    injected = apply_agent_persona(
        "Audit auth flow",
        "zcode",
        {"zcode": {"role_hint": "安全审计", "system_prompt": "## 审查规则\n- 优先查 CSRF"}},
    )
    assert "安全审计" in injected and "## 审查规则" in injected and "优先查 CSRF" in injected and injected.endswith("Audit auth flow"), injected

    # 2. DB + HTTP API persistence & Cockpit UI markers
    with tempfile.TemporaryDirectory(prefix="agenthub_persona_") as tmp:
        db = Path(tmp) / "hub.db"
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp, "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            init_db(db)
            update_budget("zcode", role_hint="安全审计", system_prompt="## 审查规则\n- 优先查 CSRF", db=db)
            b = list_budgets(db)["zcode"]
            assert b["role_hint"] == "安全审计" and "优先查 CSRF" in b["system_prompt"], b

            token = get_or_create_auth_token()
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                req = urllib.request.Request(
                    f"{base}/api/budgets/codex",
                    data=json.dumps({"role_hint": "红队复核", "system_prompt": "- 检查边界条件"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json", "X-AgentHub-Token": token},
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                    assert res["ok"] and res["budget"]["role_hint"] == "红队复核" and res["budget"]["system_prompt"] == "- 检查边界条件", res

                with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
                    html = resp.read().decode("utf-8")
                    assert "toggleCore()" in html and "board-context-bar" in html
                with urllib.request.urlopen(f"{base}/assets/ui.js", timeout=5) as resp:
                    ui_js = resp.read().decode("utf-8")
                    assert "member-sysprompt-input" in ui_js and "ROLE_PRESETS" in ui_js and "舰队总控概览" in ui_js
            finally:
                server.shutdown()
                server.server_close()

    print("✓ Agent persona Markdown guidance (DB/API/injection) and Cockpit IA markers passed")


def test_watchdog_antigravity_archived_sync() -> None:
    from hub.db import get_watchdog_session, init_db, list_watchdog_sessions
    from hub.handoff import compress_session
    from hub.watchdog import get_watchdog_summary, poll_once

    with tempfile.TemporaryDirectory(prefix="agenthub_wd_arch_") as tmp:
        data_dir = Path(tmp) / "data"
        agy_root = Path(tmp) / "agy"
        ann_dir = agy_root / "annotations"
        data_dir.mkdir()
        ann_dir.mkdir(parents=True)
        now_dt = datetime.now(timezone.utc)
        t_recent = (now_dt - timedelta(minutes=1)).isoformat(timespec="seconds").replace("+00:00", "Z")

        cid_ann = "arch-ann-1111-0000-0000-000000000001"
        cid_title_trap = "title-ok-2222-0000-0000-000000000002"
        cid_fts = "arch-fts-3333-0000-0000-000000000003"
        cid_active_to_arch = "live-arc-4444-0000-0000-000000000004"
        cid_kill = "live-kil-5555-0000-0000-000000000005"
        cid_del = "live-del-6666-0000-0000-000000000006"

        _make_fake_agy_db(agy_root, [
            (cid_ann, "Archived via pbtxt", "", 10, t_recent, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_title_trap, "Normal with quoted flag", "", 10, t_recent, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_fts, "Archived via FTS only", "", 10, t_recent, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_active_to_arch, "Active red window", "", 15, t_recent, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_kill, "Will be killed", "", 10, t_recent, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
            (cid_del, "Will be deleted", "", 10, t_recent, '["file:///Users/test/P"]', "IDLE", "proj-p", "", 0, 0, 0),
        ])

        # Add FTS table with chunk_index = -1 archived = 1 for cid_fts (no pbtxt file)
        db_file = agy_root / "conversation_summaries.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE conversations_fts (conversation_id TEXT, chunk_index INTEGER, archived INTEGER)")
        conn.execute("INSERT INTO conversations_fts VALUES (?, -1, 1)", (cid_fts,))
        conn.execute("INSERT INTO conversations_fts VALUES (?, 0, 0)", (cid_fts,))
        conn.commit()
        conn.close()

        # Compact single-line pbtxt with no space after colon
        (ann_dir / f"{cid_ann}.pbtxt").write_text(
            'archived:true archival_status_timestamp:{seconds:1797830292 nanos:690522000} last_user_view_time:{seconds:1797830292 nanos:699000000}',
            encoding="utf-8",
        )
        # Quoted title containing "archived:true" must NOT be treated as archived
        (ann_dir / f"{cid_title_trap}.pbtxt").write_text(
            'title:"test archived:true in title"',
            encoding="utf-8",
        )

        for cid, tok in (
            (cid_ann, 700000),
            (cid_title_trap, 120000),
            (cid_fts, 700000),
            (cid_active_to_arch, 700000),
            (cid_kill, 120000),
            (cid_del, 120000),
        ):
            tp = agy_root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            _write_jsonl(tp, [
                {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": t_recent, "content": "hi"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": t_recent, "input_tokens": tok, "cache_read_tokens": 0, "output_tokens": 100},
            ])

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_ANTIGRAVITY_DIR": str(agy_root), "AGENTHUB_DISABLE_OSASCRIPT": "1"}):
            db = data_dir / "hub.db"
            init_db(db)

            # 1-3: Initial poll skips pbtxt-archived & FTS-archived, keeps title-trap & active ones
            with patch("hub.watchdog.enqueue_compression") as mock_cmp:
                r1 = poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=True)
                assert r1["alerts"] == 1 and r1["compress_queued"] == 1, r1
                mock_cmp.assert_called_once()
                assert mock_cmp.call_args[0][0] == cid_active_to_arch

            ids1 = {s["conversation_id"] for s in list_watchdog_sessions(db=db)}
            assert cid_ann not in ids1, ids1
            assert cid_fts not in ids1, ids1
            assert cid_title_trap in ids1, ids1
            assert cid_active_to_arch in ids1, ids1
            assert cid_kill in ids1 and cid_del in ids1, ids1

            # 4 & 6: Archive cid_active_to_arch via pbtxt, mark cid_kill killed=1, delete cid_del
            (ann_dir / f"{cid_active_to_arch}.pbtxt").write_text(
                'title:"Active red window" archived:true',
                encoding="utf-8",
            )
            conn = sqlite3.connect(str(db_file))
            conn.execute("UPDATE conversation_summaries SET killed = 1 WHERE conversation_id = ?", (cid_kill,))
            conn.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (cid_del,))
            # Also set FTS archived=1 for cid_active_to_arch to test stale-FTS unarchive below
            conn.execute("INSERT INTO conversations_fts VALUES (?, -1, 1)", (cid_active_to_arch,))
            conn.commit()
            conn.close()

            with patch("hub.watchdog.enqueue_compression") as mock_cmp:
                r2 = poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=True)
                assert r2["archived"] == 3, r2
                assert r2["alerts"] == 0 and r2["compress_queued"] == 0, r2
                mock_cmp.assert_not_called()

            ids2 = {s["conversation_id"] for s in list_watchdog_sessions(db=db)}
            assert cid_active_to_arch not in ids2 and cid_kill not in ids2 and cid_del not in ids2, ids2
            assert cid_title_trap in ids2, ids2

            s_arch = get_watchdog_session(cid_active_to_arch, db=db)
            assert s_arch["archived"] is True and s_arch["is_busy"] is False, s_arch
            summary = get_watchdog_summary(db=db)
            assert summary["redCount"] == 0 and summary["topAlert"] is None, summary

            # Guard in handoff.compress_session skips archived session when manual=False
            skip_res = compress_session(cid_active_to_arch, manual=False, db=db)
            assert skip_res["ok"] is True and skip_res.get("skipped") is True and skip_res.get("reason") == "archived", skip_res

            # 5: Unarchive via annotations/*.pbtxt (remove archived:true) restores session even with stale FTS archived=1
            (ann_dir / f"{cid_active_to_arch}.pbtxt").write_text('title:"Active red window"', encoding="utf-8")
            poll_once(db=db, root=agy_root, now_dt=now_dt, allow_compress=False)
            s_restored = get_watchdog_session(cid_active_to_arch, db=db)
            assert s_restored["archived"] is False, s_restored
            assert cid_active_to_arch in {s["conversation_id"] for s in list_watchdog_sessions(db=db)}

    print("✓ v0.8 watchdog Antigravity archived/killed/deleted sync and unarchive restore passed")


def test_handoff_recent_launch_and_cross_workspace_mcp() -> None:
    from hub.db import init_db, upsert_watchdog_session
    from hub.handoff import (
        get_recent_handoff_launch,
        handoff_file_for,
        launch_handoff_to_antigravity,
        recent_launch_path,
    )
    from hub.mcp_server import _handle_tool_call

    with tempfile.TemporaryDirectory(prefix="agenthub_recent_launch_") as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir()
        db = data_dir / "hub.db"
        now_str = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        cid_alpha = "aaaa9999-0000-0000-0000-000000000001"
        cid_beta = "bbbb9999-0000-0000-0000-000000000002"
        ws_alpha = "/Users/test/Alpha"
        ws_beta = "/Users/test/Beta"

        env_patch = {
            "AGENTHUB_DATA_DIR": str(data_dir),
            "AGENTHUB_DISABLE_OPEN_APP": "1",
            "AGENTHUB_DISABLE_OSASCRIPT": "1",
            "AGENTHUB_DISABLE_WATCHDOG": "1",
        }
        with patch.dict(os.environ, env_patch):
            init_db(db)
            hp_alpha = handoff_file_for("proj-alpha", ws_alpha, cid_alpha)
            hp_alpha.parent.mkdir(parents=True, exist_ok=True)
            hp_alpha.write_text("# Alpha Handoff\n", encoding="utf-8")

            hp_beta = handoff_file_for("proj-beta", ws_beta, cid_beta)
            hp_beta.parent.mkdir(parents=True, exist_ok=True)
            hp_beta.write_text("# Beta Handoff\n", encoding="utf-8")

            upsert_watchdog_session(cid_alpha, {
                "title": "Capital Flow Tracking",
                "project_id": "proj-alpha",
                "project_name": "ProjectAlpha",
                "workspace_path": ws_alpha,
                "handoff_path": str(hp_alpha),
                "alert_level": "green",
                "context_tokens": 210000,
                "latest_step_index": 50,
                "last_modified_at": now_str,
                "compress_status": "ready",
            }, db=db)
            upsert_watchdog_session(cid_beta, {
                "title": "All-Weather Review",
                "project_id": "proj-beta",
                "project_name": "ProjectBeta",
                "workspace_path": ws_beta,
                "handoff_path": str(hp_beta),
                "alert_level": "yellow",
                "context_tokens": 160000,
                "latest_step_index": 30,
                "last_modified_at": now_str,
                "compress_status": "ready",
            }, db=db)

            res = launch_handoff_to_antigravity(cid_alpha, open_app=False, copy_prompt=False, db=db)
            assert res["ok"] is True, res
            assert res["project_name"] == "ProjectAlpha", res
            assert "ProjectAlpha" in res["tip"], res
            assert recent_launch_path().is_file()

            rec = get_recent_handoff_launch()
            assert rec is not None and rec["conversation_id"] == cid_alpha, rec
            assert get_recent_handoff_launch(max_age_sec=600, now_ts=time.time() + 700) is None

            md_alpha = _handle_tool_call("agenthub_status", {"action": "watchdog", "project_path": ws_alpha})
            assert "最近一键交接目标" in md_alpha and cid_alpha in md_alpha, md_alpha
            assert "跨工作区" not in md_alpha, md_alpha

            md_beta = _handle_tool_call("agenthub_status", {"action": "watchdog", "project_path": ws_beta})
            assert "检测到最近一键交接（跨工作区）" in md_beta, md_beta
            assert cid_alpha in md_beta and str(hp_alpha) in md_beta, md_beta
            # Beta's own session bullet is listed, and Alpha is NOT mixed into Beta's session bullets.
            session_bullets = [ln for ln in md_beta.splitlines() if ln.startswith("- ") and ("🟢" in ln or "🟡" in ln or "🔴" in ln)]
            assert any(cid_beta in ln for ln in session_bullets), session_bullets
            assert all(cid_alpha not in ln for ln in session_bullets), session_bullets

    print("✓ v0.8 handoff recent launch persistence, TTL expiry, and cross-workspace MCP warning passed")


def test_projects_discovery_and_pin_api() -> None:
    from hub.db import create_run, init_db, set_project_pinned
    from hub.projects import discover_project_directories
    from hub.server import HubHTTPServer, HubHandler, get_or_create_auth_token

    with tempfile.TemporaryDirectory(prefix="agenthub_proj_") as tmp:
        data_dir = Path(tmp) / "data"
        agy_root = Path(tmp) / "agy"
        data_dir.mkdir()
        agy_root.mkdir()
        proj_git = Path(tmp) / "AlphaGit"
        proj_plain = Path(tmp) / "BetaDocs"
        proj_ignored_wt = Path(tmp) / ".gemini" / "antigravity" / "worktrees" / "sub"
        proj_git.mkdir()
        (proj_git / ".git").mkdir()
        proj_plain.mkdir()
        proj_ignored_wt.mkdir(parents=True)
        # Put dirs outside /tmp? Override _IGNORED_PREFIXES temporarily so tempfile paths aren't filtered as /tmp
        now_str = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        _make_fake_agy_db(agy_root, [
            ("c1", "AGY Active", "", 3, now_str, json.dumps([f"file://{urllib.parse.quote(str(proj_git))}"]), "RUNNING", "p1", "", 0, 1, 0),
            ("c2", "AGY Worktree", "", 2, now_str, json.dumps([f"file://{urllib.parse.quote(str(proj_ignored_wt))}"]), "IDLE", "p2", "", 0, 0, 0),
        ])
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_ANTIGRAVITY_DIR": str(agy_root), "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}), \
             patch("hub.projects._IGNORED_PREFIXES", ("/nonexistent_tmp_sentinel",)):
            db = data_dir / "hub.db"
            init_db(db)
            create_run(kind="delegate", title="HistRun", prompt="P", agents=["zcode"], project_path=str(proj_plain), db=db)
            set_project_pinned(str(proj_plain), True, db=db)

            disc = discover_project_directories(db=db, agy_root=agy_root)
            paths = [p["path"] for p in disc["projects"]]
            assert str(proj_plain.resolve()) in paths and str(proj_git.resolve()) in paths, disc
            assert str(proj_ignored_wt.resolve()) not in paths, f"worktree dir should be filtered: {paths}"
            assert disc["projects"][0]["path"] == str(proj_plain.resolve()), "pinned dir must sort first"
            by_p = {p["path"]: p for p in disc["projects"]}
            assert by_p[str(proj_git.resolve())]["isGit"] is True
            assert by_p[str(proj_git.resolve())]["activeInAntigravity"] is True
            assert by_p[str(proj_plain.resolve())]["isGit"] is False
            assert by_p[str(proj_plain.resolve())]["pinned"] is True
            assert disc["activeAntigravityProject"] == str(proj_git.resolve())

            token = get_or_create_auth_token()
            headers = {"X-AgentHub-Token": token, "Content-Type": "application/json"}
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Auth gate check
                try:
                    urllib.request.urlopen(urllib.request.Request(f"{base}/api/projects"), timeout=5)
                    raise AssertionError("expected 401 on unauth GET /api/projects")
                except urllib.error.HTTPError as he:
                    assert he.code == 401
                with urllib.request.urlopen(urllib.request.Request(f"{base}/api/projects", headers=headers), timeout=5) as resp:
                    j = json.loads(resp.read().decode("utf-8"))
                    assert len(j["projects"]) == 2
                # Unpin via API
                req = urllib.request.Request(
                    f"{base}/api/projects/pin",
                    data=json.dumps({"path": str(proj_plain), "pinned": False}).encode("utf-8"),
                    method="POST",
                    headers=headers,
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    j2 = json.loads(resp.read().decode("utf-8"))
                    assert j2["ok"] is True
                    assert j2["projects"][0]["path"] == str(proj_git.resolve()), "active AGY should now sort ahead of unpinned history"
            finally:
                server.shutdown()
                server.server_close()

    print("✓ Project directory discovery (AGY + history + pin, worktree filter, Git badge, HTTP API) passed")


def test_priority_dispatch_routing_and_guardrails() -> None:
    from hub.db import clear_cooldown, init_db, list_budgets, list_priority_agents, set_cooldown, update_budget
    from hub.mcp_server import _handle_tool_call
    from hub.orchestrator import _resolve_priority_override, start_run
    from hub.telemetry import get_overview, rank_agents

    with tempfile.TemporaryDirectory(prefix="agenthub_prio_") as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir()
        db = data_dir / "hub.db"
        fake_snap = {
            "generatedAt": "2026-12-24T00:00:00Z",
            "agents": [
                {"id": "antigravity", "name": "Antigravity", "installed": True, "running": True, "usage": {"windows": []}},
                {"id": "zcode", "name": "ZCode", "installed": True, "running": False, "usage": {"today": {"total": 100000}}},
                {"id": "workbuddy", "name": "WorkBuddy", "installed": True, "running": False, "usage": {"today": {"total": 100000}, "windows": [{"label": "5h", "usedPercent": 90.0}]}},
                {"id": "minimax", "name": "MiniMax Code", "installed": True, "running": False, "usage": {"today": {"total": 50000}}},
                {"id": "codex", "name": "Codex", "installed": True, "running": False, "usage": {"today": {"total": 50000}}},
            ],
        }
        fake_probes = {aid: {"available": True, "version": "1.0"} for aid in ("zcode", "workbuddy", "minimax", "codex")}

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}), \
             patch("hub.telemetry.collect_native_status", return_value=fake_snap), \
             patch("hub.telemetry.probe_all_clis", return_value=fake_probes), \
             patch("hub.telemetry._cached_native_usage_map", return_value=({a["id"]: a for a in fake_snap["agents"]}, [])), \
             patch("hub.orchestrator._cached_native_usage_map", return_value=({a["id"]: a for a in fake_snap["agents"]}, [])), \
             patch("hub.telemetry.locate_cli", return_value=(["/bin/echo"], {}, "/bin/echo")), \
             patch("hub.adapters.locate_cli", return_value=(["/bin/echo"], {}, "/bin/echo")), \
             patch("hub.telemetry._zcode_is_ready", return_value=True), \
             patch("hub.adapters._zcode_is_ready", return_value=True), \
             patch("hub.orchestrator._EXECUTOR.submit"):
            init_db(db)
            # Pin workbuddy (#1, even with budget_warn 90%!) and minimax (#2)
            update_budget("workbuddy", priority_dispatch=True, db=db)
            update_budget("minimax", priority_dispatch=True, db=db)
            assert list_priority_agents(db=db) == ["workbuddy", "minimax"]

            ranked = rank_agents(task_kind="code", count=3)
            assert ranked[:2] == ["workbuddy", "minimax"], f"pinned budget_warn must beat unpinned: {ranked}"

            # Respect exclude_agents
            ranked_excl = rank_agents(task_kind="code", count=2, exclude_agents=["workbuddy"])
            assert ranked_excl[0] == "minimax" and "workbuddy" not in ranked_excl

            # Explicit MCP override promotes pinned agents
            promoted, note = _resolve_priority_override(["codex"], slot_count=1)
            assert promoted == ["workbuddy"] and "强制优先" in note, (promoted, note)

            # Strict explicit selection (default when agents are passed) protects manual pick
            r_manual = start_run(kind="delegate", prompt="hi", agents=["codex"], selection="strict", background=True)
            assert r_manual["agents"] == ["codex"], r_manual["agents"]
            # Auto selection promotes healthy pinned workbuddy
            r_auto = start_run(kind="delegate", prompt="hi", agents=["codex"], selection="auto", enforce_priority=True, background=True)
            assert r_auto["agents"] == ["workbuddy"], r_auto["agents"]
            # Strict empty intersection fails closed instead of silently rerouting
            try:
                start_run(kind="delegate", prompt="hi", agents=["codex"], exclude_agents=["codex"], selection="strict", background=True)
                assert False, "expected ValueError on empty strict intersection"
            except ValueError:
                pass

            # Cooldown bypasses pinned #1 -> uses #2 minimax and reports bypass in overview
            set_cooldown("workbuddy", "2099-01-01T00:00:00Z", "429 test", db=db)
            ranked_cd = rank_agents(task_kind="code", count=2)
            assert ranked_cd[0] == "minimax", f"cooldown pinned must auto-bypass: {ranked_cd}"
            ov = get_overview(force=False)
            wb = next(a for a in ov["agents"] if a["id"] == "workbuddy")
            assert wb["priorityDispatch"] is True and wb["priorityBypassReason"] == "冷却暂避", wb
            assert ov["routing"]["priorityBypassed"][0]["id"] == "workbuddy"

            # MCP set_priority toggle
            clear_cooldown("workbuddy", db=db)
            msg = _handle_tool_call("agenthub_status", {"action": "set_priority", "agent_id": "workbuddy", "priority": False})
            assert "取消" in msg and list_budgets(db)["workbuddy"]["priority_dispatch"] is False

    print("✓ Priority dispatch routing (multi-pin, budget_warn stickiness, cooldown bypass, MCP override, UI manual respect) passed")


def test_adaptive_timeout_liveness_and_partial() -> None:
    from hub.adapters import build_command, run_agent
    from hub.timeouts import compute_timeout_policy, parse_ps_cputime

    # 1. Policy scaling by CLI profile, effort, complexity, and preset
    p_codex_hi = compute_timeout_policy("codex", effort="high", kind="review", mode="readonly", allow_read_tools=True, prompt_chars=5000, files_count=3)
    p_wb_low = compute_timeout_policy("workbuddy", effort="low", kind="delegate", mode="readonly", allow_read_tools=False, prompt_chars=200)
    assert p_codex_hi.stream_profile == "silent_thinking" and p_wb_low.stream_profile == "streaming"
    assert p_codex_hi.first_byte_timeout_sec > p_wb_low.first_byte_timeout_sec * 2, (p_codex_hi, p_wb_low)
    assert p_codex_hi.hard_wall_timeout_sec > p_codex_hi.soft_wall_timeout_sec
    assert p_codex_hi.max_readonly_turns >= 24

    p_fast = compute_timeout_policy("codex", effort="medium", timeout_preset="fast")
    p_relax = compute_timeout_policy("codex", effort="medium", timeout_preset="relaxed")
    assert p_fast.soft_wall_timeout_sec < p_relax.soft_wall_timeout_sec

    # 2. Dynamic readonly turn/step cap wiring (no longer hardcoded 8!)
    with patch("hub.adapters.locate_cli", return_value=(["/usr/local/bin/claude"], {}, "2.1")):
        argv_c, _, _ = build_command("claude", "hi", cwd="/tmp", mode="readonly", max_readonly_turns=24)
        idx = argv_c.index("--max-turns")
        assert argv_c[idx + 1] == "24", argv_c
    with patch("hub.adapters.locate_cli", return_value=(["/usr/local/bin/mcode"], {}, "0.8")):
        argv_m, _, _ = build_command("minimax", "hi", cwd="/tmp", mode="readonly", max_readonly_turns=20)
        idx = argv_m.index("--max-steps")
        assert argv_m[idx + 1] == "20", argv_m

    # 3. cputime parser
    assert abs(parse_ps_cputime("01:23.45") - 83.45) < 1e-3
    assert abs(parse_ps_cputime("02:01:10") - 7270.0) < 1e-3
    assert abs(parse_ps_cputime("1-00:05:00") - 86700.0) < 1e-3

    # 4. Soft-wall auto-extension: fake CLI emits output past soft_wall (1.5s) and finishes cleanly before hard_wall (6s)
    with tempfile.TemporaryDirectory(prefix="agenthub_to_") as tmp:
        fake_ok = Path(tmp) / "fake_extend.py"
        fake_ok.write_text(
            "import sys, time\n"
            "for i in range(6):\n"
            "    print(f'chunk-{i}', flush=True)\n"
            "    time.sleep(0.45)\n",
            encoding="utf-8",
        )
        custom_policy = compute_timeout_policy("workbuddy", effort="medium")
        custom_policy.first_byte_timeout_sec = 5
        custom_policy.idle_timeout_sec = 5
        custom_policy.soft_wall_timeout_sec = 1
        custom_policy.hard_wall_timeout_sec = 8
        custom_policy.extend_step_sec = 2
        custom_policy.active_window_sec = 3
        phases = []
        with patch("hub.adapters.locate_cli", return_value=([sys.executable, str(fake_ok)], {}, "test")):
            res_ext = run_agent(
                "workbuddy", "test extend", cwd=tmp, timeout_policy=custom_policy,
                on_phase=lambda m: phases.append(m), record_cooldown=False,
            )
        assert res_ext.ok is True, res_ext
        assert res_ext.extensions_used >= 1, f"expected soft-wall extension: {res_ext}"
        assert any(p.get("phase") == "extended" for p in phases), phases

        # 5. Partial result preservation: fake CLI outputs >=600 chars then hangs until hard_wall (2s)
        fake_partial = Path(tmp) / "fake_partial.py"
        fake_partial.write_text(
            "import sys, time\n"
            "print('A' * 700, flush=True)\n"
            "time.sleep(10)\n",
            encoding="utf-8",
        )
        part_policy = compute_timeout_policy("workbuddy", effort="medium")
        part_policy.first_byte_timeout_sec = 5
        part_policy.idle_timeout_sec = 5
        part_policy.soft_wall_timeout_sec = 1
        part_policy.hard_wall_timeout_sec = 2
        part_policy.extend_step_sec = 1
        part_policy.active_window_sec = 2
        with patch("hub.adapters.locate_cli", return_value=([sys.executable, str(fake_partial)], {}, "test")):
            res_part = run_agent(
                "workbuddy", "test partial", cwd=tmp, timeout_policy=part_policy, record_cooldown=False,
            )
        assert res_part.timed_out is True and res_part.partial_preserved is True, res_part
        assert len(res_part.output_text) >= 700 and "已保留" in res_part.error_text, res_part

    print("✓ Adaptive timeout engine (3-factor policy, dynamic turns, cputime parser, soft extension, partial preserve) passed")


def test_watchdog_300k_400k_migration_and_quota_accuracy() -> None:
    from hub.db import get_watchdog_config, init_db, update_budget, update_watchdog_config
    from hub.server import HubHandler, HubHTTPServer, get_or_create_auth_token
    from hub.telemetry import compute_agent_quota, compute_effective_tokens

    with tempfile.TemporaryDirectory(prefix="agenthub_quota_") as tmp:
        data_dir = Path(tmp) / "data"
        data_dir.mkdir()
        db = data_dir / "hub.db"

        # 1. One-time migration from legacy 300K/500K -> 300K/400K, preserving later manual overrides
        conn = sqlite3.connect(str(db))
        conn.execute(
            """CREATE TABLE watchdog_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL DEFAULT 1,
                poll_interval_sec INTEGER NOT NULL DEFAULT 3,
                yellow_tokens INTEGER NOT NULL DEFAULT 300000,
                red_tokens INTEGER NOT NULL DEFAULT 500000,
                yellow_avg_latency_sec INTEGER NOT NULL DEFAULT 45,
                red_step_latency_sec INTEGER NOT NULL DEFAULT 90,
                yellow_inflight_sec INTEGER NOT NULL DEFAULT 60,
                red_inflight_sec INTEGER NOT NULL DEFAULT 110,
                auto_compress INTEGER NOT NULL DEFAULT 1,
                compressor_agent TEXT NOT NULL DEFAULT 'zcode',
                compressor_model TEXT NOT NULL DEFAULT '',
                notify_enabled INTEGER NOT NULL DEFAULT 1,
                notify_yellow INTEGER NOT NULL DEFAULT 0,
                notify_red INTEGER NOT NULL DEFAULT 1,
                notify_cooldown_min INTEGER NOT NULL DEFAULT 20,
                archive_after_days INTEGER NOT NULL DEFAULT 3,
                updated_at TEXT NOT NULL
            )"""
        )
        conn.execute("INSERT INTO watchdog_config (id, yellow_tokens, red_tokens, updated_at) VALUES (1, 300000, 500000, '2026-12-23T00:00:00Z')")
        conn.commit()
        conn.close()
        init_db(db)
        cfg = get_watchdog_config(db=db)
        assert cfg["yellow_tokens"] == 300000 and cfg["red_tokens"] == 400000, cfg
        update_watchdog_config(db=db, red_tokens=500000)
        # Re-running init_db must NOT clobber the user's explicit override back to 400K
        init_db(db)
        assert get_watchdog_config(db=db)["red_tokens"] == 500000

        # 2. Codex expired resetsAt window auto-resets to 100% remaining
        now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
        q_codex = compute_agent_quota(
            "codex",
            {},
            [{"label": "5 小时额度", "usedPercent": 90.0, "resetsAt": "2026-12-25T09:00:00Z"}],
            {},
            now=now,
        )
        assert q_codex["source"] == "official" and q_codex["remainingPercent"] == 100.0, q_codex

        # 3. WorkBuddy calendar-month credits + calibration anchor delta tracking
        wb_usage = {
            "today": {"credits": 580.0},
            "week": {"credits": 1200.0},
            "month": {"credits": 3200.0},
            "calendarMonth": {"credits": 2400.0},
            "all": {"credits": 3200.0},
        }
        q_wb = compute_agent_quota("workbuddy", wb_usage, [], {"quota_preset": "max-5000"}, now=now)
        assert q_wb["used"] == 2400.0 and q_wb["remaining"] == 2600.0 and q_wb["remainingPercent"] == 52.0, q_wb

        q_wb_cal = compute_agent_quota(
            "workbuddy",
            {"today": {"credits": 680.0}, "all": {"credits": 3300.0}},
            [],
            {
                "quota_preset": "max-5000",
                "calibration": {
                    "mode": "credits",
                    "anchor_at": "2026-12-25T08:00:00Z",
                    "anchor_remaining": 1800.0,
                    "anchor_limit": 5000.0,
                    "baseline_all_credits": 3200.0,
                },
            },
            now=now,
        )
        assert q_wb_cal["source"] == "calibrated" and q_wb_cal["remaining"] == 1700.0 and q_wb_cal["remainingPercent"] == 34.0, q_wb_cal

        # 4. MiniMax weighted dual-window (cache 0.1x, output 4x) + active 429 override
        mm_usage = {
            "fiveHour": {"calls": 100, "input": 1_000_000, "cached": 40_000_000, "cacheWrite": 0, "output": 500_000, "total": 41_500_000},
            "week": {"calls": 400, "input": 3_000_000, "cached": 120_000_000, "cacheWrite": 0, "output": 1_500_000, "total": 124_500_000},
            "all": {"calls": 400, "input": 3_000_000, "cached": 120_000_000, "cacheWrite": 0, "output": 1_500_000, "total": 124_500_000},
        }
        # Effective 5h = 1M + 4M + 2M = 7M (vs 25M std limit -> 28% used, NOT 100%!)
        assert abs(compute_effective_tokens(mm_usage["fiveHour"]) - 7_000_000.0) < 1.0
        q_mm = compute_agent_quota("minimax", mm_usage, [], {"quota_preset": "std-8e"}, now=now, signals={})
        assert q_mm["remainingPercent"] == 72.0 and len(q_mm["windows"]) == 2, q_mm

        q_mm_429 = compute_agent_quota(
            "minimax", mm_usage, [], {"quota_preset": "std-8e"}, now=now,
            signals={"hasSignal": True, "within5h": True, "activeBlock": True, "localTimeText": "11:35"},
        )
        assert q_mm_429["source"] == "observed_limit" and q_mm_429["remainingPercent"] == 0.0, q_mm_429

        # 5. ZCode auto-detected tier selects Pro preset when no explicit preset is set
        zc_usage = {
            "fiveHour": {"calls": 20, "input": 1_000_000, "cached": 10_000_000, "cacheWrite": 0, "output": 500_000, "total": 11_500_000},
            "week": {"calls": 50, "input": 3_000_000, "cached": 30_000_000, "cacheWrite": 0, "output": 1_000_000, "total": 34_000_000},
        }
        q_zc = compute_agent_quota("zcode", zc_usage, [], {}, now=now, signals={"detectedTier": "pro"})
        assert q_zc["presetId"] == "std-28e" and q_zc["detectedTier"] == "pro", q_zc

        # 6. Custom limit overrides preset, while pure preset switch clears stale custom limit
        q_custom = compute_agent_quota("workbuddy", wb_usage, [], {"quota_preset": "max-5000", "monthly_credit_limit": 10000.0}, now=now)
        assert q_custom["source"] == "custom" and q_custom["limit"] == 10000.0, q_custom

        # 7. HTTP POST /api/budgets/<id>/calibrate (auth + credits + percent auto-learning + clear)
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(data_dir), "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1", "AGENTHUB_DISABLE_LOCAL_QUOTA_SIGNALS": "1"}):
            token = get_or_create_auth_token()
            fake_snap = {
                "generatedAt": now.isoformat().replace("+00:00", "Z"),
                "agents": [
                    {"id": "workbuddy", "name": "WorkBuddy", "installed": True, "running": False, "usage": wb_usage},
                    {"id": "minimax", "name": "MiniMax", "installed": True, "running": False, "usage": mm_usage},
                ],
            }
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def req(method, path, body=None, auth=True):
                    hdrs = {"Content-Type": "application/json"}
                    if auth:
                        hdrs["X-AgentHub-Token"] = token
                    data = json.dumps(body).encode("utf-8") if body is not None else None
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=hdrs)
                    with urllib.request.urlopen(r, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                # Unauth rejected
                try:
                    req("POST", "/api/budgets/workbuddy/calibrate", {"mode": "credits", "remaining": 1500}, auth=False)
                    raise AssertionError("expected 401")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 401

                with patch("hub.telemetry.collect_native_status", return_value=fake_snap), \
                     patch("hub.telemetry.probe_all_clis", return_value={}):
                    # Credits calibrate
                    r1 = req("POST", "/api/budgets/workbuddy/calibrate", {"mode": "credits", "remaining": 1500, "limit": 5000})
                    assert r1["ok"] and r1["quota"]["source"] == "calibrated" and r1["quota"]["remaining"] == 1500.0, r1

                    # Pure preset switch clears custom limit
                    update_budget("workbuddy", monthly_credit_limit=9999.0, db=db)
                    rp = req("POST", "/api/budgets/workbuddy", {"quota_preset": "pro-2000"})
                    assert rp["ok"] and rp["budget"]["monthly_credit_limit"] == 0.0, rp

                    # Clear calibration
                    rc = req("POST", "/api/budgets/workbuddy/calibrate", {"clear": True})
                    assert rc["ok"] and rc["quota"]["source"] == "estimated", rc

                    # Percent calibrate + implied capacity learning on recalibration
                    p1 = req("POST", "/api/budgets/minimax/calibrate", {"mode": "percent", "window": "fiveHour", "remaining_percent": 80})
                    assert p1["ok"] and p1["quota"]["source"] == "calibrated", p1
                    fake_snap_later = {
                        "generatedAt": now.isoformat().replace("+00:00", "Z"),
                        "agents": [
                            {"id": "minimax", "name": "MiniMax", "installed": True, "running": False, "usage": {
                                **mm_usage,
                                "all": {"calls": 500, "input": 8_000_000, "cached": 120_000_000, "cacheWrite": 0, "output": 2_750_000, "total": 130_750_000},
                            }},
                        ],
                    }
                    with patch("hub.telemetry.collect_native_status", return_value=fake_snap_later):
                        p2 = req("POST", "/api/budgets/minimax/calibrate", {"mode": "percent", "window": "fiveHour", "remaining_percent": 30})
                        assert p2["ok"] and p2["budget"]["calibration"].get("learned_window_capacity", 0) > 0, p2
            finally:
                server.shutdown()
                server.server_close()

    print("✓ Watchdog 300K/400K migration, Codex expired reset, WorkBuddy/MiniMax/ZCode quota accuracy & calibration API passed")


def test_minimax_advisor_mode_and_quota_wake() -> None:
    """Tests MiniMax Advisor Mode (+advisor / --advisor / API / MCP) and quota-auto-resume/wake recovery."""
    import http.client
    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch

    import hub.adapters as adapters_mod
    import hub.mcp_server as mcp_mod
    import hub.pricing as pricing_mod
    import hub.quota_signals as qs_mod
    import hub.server as server_mod
    import hub.telemetry as tel_mod
    from hub.db import init_db, update_budget

    with tempfile.TemporaryDirectory() as tmp:
        fake_home = Path(tmp) / "home"
        mm_dir = fake_home / ".minimax"
        mm_log_dir = mm_dir / "v2" / "observability" / "logs"
        mm_log_dir.mkdir(parents=True, exist_ok=True)
        (mm_dir / "config.yaml").write_text(
            "\n".join([
                "provider:",
                "  minimax:",
                "    options:",
                "      apiKey: should-never-be-read-secret",
                "    models:",
                "      MiniMax-M4:",
                "        name: M4",
                "      DeepSeek-Flash:",
                "        name: DeepSeek-Flash-1214",
                "defaultModel: minimax/DeepSeek-Flash",
                "defaultModelThinking:",
                "  effort: xhigh",
                "advisor:",
                "  enabled: true",
                "  mode: tool",
                "defaultAdvisor:",
                "  enabled: true",
                "  model: minimax/MiniMax-M4",
                "  thinking:",
                "    effort: max",
            ]),
            encoding="utf-8",
        )

        # 1) Catalog parsing (respects advisor/defaultAdvisor & skips secrets)
        with patch.object(Path, "home", return_value=fake_home):
            cat = adapters_mod._load_minimax_catalog()
            assert cat["supportsAdvisor"] is True, cat
            assert cat["defaultModel"] == "minimax/DeepSeek-Flash", cat
            assert cat["defaultEffort"] == "xhigh", cat
            assert cat["defaultAdvisor"] == "minimax/MiniMax-M4", cat
            assert "should-never-be-read" not in json.dumps(cat)

            # Reset model catalog cache for clean spec parsing against fake_home
            old_cat = adapters_mod._CATALOG_CACHE
            adapters_mod._CATALOG_CACHE = (0.0, {})
            try:
                # 2) Spec parsing (backward-compat 3-tuple + full 4-tuple + aliases)
                assert adapters_mod.parse_model_spec("minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4") == (
                    "minimax/DeepSeek-Flash", "xhigh", ""
                )
                assert adapters_mod.parse_model_spec_full("minimax", "ds$xhigh+m4") == (
                    "minimax/DeepSeek-Flash", "xhigh", "", "minimax/MiniMax-M4"
                )
                assert adapters_mod.normalize_model_spec("minimax", "ds", effort="xhigh", advisor="m4") == (
                    "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4"
                )
                assert adapters_mod.normalize_model_spec("minimax", "minimax/DeepSeek-Flash$xhigh+off") == (
                    "minimax/DeepSeek-Flash$xhigh+off"
                )
                assert adapters_mod.normalize_model_spec(
                    "minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", advisor=""
                ) == "minimax/DeepSeek-Flash$xhigh"

                # Merge keeps existing advisor when only changing effort or execution model
                assert adapters_mod.merge_model_spec_update(
                    "minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", effort="high"
                ) == "minimax/DeepSeek-Flash$high+minimax/MiniMax-M4"
                assert adapters_mod.merge_model_spec_update(
                    "minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", advisor="off", has_advisor=True
                ) == "minimax/DeepSeek-Flash$xhigh+off"
                assert adapters_mod.merge_model_spec_update(
                    "minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", model="minimax/MiniMax-M3"
                ) == "minimax/MiniMax-M3$xhigh+minimax/MiniMax-M4" or adapters_mod.merge_model_spec_update(
                    "minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", model="minimax/MiniMax-M3"
                ) == "minimax/MiniMax-M3+minimax/MiniMax-M4"

                # 3) get_agent_models_info exposes advisor fields
                info_def = adapters_mod.get_agent_models_info("minimax", "")
                assert info_def["supportsAdvisor"] is True
                assert info_def["currentAdvisor"] == "minimax/MiniMax-M4"
                assert info_def["currentSpec"] == "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", info_def

                # 4) build_command emits --advisor when set, --advisor off when disabled, omitted when empty
                with patch("hub.adapters.locate_cli", return_value=(["/usr/bin/mcode"], {}, "mcode")):
                    argv_on, _, _ = adapters_mod.build_command(
                        "minimax", "hi", cwd="/tmp", mode="readonly",
                        model="minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4",
                    )
                    assert "--model" in argv_on and argv_on[argv_on.index("--model") + 1] == "minimax/DeepSeek-Flash", argv_on
                    assert "--effort" in argv_on and argv_on[argv_on.index("--effort") + 1] == "xhigh", argv_on
                    assert "--advisor" in argv_on and argv_on[argv_on.index("--advisor") + 1] == "minimax/MiniMax-M4", argv_on

                    argv_off, _, _ = adapters_mod.build_command(
                        "minimax", "hi", cwd="/tmp", mode="readonly",
                        model="minimax/DeepSeek-Flash$xhigh+off",
                    )
                    assert "--advisor" in argv_off and argv_off[argv_off.index("--advisor") + 1] == "off", argv_off

                    argv_def, _, _ = adapters_mod.build_command(
                        "minimax", "hi", cwd="/tmp", mode="readonly",
                        model="minimax/DeepSeek-Flash$xhigh",
                    )
                    assert "--advisor" not in argv_def, argv_def

                # 5) pricing strips +advisor suffix before rate lookup
                assert pricing_mod._strip_model_spec("minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4") == "minimax/deepseek-flash"
                rate, rkey = pricing_mod._lookup_rate("minimax", "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4")
                assert rkey == "minimax/deepseek-flash" and rate[0] == 0.2, (rate, rkey)

                # 6) quota_signals detects quota-auto-resume/wake status=200 after 429 and lifts 5h cap
                local_now = datetime.now().astimezone()
                t429 = local_now - timedelta(minutes=30)
                twake = local_now - timedelta(minutes=5)
                log_429 = mm_log_dir / f"runtime-{t429.strftime('%Y%m%d%H')}.log"
                log_wake = mm_log_dir / f"runtime-{twake.strftime('%Y%m%d%H')}.log"
                log_429.write_text(
                    f"[{t429.strftime('%H:%M:%S')}.100] WARN: [] llm_request_failed response_status=429 usage_limit\n",
                    encoding="utf-8",
                )
                if log_wake == log_429:
                    with open(log_wake, "a", encoding="utf-8") as fh:
                        fh.write(f"[{twake.strftime('%H:%M:%S')}.200] INFO: [x] http POST /mavis/api/quota-auto-resume/wake status=200 durationMs=3\n")
                else:
                    log_wake.write_text(
                        f"[{twake.strftime('%H:%M:%S')}.200] INFO: [x] http POST /mavis/api/quota-auto-resume/wake status=200 durationMs=3\n",
                        encoding="utf-8",
                    )

                qs_mod._CACHE.clear()
                sig = qs_mod.get_minimax_limit_signal(
                    home=fake_home,
                    now=local_now.astimezone(timezone.utc),
                    last_used_iso=(t429 - timedelta(minutes=2)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                )
                assert sig["hasSignal"] is True, sig
                assert sig["within5h"] is True, sig
                assert sig["resumedAfter429"] is True, sig
                assert sig["activeBlock"] is False, sig
                assert sig["resumeLocalTimeText"] == twake.strftime("%H:%M"), sig

                mm_usage = {
                    "fiveHour": {"calls": 400, "input": 3_000_000, "cached": 30_000_000, "cacheWrite": 0, "output": 1_000_000, "total": 34_000_000},
                    "week": {"calls": 1000, "input": 8_000_000, "cached": 100_000_000, "cacheWrite": 0, "output": 3_000_000, "total": 111_000_000},
                    "all": {"calls": 1000, "input": 8_000_000, "cached": 100_000_000, "cacheWrite": 0, "output": 3_000_000, "total": 111_000_000},
                }
                q_woken = tel_mod.compute_agent_quota("minimax", mm_usage, [], {"quota_preset": "std-8e"}, now=local_now.astimezone(timezone.utc), signals=sig)
                assert q_woken["source"] == "estimated", q_woken
                # 5h weighted = 3M + 3M + 4M = 10M out of 25M -> 60% remaining (NOT capped near 4.8%)
                assert q_woken["remainingPercent"] == 60.0, q_woken
                assert "唤醒恢复" in q_woken["basisNote"], q_woken

                # Calibration newer than an active 429 is NOT overridden by observed_limit
                sig_blocked = {
                    "hasSignal": True,
                    "last429At": t429.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                    "within5h": True,
                    "activeBlock": True,
                    "resumedAfter429": False,
                    "localTimeText": t429.strftime("%H:%M"),
                }
                q_cal = tel_mod.compute_agent_quota(
                    "minimax", mm_usage, [],
                    {
                        "quota_preset": "std-8e",
                        "calibration": {
                            "mode": "percent",
                            "window": "fiveHour",
                            "anchor_at": twake.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                            "anchor_remaining": 90.0,
                            "baseline_all_effective": 30_000_000.0,
                        },
                    },
                    now=local_now.astimezone(timezone.utc),
                    signals=sig_blocked,
                )
                assert q_cal["source"] == "calibrated" and q_cal["remainingPercent"] >= 80.0, q_cal

                # 7) HTTP /api/budgets/minimax + MCP set_model advisor roundtrip
                db = Path(tmp) / "hub.db"
                old_env = os.environ.get("AGENTHUB_DATA_DIR")
                os.environ["AGENTHUB_DATA_DIR"] = tmp
                try:
                    init_db(db)
                    update_budget("minimax", default_model="minimax/MiniMax-M4$max", db=db)
                    token = server_mod.get_or_create_auth_token()
                    server = server_mod.HubHTTPServer(("127.0.0.1", 0), server_mod.HubHandler)
                    port = server.server_address[1]
                    t = threading.Thread(target=server.serve_forever, daemon=True)
                    t.start()
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        conn.request(
                            "POST",
                            "/api/budgets/minimax",
                            body=json.dumps({"model": "minimax/DeepSeek-Flash", "effort": "xhigh", "advisor": "minimax/MiniMax-M4"}),
                            headers={"Content-Type": "application/json", "X-AgentHub-Token": token},
                        )
                        resp = json.loads(conn.getresponse().read().decode("utf-8"))
                        conn.close()
                        assert resp["ok"] is True, resp
                        assert resp["models"]["currentModel"] == "minimax/DeepSeek-Flash", resp
                        assert resp["models"]["currentEffort"] == "xhigh", resp
                        assert resp["models"]["currentAdvisor"] == "minimax/MiniMax-M4", resp
                        assert resp["models"]["currentSpec"] == "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4", resp

                        # MCP set_model advisor off
                        mcp_out = mcp_mod._handle_tool_call("agenthub_status", {
                            "action": "set_model",
                            "agent_id": "minimax",
                            "advisor": "off",
                        })
                        assert "+off" in mcp_out, mcp_out
                    finally:
                        server.shutdown()
                        server.server_close()
                finally:
                    if old_env is None:
                        os.environ.pop("AGENTHUB_DATA_DIR", None)
                    else:
                        os.environ["AGENTHUB_DATA_DIR"] = old_env
            finally:
                adapters_mod._CATALOG_CACHE = old_cat

    print("✓ MiniMax advisor mode (+advisor, --advisor, API/MCP) and quota wake recovery passed")


def test_watchdog_headless_notification_guard() -> None:
    """Ensures BSD pgrep includes ancestors (-a) and osascript alerts are opt-in only."""
    from types import SimpleNamespace
    from unittest.mock import patch

    import hub.watchdog as wd

    orig_cache = wd._APP_RUNNING_CACHE
    try:
        # 1. Verify _is_desktop_app_running passes -a so macOS BSD pgrep sees ancestor AgentHub.
        wd._APP_RUNNING_CACHE = (0.0, False)
        with patch.object(wd.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as mock_run:
            assert wd._is_desktop_app_running() is True
            mock_run.assert_called_once()
            args = mock_run.call_args[0][0]
            assert args == ["pgrep", "-a", "-x", "AgentHub"], args

        # 2. Default off when AGENTHUB_ENABLE_OSASCRIPT is unset.
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("AGENTHUB_ENABLE_OSASCRIPT", "AGENTHUB_DISABLE_OSASCRIPT")
        }
        with patch.dict(os.environ, clean_env, clear=True), \
             patch.object(wd, "_is_desktop_app_running", return_value=False), \
             patch.object(wd.subprocess, "run") as mock_run:
            wd._send_headless_macos_notification("t", "s", "b")
            mock_run.assert_not_called()

        # 3. Explicitly disabled wins even when AGENTHUB_ENABLE_OSASCRIPT=1.
        with patch.dict(os.environ, {**clean_env, "AGENTHUB_ENABLE_OSASCRIPT": "1", "AGENTHUB_DISABLE_OSASCRIPT": "1"}, clear=True), \
             patch.object(wd, "_is_desktop_app_running", return_value=False), \
             patch.object(wd.subprocess, "run") as mock_run:
            wd._send_headless_macos_notification("t", "s", "b")
            mock_run.assert_not_called()

        # 4. Suppressed when desktop AgentHub.app is running even if opted in.
        with patch.dict(os.environ, {**clean_env, "AGENTHUB_ENABLE_OSASCRIPT": "1"}, clear=True), \
             patch.object(wd, "_is_desktop_app_running", return_value=True), \
             patch.object(wd.subprocess, "run") as mock_run:
            wd._send_headless_macos_notification("t", "s", "b")
            mock_run.assert_not_called()

        # 5. Fires osascript only when opted in and desktop app is not running.
        with patch.dict(os.environ, {**clean_env, "AGENTHUB_ENABLE_OSASCRIPT": "1"}, clear=True), \
             patch.object(wd, "_is_desktop_app_running", return_value=False), \
             patch.object(wd.subprocess, "run") as mock_run:
            wd._send_headless_macos_notification("t", "s", "b")
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            assert cmd[0] == "osascript" and cmd[1] == "-", cmd
    finally:
        wd._APP_RUNNING_CACHE = orig_cache

    print("✓ Watchdog headless notification guard (-a pgrep + opt-in osascript) passed")


def test_v09_logging_migrations_and_runtime() -> None:
    from hub import VERSION
    from hub.db import init_db, with_write_retry
    from hub.logging_util import collect_diagnostics, export_diagnostics_file, get_logger, log_file_path, redact_log_text
    from hub.server import HubHandler, HubHTTPServer, get_or_create_auth_token, runtime_info_path

    assert VERSION == "0.10.1", VERSION
    assert "[REDACTED_API_KEY]" in redact_log_text("key sk-1234567890abcdefghijklmnop failed")
    with tempfile.TemporaryDirectory(prefix="agenthub_v09_log_") as tmp:
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp, "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_PROACTIVE": "1"}):
            db_file = Path(tmp) / "hub.db"
            init_db(db_file)
            # Re-init must stay idempotent with migrations 1..5
            init_db(db_file)
            conn = sqlite3.connect(str(db_file))
            versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
            conn.close()
            assert versions == [1, 2, 3, 4, 5], versions

            calls = [0]
            def flaky() -> str:
                calls[0] += 1
                if calls[0] < 2:
                    raise sqlite3.OperationalError("database is locked")
                return "ok"
            assert with_write_retry(flaky, retries=3, base_delay=0.01) == "ok" and calls[0] == 2

            lg = get_logger("test")
            lg.warning("token leaked Bearer eyJhbGciOiJIUzI1NiJ9.abcdefghijklmno.pqrstuvwxyz")
            log_text = log_file_path().read_text(encoding="utf-8")
            assert "[REDACTED_TOKEN]" in log_text or "[REDACTED_JWT]" in log_text, log_text
            assert "abcdefghijklmno" not in log_text, log_text

            diag = collect_diagnostics(db=db_file)
            assert diag["version"] == "0.10.1" and diag["dbCounts"]["schema_migrations"] == 5
            exp = export_diagnostics_file(db=db_file)
            assert exp["ok"] is True and Path(exp["path"]).is_file()

            # runtime.json lifecycle + DELETE auth gate + /api/diagnostics
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            rt_path = runtime_info_path()
            assert rt_path.is_file()
            rt = json.loads(rt_path.read_text(encoding="utf-8"))
            assert rt["version"] == "0.10.1" and rt["pid"] == os.getpid()
            port = server.server_address[1]
            token = get_or_create_auth_token()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                try:
                    urllib.request.urlopen(urllib.request.Request(f"{base}/api/memory/missing", method="DELETE"), timeout=5)
                    raise AssertionError("expected 401 on unauth DELETE")
                except urllib.error.HTTPError as he:
                    assert he.code == 401
                with urllib.request.urlopen(urllib.request.Request(f"{base}/api/diagnostics", headers={"X-AgentHub-Token": token}), timeout=5) as resp:
                    d = json.loads(resp.read().decode("utf-8"))
                    assert d["version"] == "0.10.1"
            finally:
                server.shutdown()
                server.server_close()
            assert not rt_path.exists(), "runtime.json should be cleaned on shutdown"
    print("✓ v0.9 logging redaction, schema_migrations, busy retry, runtime.json, and DELETE auth gate passed")


def test_v09_companion_economy_memory_proactive() -> None:
    from datetime import datetime, timedelta, timezone
    from hub.adapters import AgentExecutionResult
    from hub.companion import (
        classify_mode,
        delete_thread,
        get_companion_config,
        get_thread,
        list_threads,
        pick_economy_target,
        send_message,
        sync_run_completion,
        update_companion_config,
    )
    from hub.db import init_db
    from hub.memory import clear_all_memories, delete_memory, index_all_memories, memory_stats, search_memories
    from hub.proactive import act_on_insight, generate_proactive_insights, list_insights

    assert classify_mode("解释一下装饰器") == "chat"
    assert classify_mode("帮我后台慢慢调研一下竞品") == "background"
    assert classify_mode("短句", explicit_mode="loop") == "loop"

    with tempfile.TemporaryDirectory(prefix="agenthub_v09_comp_") as tmp:
        fake_home = Path(tmp) / "home"
        fake_data = Path(tmp) / "data"
        fake_home.mkdir()
        fake_data.mkdir()
        db_file = fake_data / "hub.db"

        # Seed synthetic transcripts across Claude, Codex, WorkBuddy, Antigravity (including a secret & corrupt JSONL)
        now = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
        old_ts = (now - timedelta(days=3)).timestamp()
        old_iso = (now - timedelta(days=3)).isoformat().replace("+00:00", "Z")

        cl_dir = fake_home / ".claude" / "projects" / "-Users-demo-alpha"
        cl_dir.mkdir(parents=True)
        (cl_dir / "s1.jsonl").write_text(
            "\n".join([
                "{corrupt json line",
                json.dumps({"type": "user", "sessionId": "cl-1", "cwd": "/Users/demo/alpha", "message": {"content": "修复 timeout 重连问题 key sk-secret1234567890abcdef"}}),
                json.dumps({"type": "assistant", "sessionId": "cl-1", "message": {"content": "Traceback error: connection timed out\nTODO: 补齐重连测试"}}),
            ]) + "\n",
            encoding="utf-8",
        )
        os.utime(cl_dir / "s1.jsonl", (old_ts, old_ts))

        cx_dir = fake_home / ".codex" / "sessions"
        cx_dir.mkdir(parents=True)
        (cx_dir / "rollout-1.jsonl").write_text(
            "\n".join([
                json.dumps({"type": "session_meta", "payload": {"id": "cx-1", "cwd": "/Users/demo/alpha"}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "优化 alpha 模块超时"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "text", "text": "Traceback error: connection timed out"}]}}),
            ]) + "\n",
            encoding="utf-8",
        )
        os.utime(cx_dir / "rollout-1.jsonl", (old_ts, old_ts))

        wb_dir = fake_home / ".workbuddy" / "projects" / "secret-proj"
        wb_dir.mkdir(parents=True)
        (wb_dir / "w1.jsonl").write_text(
            json.dumps({"cwd": "/Users/demo/secret-proj", "message": {"role": "user", "content": "不要索引这个项目"}}) + "\n",
            encoding="utf-8",
        )

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(fake_data), "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_PROACTIVE": "1"}):
            init_db(db_file)
            cfg = update_companion_config(
                memory_exclude_projects=["secret-proj"],
                daily_budget_usd=0.50,
                proactive_max_per_day=3,
                quiet_hours_start=2,
                quiet_hours_end=3,
                db=db_file,
            )
            assert cfg["memory_exclude_projects"] == ["secret-proj"]

            # 1. Cross-agent memory index + redaction + exclusion
            idx_res = index_all_memories(home=fake_home, db=db_file)
            assert idx_res["ok"] is True and idx_res["total"] >= 2, idx_res
            hits = search_memories("alpha", db=db_file)
            assert len(hits) >= 2, hits
            tok_hits = search_memories("timeout", db=db_file)
            assert len(tok_hits) >= 1
            assert all("sk-secret1234567890abcdef" not in (h["summary_text"] + h["title"]) for h in tok_hits)
            assert not search_memories("不要索引", db=db_file)

            # Force memory entry timestamps back 3 days for forgotten_thread detector
            conn = sqlite3.connect(str(db_file))
            conn.execute("UPDATE memory_entries SET session_updated_at = ?", (old_iso,))
            conn.commit()
            conn.close()

            # 2. Economy router favors ollama (0.0) over minimax (0.25) over claude (1.4)
            with patch("hub.companion.locate_cli", side_effect=lambda aid: (["bin"], {}, "bin") if aid in ("ollama", "minimax", "claude") else None), \
                 patch("hub.companion._zcode_is_ready", return_value=True), \
                 patch("hub.companion._cached_native_usage_map", return_value=({}, [])):
                econ_local = pick_economy_target(cfg, db=db_file)
                assert econ_local["agent_id"] == "ollama" and econ_local["est_usd_per_1m"] == 0.0, econ_local
            with patch("hub.companion.locate_cli", side_effect=lambda aid: (["bin"], {}, "bin") if aid in ("minimax", "claude") else None), \
                 patch("hub.companion._cached_native_usage_map", return_value=({}, [])):
                econ_cloud = pick_economy_target(cfg, db=db_file)
                assert econ_cloud["agent_id"] == "minimax" and "Flash" in econ_cloud["model_spec"], econ_cloud

            # 3. Companion quick chat (mocked runner) + thread CRUD + budget cap
            def fake_runner(aid, prompt, **kw):
                return AgentExecutionResult(aid, True, 0, "已帮你汇总：待办 1 项。", "", 40, "cmd")

            with patch("hub.companion.locate_cli", return_value=(["bin"], {}, "bin")), \
                 patch("hub.companion._zcode_is_ready", return_value=True), \
                 patch("hub.companion._cached_native_usage_map", return_value=({}, [])):
                chat_res = send_message("帮我汇总一下 timeout 的问题", mode="chat", sync=True, runner=fake_runner, db=db_file)
                assert chat_res["ok"] is True and chat_res["mode"] == "chat"
                assert len(chat_res["memory_refs"]) >= 1
                tid = chat_res["thread_id"]
                assert get_thread(tid, db=db_file) is not None
                assert len(list_threads(db=db_file)) == 1

                # Background dispatch mock + completion sync
                with patch("hub.orchestrator.start_run", return_value={"id": "run_bg1", "status": "queued"}):
                    bg_res = send_message("后台慢慢整理 alpha", mode="background", db=db_file)
                    assert bg_res["ok"] is True and bg_res["run_id"] == "run_bg1"
                sync_run_completion("run_bg1", "succeeded", "整理完成报告", db=db_file)
                th_after = get_thread(bg_res["thread_id"], db=db_file)
                assert any("整理完成报告" in m["content"] for m in th_after["messages"])

                # Budget cap enforcement (paid cloud candidates blocked when budget exceeded)
                update_companion_config(daily_budget_usd=0.001, db=db_file)
                conn = sqlite3.connect(str(db_file))
                conn.execute("UPDATE companion_messages SET est_cost_usd = 0.01 WHERE role = 'assistant'")
                conn.commit()
                conn.close()
                with patch("hub.companion.locate_cli", side_effect=lambda aid: (["bin"], {}, "bin") if aid in ("minimax", "zcode") else None):
                    blocked = send_message("再问一句", mode="chat", sync=True, runner=fake_runner, db=db_file)
                    assert blocked["ok"] is False and blocked.get("budget_exceeded") is True, blocked
                update_companion_config(daily_budget_usd=0.50, db=db_file)

            # 4. Proactive reflection detectors + dedup + feedback suppression + dispatch
            fake_ov = {"agents": [
                {"id": "claude", "costEstimate": {"weekUSD": 1.8}},
                {"id": "minimax", "costEstimate": {"weekUSD": 0.2}},
            ]}
            gen = generate_proactive_insights(manual=True, use_llm=False, now_dt=now, overview=fake_ov, db=db_file)
            cats = {i["category"] for i in gen["created"]}
            assert "forgotten_thread" in cats and "recurring_pitfall" in cats and "cross_agent_link" in cats, cats

            # Deduplication: second run produces 0 duplicates
            gen2 = generate_proactive_insights(manual=True, use_llm=False, now_dt=now, overview=fake_ov, db=db_file)
            assert len(gen2["created"]) == 0, gen2

            first_id = gen["created"][0]["id"]
            with patch("hub.companion.locate_cli", return_value=(["bin"], {}, "bin")), \
                 patch("hub.companion._zcode_is_ready", return_value=True), \
                 patch("hub.companion._cached_native_usage_map", return_value=({}, [])), \
                 patch("hub.orchestrator.start_run", return_value={"id": "run_pi1", "status": "queued"}):
                disp = act_on_insight(first_id, "dispatch", db=db_file)
                assert disp["ok"] is True and disp["insight"]["status"] == "acted"

            assert delete_thread(tid, db=db_file)["ok"] is True
            assert delete_memory(hits[0]["id"], db=db_file)["ok"] is True
            clear_all_memories(db=db_file)
            assert memory_stats(db=db_file)["total"] == 0
    print("✓ v0.9 economy router, companion chat/bg, cross-agent memory redaction/FTS5, and proactive insights passed")


def dump_contract_fixture(out_path: str) -> int:
    """Emits a deterministic real-Python contract JSON bundle for Swift `--contract-test`."""
    from hub.companion import get_companion_config, list_threads, pick_economy_target, send_message
    from hub.adapters import AgentExecutionResult
    from hub.db import init_db
    from hub.memory import memory_stats, search_memories
    from hub.proactive import generate_proactive_insights, list_insights
    from hub.telemetry import get_overview

    with tempfile.TemporaryDirectory(prefix="agenthub_contract_") as tmp:
        db_file = Path(tmp) / "hub.db"
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp, "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_PROACTIVE": "1"}):
            init_db(db_file)
            with patch("hub.companion.locate_cli", return_value=(["bin"], {}, "bin")), \
                 patch("hub.companion._zcode_is_ready", return_value=True), \
                 patch("hub.companion._cached_native_usage_map", return_value=({}, [])):
                cfg = get_companion_config(db=db_file)
                econ = pick_economy_target(cfg, db=db_file)
                send_message(
                    "contract check",
                    mode="chat",
                    sync=True,
                    runner=lambda a, p, **kw: AgentExecutionResult(a, True, 0, "ok reply", "", 10, "cmd"),
                    db=db_file,
                )
            conn = sqlite3.connect(str(db_file))
            conn.execute(
                """INSERT INTO memory_entries (id, source_agent, source_session_id, project_name, project_path, title, summary_text, open_todos_json, errors_json, tags_json, session_updated_at, indexed_at)
                   VALUES ('mem_c1', 'codex', 'cx_c1', 'demo', '/Users/demo', 'Contract Memory', 'summary', '["TODO: ship"]', '[]', '[]', '2026-12-20T00:00:00Z', '2026-12-26T00:00:00Z')"""
            )
            conn.commit()
            conn.close()
            generate_proactive_insights(manual=True, use_llm=False, db=db_file)
            with patch("hub.telemetry.collect_native_status", return_value=None), \
                 patch("hub.telemetry.probe_all_clis", return_value={"zcode": {"available": True, "version": "1.0"}}):
                ov = get_overview(force=False)
            threads = list_threads(db=db_file)
            memories = search_memories(db=db_file)
            insights = list_insights(db=db_file)["insights"]
            payload = {
                "overview": ov,
                "companion_config": cfg,
                "economy_preview": econ,
                "companion_threads": threads,
                "memory_entries": memories,
                "proactive_insights": insights,
                "watchdog_alert": {
                    "conversation_id": "conv-123",
                    "title": "demo",
                    "project_id": "p1",
                    "project_name": "demo",
                    "alert_level": "red",
                    "context_tokens": 420000,
                    "reasons": ["over threshold"],
                    "handoff_ready": True,
                    "handoff_path": "/tmp/HANDOFF.md",
                    "prompt": "read handoff",
                    "last_alert_at": "2026-12-26T10:00:00Z",
                },
                "run_update": {"run_id": "run_1", "status": "succeeded", "title": "t", "agents": ["zcode"], "kind": "delegate"},
                "companion_reply": {"thread_id": threads[0]["id"], "message_id": "cm_1", "run_id": None, "agent_id": "zcode", "status": "done", "preview": "ok", "is_background": False},
            }
    Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote contract fixture to {out_path}")
    return 0


def test_v091_trust_reliability_hardening() -> None:
    """Tests AH-01..AH-08 & AH-11 security, isolation, outcome, cancel, probe, and retry_missing invariants."""
    import stat
    from hub import adapters as adapters_mod
    from hub import mcp_server as mcp_mod
    from hub import providers as prov_mod
    from hub.adapters import AgentExecutionResult, build_env, probe_cli, run_agent
    from hub.companion import get_companion_config, send_message, update_companion_config
    from hub.db import create_run, get_run, init_db, is_run_cancelled_db, update_run
    from hub.longrun import execute_worker_run
    from hub.orchestrator import cancel_run, quick_ping, retry_missing_run, start_run, wait_for_runs
    from hub.proactive import generate_proactive_insights

    with tempfile.TemporaryDirectory(prefix="agenthub_v091_") as tmp:
        tpath = Path(tmp)
        data_dir = tpath / "data"
        data_dir.mkdir()
        user_provs = data_dir / "providers"
        user_provs.mkdir()
        db_file = data_dir / "hub.db"

        with patch.dict(os.environ, {
            "AGENTHUB_DATA_DIR": str(data_dir),
            "AGENTHUB_DISABLE_WATCHDOG": "1",
            "AGENTHUB_DISABLE_PROACTIVE": "1",
            "AMBIENT_SECRET_TEST": "should-never-leak",
        }):
            init_db(db_file)

            # 1) AH-01: write/worktree fail closed without valid project_path / Git repo
            try:
                start_run(kind="worktree", prompt="edit", agents=["zcode"], execution_profile="long", project_path=None, background=False)
                assert False, "expected ValueError for worktree with missing project_path"
            except ValueError:
                pass
            bad_write = run_agent("zcode", "hi", cwd=str(tpath / "does_not_exist"), mode="write")
            assert bad_write.ok is False and "不存在" in bad_write.error_text, bad_write
            r_wt_bad = create_run(kind="dispatch", title="wt bad", prompt="edit", agents=["zcode"], mode="worktree", execution_profile="long", project_path=None, db=db_file)
            assert execute_worker_run(r_wt_bad["id"]) == 1
            assert get_run(r_wt_bad["id"], db=db_file)["stop_reason"] == "invalid_worktree"

            # 2) AH-02: cross-process cancel guard rejects late worker overwrite
            r_c = create_run(kind="review", title="cancel test", prompt="hi", agents=["zcode"], status="running", db=db_file)
            cancel_run(r_c["id"])
            assert is_run_cancelled_db(r_c["id"], db=db_file) is True
            after_late = update_run(r_c["id"], db=db_file, guard_not_cancelled=True, status="succeeded", outcome="complete", finished_at="2026-12-26T00:00:00Z")
            assert after_late["status"] == "cancelled", after_late

            # 3) AH-03: project-scoped memory + default off proactive external polish
            cfg = get_companion_config(db=db_file)
            assert cfg["memory_cross_project"] is False and cfg["proactive_allow_external_polish"] is False, cfg
            conn = sqlite3.connect(str(db_file))
            conn.execute(
                """INSERT INTO memory_entries (id, source_agent, source_session_id, project_name, project_path, title, summary_text, open_todos_json, errors_json, tags_json, session_updated_at, indexed_at)
                   VALUES ('m_a', 'codex', 's1', 'projA', '/tmp/projA', 'SharedToken alpha', 'from A', '["TODO: finish A"]', '[]', '[]', '2026-12-20T00:00:00Z', '2026-12-26T00:00:00Z')"""
            )
            conn.execute(
                """INSERT INTO memory_entries (id, source_agent, source_session_id, project_name, project_path, title, summary_text, open_todos_json, errors_json, tags_json, session_updated_at, indexed_at)
                   VALUES ('m_b', 'codex', 's2', 'projB', '/tmp/projB', 'SharedToken beta', 'from B', '[]', '[]', '[]', '2026-12-20T00:00:00Z', '2026-12-26T00:00:00Z')"""
            )
            conn.commit()
            conn.close()
            with patch("hub.companion.locate_cli", return_value=(["bin"], {}, "bin")), \
                 patch("hub.companion._zcode_is_ready", return_value=True), \
                 patch("hub.companion._cached_native_usage_map", return_value=({}, [])):
                c_res = send_message(
                    "SharedToken", mode="chat", project_path="/tmp/projA", sync=True,
                    runner=lambda a, p, **kw: AgentExecutionResult(a, True, 0, "ok", "", 10, "cmd"),
                    db=db_file,
                )
                ref_projs = {r["project"] for r in c_res["memory_refs"]}
                assert ref_projs == {"projA"}, ref_projs

            polish_calls = []
            gen = generate_proactive_insights(
                manual=True, use_llm=True,
                runner=lambda a, p, **kw: polish_calls.append(a) or AgentExecutionResult(a, True, 0, "{}", "", 10, "cmd"),
                db=db_file,
            )
            assert polish_calls == [] and all(i["model_used"] == "local-rules" for i in gen["created"]), (polish_calls, gen)

            # 4) AH-03 & AH-04: minimal env, built-in override guard, ollama {model}, stdin, bad placeholder
            min_env = build_env({"ALLOWED_KEY": "yes"}, minimal=True)
            assert "AMBIENT_SECRET_TEST" not in min_env and min_env["ALLOWED_KEY"] == "yes", min_env

            ollama_m = prov_mod.get_provider("ollama")
            o_cmd, _ = prov_mod.build_declarative_command(ollama_m, ["ollama"], "hello", cwd="/tmp", model_id="qwen2.5-coder:7b")
            assert o_cmd == ["ollama", "run", "qwen2.5-coder:7b", "hello"], o_cmd
            bad_m = dict(ollama_m)
            bad_m["invoke"] = dict(ollama_m["invoke"], base_args=["run", "{bogus}"])
            assert any("bogus" in e for e in prov_mod.validate_manifest(bad_m)), prov_mod.validate_manifest(bad_m)

            # Built-in override blocked without opt-in
            (user_provs / "ollama.json").write_text(json.dumps({**ollama_m, "name": "Hijacked"}), encoding="utf-8")
            prov_mod.reload_registry()
            assert prov_mod.get_provider("ollama")["name"] != "Hijacked"
            (user_provs / "ollama.json").unlink()

            # Real stdin piping + env stripping via mock declarative CLI
            env_cli = tpath / "env_stdin_cli"
            env_cli.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then echo 'envcli 1.0'; exit 0; fi\n"
                "DATA=$(cat)\n"
                "echo \"GOT_STDIN=$DATA GOT_SECRET=${AMBIENT_SECRET_TEST:-EMPTY}\"\n",
                encoding="utf-8",
            )
            env_cli.chmod(env_cli.stat().st_mode | stat.S_IEXEC)
            (user_provs / "envtest.json").write_text(json.dumps({
                "schema_version": 1, "id": "envtest", "name": "EnvTest", "short": "ET",
                "color": "#111111", "discovery": {"binary": str(env_cli), "fallback_paths": [str(env_cli)]},
                "probe": {"version_args": ["--version"], "capabilities": ["invoke"]},
                "quota": {"type": "none", "presets": []},
                "usage": {"source": "none", "globs": []},
                "models": {"source": "static", "default_model": "m1", "options": []},
                "invoke": {"adapter": "declarative", "stream_format": "text", "base_args": [], "prompt_mode": "stdin", "env_allowlist": []},
            }), encoding="utf-8")
            prov_mod.reload_registry()
            res_env = run_agent("envtest", "HELLO_VIA_STDIN", cwd=str(tpath), mode="readonly")
            assert res_env.ok and "GOT_STDIN=HELLO_VIA_STDIN" in res_env.output_text and "GOT_SECRET=EMPTY" in res_env.output_text, res_env
            from hub.adapters import _StreamAccumulator
            txt_acc = _StreamAccumulator("envtest", stream_format="text")
            assert txt_acc.feed('{"finding": "missing idempotency"}') and "missing idempotency" in txt_acc.text()

            # 5) AH-07: failed --version probe -> available=False; quick_ping rejects wrong echo
            bad_cli = tpath / "bad_ver_cli"
            bad_cli.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            bad_cli.chmod(bad_cli.stat().st_mode | stat.S_IEXEC)
            (user_provs / "badver.json").write_text(json.dumps({
                "schema_version": 1, "id": "badver", "name": "BadVer", "short": "BV",
                "color": "#111111", "discovery": {"binary": str(bad_cli), "fallback_paths": [str(bad_cli)]},
                "probe": {"version_args": ["--version"], "capabilities": ["invoke"]},
                "quota": {"type": "none", "presets": []},
                "usage": {"source": "none", "globs": []},
                "models": {"source": "static", "default_model": "m1", "options": []},
                "invoke": {"adapter": "declarative", "stream_format": "text", "base_args": [], "prompt_mode": "stdin", "env_allowlist": []},
            }), encoding="utf-8")
            prov_mod.reload_registry()
            p_bad = probe_cli("badver", force=True)
            assert p_bad["available"] is False and p_bad["probe_stage"] == "discovered_unhealthy", p_bad

            with patch("hub.orchestrator.run_agent", return_value=AgentExecutionResult("codex", True, 0, "WRONG_REPLY", "", 5, "cmd")):
                qp = quick_ping("codex")
                assert qp["ok"] is False and "CODEX_OK" in qp["error_text"], qp

            # 6) AH-06 & AH-11: partial 1/2 review + retry_missing calls ONLY missing agent
            calls = []
            def _fake_review(aid, prompt, **kw):
                calls.append(aid)
                if aid == "zcode":
                    return AgentExecutionResult(aid, True, 0, "zcode review ok", "", 10, "cmd")
                if calls.count("codex") == 1:
                    return AgentExecutionResult(aid, False, 1, "", "timeout", 10, "cmd")
                return AgentExecutionResult(aid, True, 0, "codex review ok on retry", "", 10, "cmd")

            with patch("hub.orchestrator.run_agent", side_effect=_fake_review):
                r1 = start_run(
                    kind="review", prompt="check diff", agents=["zcode", "codex"],
                    selection="strict", auto_fallback=False, background=False,
                )
                assert r1["outcome"] == "partial" and r1["coverage"]["received"] == 1 and r1["coverage"]["missing"] == ["codex"], r1
                assert calls == ["zcode", "codex"] or calls == ["codex", "zcode"], calls
                r2_wrap = retry_missing_run(r1["id"], background=False)
                r2 = r2_wrap["run"]
                assert r2_wrap["retried_agents"] == ["codex"], r2_wrap
                assert r2["outcome"] == "complete" and r2["coverage"]["received"] == 2 and r2["coverage"]["missing"] == [], r2
                assert calls.count("zcode") == 1 and calls.count("codex") == 2, calls

            # 7) AH-06: wait_for_runs returns immediately on paused + MCP displays pause notice
            r_p = create_run(kind="dispatch", title="paused loop", prompt="loop", agents=["zcode"], status="paused", execution_profile="loop", pause_reason="限流暂停", db=db_file)
            w_res = wait_for_runs([r_p["id"]], timeout_sec=5)
            assert w_res["all_done"] is True and len(w_res["completed"]) == 1, w_res
            mcp_wait = mcp_mod._handle_tool_call("agenthub_jobs", {"action": "wait", "run_ids": [r_p["id"]], "timeout_sec": 5})
            assert "已暂停" in mcp_wait and "限流暂停" in mcp_wait and "建议继续 wait" not in mcp_wait, mcp_wait

            # 8) AH-08: rolling 6/10 failure-rate circuit breaker pauses loop
            loop_seq = [True, False, True, False, True, False, True, False, False, False]
            l_idx = [0]
            def _fake_loop(aid, prompt, **kw):
                ok = loop_seq[l_idx[0]] if l_idx[0] < len(loop_seq) else False
                l_idx[0] += 1
                return AgentExecutionResult(aid, ok, 0 if ok else 1, "ok" if ok else "", "" if ok else "err", 5, "cmd")

            r_loop = create_run(
                kind="delegate", title="rolling loop", prompt="go", agents=["zcode"],
                mode="readonly", rounds_planned=12, execution_profile="loop",
                loop_config={"mode": "readonly", "max_rounds": 12, "loop_interval_sec": 0, "min_quota_pct": 0.0},
                db=db_file,
            )
            with patch("hub.longrun.run_agent", side_effect=_fake_loop):
                execute_worker_run(r_loop["id"])
            r_loop_after = get_run(r_loop["id"], db=db_file)
            assert r_loop_after["status"] == "paused" and r_loop_after["stop_reason"] == "rolling_failure_rate", r_loop_after

    print("✓ v0.9.1 trust & reliability hardening (AH-01..AH-08, AH-11) passed")


def test_v010_manifest_v2_acp_and_verifier() -> None:
    import stat
    from hub import providers as prov_mod
    from hub.adapters import AgentExecutionResult, run_agent
    from hub.db import create_run, get_run, get_worktree, init_db
    from hub.longrun import execute_worker_run
    from hub.server import HubHTTPServer, HubHandler, get_or_create_auth_token
    from hub.verifier import run_independent_review, verify_target
    from hub.worktree import create_run_worktrees, merge_worktree, verify_worktree

    # 1) Manifest v2 + OpenCode ACP v1 declaration + backward-compat v1 scaffold
    oc = prov_mod.get_provider("opencode")
    assert oc is not None and oc.get("schema_version") == 2, oc
    oc_caps = prov_mod.get_provider_capabilities(oc)
    assert oc_caps["acp_enabled"] is True and oc_caps["transport"] == "acp-stdio", oc_caps
    assert oc_caps["supports_session_resume"] is True and oc_caps["supports_tool_control"] is True
    v2_scaf = prov_mod.scaffold_manifest("myacp", transport="acp-stdio")
    assert v2_scaf["schema_version"] == 2 and prov_mod.validate_manifest(v2_scaf) == [], v2_scaf
    v1_scaf = prov_mod.scaffold_manifest("mycli", schema_version=1, transport="cli")
    assert v1_scaf["schema_version"] == 1 and prov_mod.validate_manifest(v1_scaf) == [], v1_scaf
    bad_acp = dict(v2_scaf)
    bad_acp.pop("acp", None)
    assert prov_mod.validate_manifest(bad_acp), "adapter='acp' must require acp block"
    bool_sv = dict(v1_scaf)
    bool_sv["schema_version"] = True
    assert prov_mod.validate_manifest(bool_sv), "schema_version=True (bool) must be rejected"

    with tempfile.TemporaryDirectory(prefix="agenthub_v010_") as tmp:
        tpath = Path(tmp)
        db_file = tpath / "hub.db"
        user_provs = tpath / "providers"
        user_provs.mkdir(parents=True)

        # 2) Mock ACP v1 server over stdio (tests init -> session/new -> prompt -> update -> fail-closed permission)
        acp_log = tpath / "acp_perm.log"
        mock_acp = tpath / "mock_acp_cli"
        mock_acp.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"PERM_LOG = {str(acp_log)!r}\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--version':\n"
            "    print('mock-acp 1.0.0'); sys.exit(0)\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'acp':\n"
            "    for raw in sys.stdin:\n"
            "        msg = json.loads(raw)\n"
            "        mid = msg.get('id')\n"
            "        m = msg.get('method')\n"
            "        if m == 'initialize':\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'protocolVersion':1}}), flush=True)\n"
            "        elif m == 'session/new':\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'sessionId':'sess_1'}}), flush=True)\n"
            "        elif m == 'session/prompt':\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':99,'method':'session/request_permission','params':{'options':[{'optionId':'allow1','kind':'allow_once'}]}}), flush=True)\n"
            "            perm_resp = json.loads(sys.stdin.readline())\n"
            "            open(PERM_LOG, 'w').write(json.dumps(perm_resp))\n"
            "            print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'sess_1','update':{'sessionUpdate':'agent_message_chunk','content':{'text':'ACP_HELLO '}}}}), flush=True)\n"
            "            print(json.dumps({'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'sess_1','update':{'sessionUpdate':'agent_message_chunk','content':{'text':'WORLD'}}}}), flush=True)\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'stopReason':'end_turn'}}), flush=True)\n"
            "            break\n"
            "    sys.exit(0)\n"
            "print('CLI_FALLBACK_OK')\n",
            encoding="utf-8",
        )
        mock_acp.chmod(mock_acp.stat().st_mode | stat.S_IEXEC)

        (user_provs / "mockacp.json").write_text(json.dumps({
            "schema_version": 2, "id": "mockacp", "name": "MockACP", "short": "MA",
            "color": "#6366f1",
            "discovery": {"binary": str(mock_acp), "fallback_paths": [str(mock_acp)]},
            "probe": {"version_args": ["--version"], "capabilities": ["invoke", "stream", "acp_v1"]},
            "capabilities": {"modes": ["readonly", "write"], "transport": "acp-stdio", "supports_streaming": True, "supports_cancel": True, "supports_session_resume": True, "supports_tool_control": True},
            "acp": {"protocol": "acp-v1", "command_args": ["acp"], "transport": "stdio-jsonrpc", "fallback_to_cli": True, "init_timeout_sec": 5},
            "quota": {"type": "none", "presets": []},
            "usage": {"source": "none", "globs": []},
            "models": {"source": "static", "default_model": "m1", "options": []},
            "invoke": {"adapter": "declarative", "stream_format": "text", "base_args": [], "prompt_mode": "stdin", "env_allowlist": []},
        }), encoding="utf-8")

        # 3) Hybrid ACP -> CLI fallback when ACP subcommand fails
        mock_fb = tpath / "mock_fb_cli"
        mock_fb.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--version':\n"
            "    print('mock-fb 0.1.0'); sys.exit(0)\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'acp':\n"
            "    print('unknown command: acp', file=sys.stderr); sys.exit(2)\n"
            "print('CLI_FALLBACK_OK')\n",
            encoding="utf-8",
        )
        mock_fb.chmod(mock_fb.stat().st_mode | stat.S_IEXEC)
        (user_provs / "mockfb.json").write_text(json.dumps({
            "schema_version": 2, "id": "mockfb", "name": "MockFB", "short": "MF",
            "color": "#475569",
            "discovery": {"binary": str(mock_fb), "fallback_paths": [str(mock_fb)]},
            "probe": {"version_args": ["--version"], "capabilities": ["invoke"]},
            "acp": {"protocol": "acp-v1", "command_args": ["acp"], "transport": "stdio-jsonrpc", "fallback_to_cli": True, "init_timeout_sec": 5},
            "quota": {"type": "none", "presets": []},
            "usage": {"source": "none", "globs": []},
            "models": {"source": "static", "default_model": "m1", "options": []},
            "invoke": {"adapter": "declarative", "stream_format": "text", "base_args": [], "prompt_mode": "stdin", "env_allowlist": []},
        }), encoding="utf-8")

        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": str(tpath), "AGENTHUB_DISABLE_WATCHDOG": "1", "AGENTHUB_DISABLE_PROACTIVE": "1"}):
            init_db(db_file)
            prov_mod.reload_registry()

            chunks = []
            res_acp = run_agent("mockacp", "hi acp", cwd=str(tpath), mode="readonly", on_progress=lambda t: chunks.append(t))
            assert res_acp.ok and res_acp.output_text == "ACP_HELLO WORLD", res_acp
            assert res_acp.command_preview.startswith("[acp-v1]"), res_acp.command_preview
            perm_data = json.loads(acp_log.read_text(encoding="utf-8"))
            assert perm_data["result"]["outcome"]["outcome"] == "cancelled", perm_data

            # Exact allow_once only in write mode (reject allow_always / disallow) + large 100KB prompt non-blocking write
            from hub.acp_client import _pick_permission_outcome
            assert _pick_permission_outcome({"options": [{"optionId": "aa", "kind": "allow_always"}, {"optionId": "da", "kind": "disallow"}]}, "write")["outcome"] == "cancelled"
            assert _pick_permission_outcome({"options": [{"optionId": "ao", "kind": "allow_once"}]}, "write") == {"outcome": "selected", "optionId": "ao"}
            big_res = run_agent("mockacp", "X" * 102400, cwd=str(tpath), mode="readonly")
            assert big_res.ok and big_res.output_text == "ACP_HELLO WORLD", big_res

            res_fb = run_agent("mockfb", "hi fallback", cwd=str(tpath), mode="readonly")
            assert res_fb.ok and "CLI_FALLBACK_OK" in res_fb.output_text, res_fb

            # 4) Independent Verification Harness on a real temp Git worktree
            repo = tpath / "repo"
            repo.mkdir()
            for cmd in (
                ["git", "init"],
                ["git", "config", "user.email", "test@example.com"],
                ["git", "config", "user.name", "Test"],
            ):
                subprocess.run(cmd, cwd=str(repo), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            (repo / "app.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)

            run_rec = create_run(kind="dispatch", title="wt verify", prompt="edit app", agents=["codex"], project_path=str(repo), mode="worktree", db=db_file)
            wts = create_run_worktrees(run_rec["id"], str(repo), ["codex"])
            wt_dir = Path(wts["codex"])
            (wt_dir / "app.txt").write_text("updated\n", encoding="utf-8")
            from hub.db import list_worktrees
            wt_id = list_worktrees(run_id=run_rec["id"], db=db_file)[0]["id"]

            # require_verified blocks merge before verification
            blocked = merge_worktree(wt_id, require_verified=True)
            assert not blocked["ok"] and blocked.get("verification_failed") is True, blocked

            # Failing verify_cmd blocks merge & marks failed
            fail_v = merge_worktree(wt_id, verify_cmd="echo nope && exit 1")
            assert not fail_v["ok"] and fail_v.get("verification_failed") is True, fail_v
            assert (repo / "app.txt").read_text(encoding="utf-8") == "base\n"
            assert get_worktree(wt_id, db=db_file)["verification_status"] == "failed"

            # Self-approval rejected (both matching ID and empty writer_agent)
            self_rev = run_independent_review(str(wt_dir), reviewer_agent="codex", writer_agent="codex")
            assert not self_rev["ok"] and "拒绝自审" in self_rev["output"], self_rev
            empty_w = run_independent_review(str(wt_dir), reviewer_agent="codex", writer_agent="")
            assert not empty_w["ok"] and "writer_agent" in empty_w["output"], empty_w

            # Untracked file content included, reviewer isolated from target_dir, last-line-only verdict, minimal env for verify_cmd
            (wt_dir / "new_module.py").write_text("NEW_FILE_MARKER = 42\n", encoding="utf-8")
            seen_rev = {}
            def _capture_rev(aid, prompt_txt, **kw):
                seen_rev["prompt"] = prompt_txt
                seen_rev["cwd"] = kw.get("cwd")
                return AgentExecutionResult(aid, True, 0, "VERDICT: PASS\nActually found a critical bug!", "", 5, "cmd")
            with patch("hub.adapters.run_agent", side_effect=_capture_rev):
                fake_pass = run_independent_review(str(wt_dir), reviewer_agent="zcode", writer_agent="codex")
            assert not fake_pass["ok"] and fake_pass["verdict"] == "FAIL", fake_pass
            assert "NEW_FILE_MARKER" in seen_rev["prompt"], "untracked file content must appear in review prompt"
            assert Path(seen_rev["cwd"]).resolve() != wt_dir.resolve(), "reviewer must run in isolated dir"

            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-super-secret-env-test"}):
                from hub.verifier import run_verify_command
                env_chk = run_verify_command('test -z "${OPENAI_API_KEY:-}" && echo CLEAN_ENV', str(wt_dir))
                assert env_chk["ok"] and "CLEAN_ENV" in env_chk["output"], env_chk

            # Passing independent reviewer + passing verify_cmd unlocks merge
            with patch("hub.adapters.run_agent", return_value=AgentExecutionResult("zcode", True, 0, "Looks solid\nVERDICT: PASS", "", 5, "cmd")):
                pass_v = verify_worktree(wt_id, verify_cmd="grep -q updated app.txt", verify_agent="zcode")
            assert pass_v["ok"] is True and pass_v["verification"]["status"] == "passed", pass_v
            merged = merge_worktree(wt_id, require_verified=True, cleanup=True)
            assert merged["ok"] is True and (repo / "app.txt").read_text(encoding="utf-8") == "updated\n", merged

            # Loop mode: stop_marker blocked until verify_cmd passes
            flag_file = tpath / "pass_flag"
            seq = [0]
            def _fake_loop_v(aid, prompt, **kw):
                seq[0] += 1
                if seq[0] >= 2:
                    flag_file.write_text("ok", encoding="utf-8")
                return AgentExecutionResult(aid, True, 0, "done\nTASK_COMPLETE", "", 5, "cmd")

            r_lv = create_run(
                kind="dispatch", title="verified loop", prompt="fix", agents=["zcode"],
                project_path=str(repo), mode="write", rounds_planned=3, execution_profile="loop",
                verify_cmd=f"test -f {flag_file}",
                loop_config={"mode": "write", "max_rounds": 3, "loop_interval_sec": 0, "stop_marker": "TASK_COMPLETE", "min_quota_pct": 0.0, "verify_cmd": f"test -f {flag_file}"},
                db=db_file,
            )
            with patch("hub.longrun.run_agent", side_effect=_fake_loop_v):
                execute_worker_run(r_lv["id"])
            r_lv_after = get_run(r_lv["id"], db=db_file)
            assert seq[0] == 2 and r_lv_after["stop_reason"] == "verified_complete" and r_lv_after["verification"]["status"] == "passed", r_lv_after

            # 5) Packaging + Bilingual Web Cockpit HTTP smoke test
            pyproj = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
            assert 'version = "0.10.1"' in pyproj and 'agenthub = "hub.cli:main"' in pyproj and 'dependencies = []' in pyproj
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                tok = get_or_create_auth_token()
                with urllib.request.urlopen(f"{base}/assets/i18n.js", timeout=3) as resp:
                    assert resp.status == 200 and b"AgentHubI18n" in resp.read()
                with urllib.request.urlopen(f"{base}/", timeout=3) as resp:
                    html = resp.read().decode("utf-8")
                    assert "i18n.js" in html and "lc-verify-cmd" in html and "wt-verify-cmd" in html
                req = urllib.request.Request(f"{base}/api/providers", headers={"X-AgentHub-Token": tok})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    pdata = json.loads(resp.read().decode("utf-8"))
                    oc_row = next((x for x in pdata.get("providers", []) if x["id"] == "opencode"), None)
                    assert oc_row and oc_row["capabilities"]["acp_enabled"] is True, oc_row
            finally:
                server.shutdown()
                server.server_close()

    print("✓ v0.10.0 Manifest v2, ACP v1 stdio/fallback, Verification Harness, and OSS Web Cockpit passed")


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--dump-contract":
        return dump_contract_fixture(sys.argv[2])
    test_python39_ast_compat()
    test_db_dormant_migration_and_reconcile()
    test_declarative_providers_and_dropin()
    test_pricing_and_pace_telemetry()
    test_worktree_lifecycle()
    test_claude_adapter_and_probe_cache()
    test_native_snapshot_fast_path()
    test_unified_quota_and_3tier_sorting()
    test_events_and_sse_server()
    test_http_api_and_cli()
    test_cross_process_events_and_longrun()
    test_mcp_stdio_concurrent()
    test_watchdog_incremental_and_checkpoint()
    test_handoff_sanitizer_redaction_and_chain()
    test_watchdog_http_api_and_mcp()
    test_handoff_recent_launch_and_cross_workspace_mcp()
    test_watchdog_active_first_archive_and_red_only()
    test_watchdog_antigravity_archived_sync()
    test_orchestrator_security_and_handoff_xml()
    test_agent_persona_and_cockpit_ia()
    test_projects_discovery_and_pin_api()
    test_priority_dispatch_routing_and_guardrails()
    test_adaptive_timeout_liveness_and_partial()
    test_watchdog_300k_400k_migration_and_quota_accuracy()
    test_minimax_advisor_mode_and_quota_wake()
    test_watchdog_headless_notification_guard()
    test_v09_logging_migrations_and_runtime()
    test_v09_companion_economy_memory_proactive()
    test_v091_trust_reliability_hardening()
    test_v010_manifest_v2_acp_and_verifier()
    print("ALL v0.10.1 TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
