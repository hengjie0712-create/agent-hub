# Studio Web Cockpit E2E Tests (Playwright)

End-to-end headless browser tests run against an isolated temporary `AGENTHUB_DATA_DIR` on `127.0.0.1` with zero real user data or API calls.

## Local Setup

```sh
python3 -m pip install -e ".[e2e]"
python3 -m playwright install chromium
python3 tests/e2e/test_studio_e2e.py
```

This suite also runs automatically on Ubuntu in GitHub Actions (`.github/workflows/ci.yml`, job `e2e-playwright`).
