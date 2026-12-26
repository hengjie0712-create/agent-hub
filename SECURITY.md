# Security Policy

## Reporting a Vulnerability

Please report security issues privately through GitHub Security Advisories (or directly to the repository maintainers) rather than opening a public issue containing exploit details.

Include:
- Affected version (`VERSION` / `/api/health`)
- Reproduction steps using synthetic inputs (never real secrets or credentials)
- Expected vs actual impact

## Security Guarantees & Design Boundaries

- **Localhost only**: Studio HTTP server binds to `127.0.0.1` and enforces auth/CSRF token checks on sensitive routes.
- **No credential harvesting**: All telemetry and usage scanners are strictly read-only on non-credential local logs; sensitive path patterns are blocked.
- **Minimal subprocess env**: Third-party declarative CLIs and ACP v1 transports run with stripped environments honoring explicit `env_allowlist` only.
- **No silent builtin override**: User drop-ins under `~/.agenthub/providers/` cannot silently override built-in provider IDs without explicit opt-in (`override_builtin: true` or `AGENTHUB_ALLOW_BUILTIN_OVERRIDE=1`).
- **Fail-closed writes & permissions**: `write`/`worktree` refuse invalid directories; ACP `session/request_permission` always cancels in `readonly` mode.
- **Redacted logging**: Secrets are automatically scrubbed from rotating logs, diagnostic exports, and verification command outputs.
