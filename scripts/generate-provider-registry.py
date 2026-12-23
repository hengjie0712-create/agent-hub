#!/usr/bin/env python3
"""Validates all providers/*.json manifests and writes providers/registry.json."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hub.providers import SCHEMA_VERSION, public_manifest_summary, validate_manifest  # noqa: E402


def main() -> int:
    prov_dir = ROOT / "providers"
    if not prov_dir.is_dir():
        print("providers/ directory not found", file=sys.stderr)
        return 1

    manifests = []
    errors = []
    for path in sorted(prov_dir.glob("*.json")):
        if path.name == "registry.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"{path.name}: invalid JSON ({exc})")
            continue
        errs = validate_manifest(data, path)
        if errs:
            errors.extend(errs)
            continue
        manifests.append(public_manifest_summary(data))

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    manifests.sort(key=lambda m: (int(m.get("order", 999)), m["id"]))
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "providers": manifests,
    }
    out = prov_dir / "registry.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"generated {out} ({len(manifests)} providers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
