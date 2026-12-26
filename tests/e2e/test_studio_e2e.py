#!/usr/bin/env python3
"""Headless Playwright E2E test for Agent Hub Studio Web Cockpit.

Runs strictly against an ephemeral temp AGENTHUB_DATA_DIR on 127.0.0.1 with zero real user data.
Requires: pip install playwright && playwright install chromium
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_health(base_url: str, timeout_sec: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.15)
    raise RuntimeError(f"hub server failed to become ready at {base_url}: {last_err}")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        print("Playwright not installed. Run: pip install playwright && playwright install chromium", file=sys.stderr)
        return 2

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory(prefix="agenthub_e2e_") as tmp:
        env = dict(os.environ)
        env["AGENTHUB_DATA_DIR"] = tmp
        env["AGENTHUB_DISABLE_WATCHDOG"] = "1"
        env["AGENTHUB_DISABLE_PROACTIVE"] = "1"
        env["AGENTHUB_DISABLE_OSASCRIPT"] = "1"
        env["AGENTHUB_DISABLE_OPEN_APP"] = "1"

        proc = subprocess.Popen(
            [sys.executable, "-m", "hub", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            _wait_health(base_url)
            console_errors = []
            page_errors = []

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1366, "height": 860})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                page.goto(base_url, wait_until="networkidle", timeout=20000)
                page.wait_for_selector("#btn-new-task", timeout=10000)

                # 1) Bilingual toggle (ZH -> EN -> ZH)
                page.click(".lang-btn[data-lang-opt='en']")
                page.wait_for_timeout(150)
                assert page.locator(".swarm-tab[data-tab='overview']").inner_text().strip() == "Overview"
                assert page.locator("#swarm-title").inner_text().strip() == "Agent Hub Fleet Cockpit"

                page.click(".lang-btn[data-lang-opt='zh']")
                page.wait_for_timeout(150)
                assert page.locator(".swarm-tab[data-tab='overview']").inner_text().strip() == "概览"

                # 2) Theme switch
                page.click(".theme-btn[data-theme-opt='dark']")
                assert page.locator("html").get_attribute("data-theme") == "dark"
                page.click(".theme-btn[data-theme-opt='light']")
                assert page.locator("html").get_attribute("data-theme") == "light"

                # 3) All 4 tabs render cleanly
                for tab in ("board", "members", "topology", "overview"):
                    page.click(f".swarm-tab[data-tab='{tab}']")
                    page.wait_for_timeout(120)
                    assert page.locator(f"#view-{tab}").is_visible()

                # 4) Launcher modal exposes verification command field
                page.click("#btn-new-task")
                page.wait_for_selector("#launcher-modal.open", timeout=5000)
                assert page.locator("#lc-verify-cmd").is_visible()
                page.keyboard.press("Escape")
                page.wait_for_timeout(150)

                # 5) Worktree modal has verification controls in DOM
                assert page.locator("#wt-verify-cmd").count() == 1
                assert page.locator("#wt-verify-status").count() == 1

                browser.close()

            assert not page_errors, f"Unexpected page errors: {page_errors}"
            assert not console_errors, f"Unexpected console errors: {console_errors}"
            print("✓ Playwright E2E passed (i18n EN/ZH, theme, 4 tabs, launcher verify_cmd, worktree modal)")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
