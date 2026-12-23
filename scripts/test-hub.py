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
    targets = sorted((ROOT / "hub").glob("*.py")) + sorted((ROOT / "scripts").glob("*.py"))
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
            assert len(ov["agents"]) == 10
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
    from hub.server import HubHTTPServer, HubHandler

    q = events.subscribe(maxsize=2)
    try:
        events.publish("run_update", {"n": 1})
        events.publish("run_update", {"n": 2})
        events.publish("run_update", {"n": 3})
        assert [q.get_nowait()["data"]["n"], q.get_nowait()["data"]["n"]] == [2, 3]
    finally:
        events.unsubscribe(q)

    server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    received = []
    err = []

    def reader() -> None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events", timeout=5) as resp:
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
    server.shutdown()
    server.server_close()
    assert not err and "event: hello" in "\n".join(received) and "sse_ok" in "\n".join(received)
    print("✓ SSE broker, /api/events handshake, live event delivery, and clean shutdown passed")


def test_http_api_and_cli() -> None:
    from hub.db import init_db
    from hub.server import HubHTTPServer, HubHandler

    with tempfile.TemporaryDirectory(prefix="agenthub_http_") as tmp:
        init_db(Path(tmp) / "hub.db")
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp}):
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
                    html = resp.read().decode("utf-8")
                    assert "Agent Hub" in html and "/assets/tokens.css" in html and "/assets/app.js" in html
                with urllib.request.urlopen(f"{base}/assets/tokens.css", timeout=5) as resp:
                    css = resp.read().decode("utf-8")
                    assert 'data-theme="dark"' in css and 'data-theme="light"' in css
                with urllib.request.urlopen(f"{base}/assets/api.js", timeout=5) as resp:
                    js = resp.read().decode("utf-8")
                    assert "EventSource" in js
                with urllib.request.urlopen(f"{base}/api/health", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    assert data["ok"] is True and data["version"] == "0.7.0", data
                with urllib.request.urlopen(f"{base}/assets/markdown.js", timeout=5) as resp:
                    assert "AgentHubMD" in resp.read().decode("utf-8")
                with urllib.request.urlopen(f"{base}/assets/topology.js", timeout=5) as resp:
                    assert "AgentHubTopology" in resp.read().decode("utf-8")
                with urllib.request.urlopen(f"{base}/api/providers", timeout=5) as resp:
                    pdata = json.loads(resp.read().decode("utf-8"))
                    assert pdata["schemaVersion"] == 1 and len(pdata["providers"]) == 10
                with urllib.request.urlopen(f"{base}/v1/limits?tier=core", timeout=20) as resp:
                    lim = json.loads(resp.read().decode("utf-8"))
                    assert lim["schemaVersion"] == "1" and len(lim["providers"]) == 1
                    assert lim["providers"][0]["id"] == "antigravity"
                # Verify /v1/limits rejects non-localhost Host
                bad_req = urllib.request.Request(f"{base}/v1/limits", headers={"Host": "evil.example"})
                try:
                    urllib.request.urlopen(bad_req, timeout=5)
                    raise AssertionError("expected 403 for bad Host")
                except urllib.error.HTTPError as he:
                    assert he.code == 403
                with urllib.request.urlopen(f"{base}/api/worktrees", timeout=5) as resp:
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
    print("✓ HTTP API (v0.6.0, /assets/*, /api/providers, /v1/limits, /api/worktrees) and CLI passed")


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
        with patch.dict(os.environ, {"AGENTHUB_DATA_DIR": tmp}):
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
            server = HubHTTPServer(("127.0.0.1", 0), HubHandler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            got = []

            def sse_reader() -> None:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events", timeout=5) as resp:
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


def main() -> int:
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
    print("ALL v0.7 TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
