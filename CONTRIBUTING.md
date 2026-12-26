# Contributing to Agent Hub

Thank you for helping make Agent Hub a reliable, transparent open-source orchestrator for local AI CLIs!

## Development Rules

1. **Zero runtime dependencies in `hub/`**: Keep Python core compatible with **Python 3.9+** stdlib only (`from __future__ import annotations`, no `match`/`case`, no runtime `X | Y` type unions).
2. **Never read credentials or user secrets**: Adapters and usage scanners must strictly ignore `.ssh`, `.gnupg`, `.aws`, `credential`, `secret`, `token`, `auth.json`, `oauth`, and `~/.zcode/v2/`.
3. **No `.app` bundles inside the repository**: Always build with `./build.sh` (scratch output goes to `$TMPDIR/agenthub-swift-build`).
4. **Swift toolchain**: This repo builds with Swift Command Line Tools only (avoid SwiftUI `@State` macro dependencies; store UI state on `AppModel`).
5. **Synthesized fixtures only**: Never commit real user chats, tokens, or personal paths in `tests/fixtures/`.

## Adding a Provider (Manifest v2 / ACP v1)

1. Copy or scaffold `providers/<id>.json` via `agenthub provider init <id>`.
2. Run `python3 scripts/generate-provider-registry.py`.
3. Run `python3 -m hub provider validate`.
4. Add synthetic fixture tests and update [docs/PROVIDERS.md](docs/PROVIDERS.md).

## Verification Before Opening a PR

```sh
python3 scripts/generate-provider-registry.py
python3 -m hub provider validate
python3 scripts/test-hub.py
python3 -m hub demo
# On macOS:
./build.sh
./build.sh --run --selfcheck
python3 scripts/check-usage.py
./build.sh --run --golden-test tests/fixtures/golden
# Optional Playwright E2E:
python3 tests/e2e/test_studio_e2e.py
```
