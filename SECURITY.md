# Security policy

## Supported versions

The latest released minor version receives security fixes. The project is
local-first: your data, keys and memories stay on your machine except for
requests to the model provider you configure.

## Reporting a vulnerability

Please report privately via GitHub Security Advisories
(Repository → Security → Report a vulnerability) rather than a public issue.
Include reproduction steps and impact; do not include real API keys, tokens
or personal data in the report. You should receive an acknowledgement within
7 days.

## Security boundaries (by design)

- API keys live only in environment variables or `keys.env` (0600 where
  supported); they never enter `config.json`, logs, exports or error text.
- The agent can only touch the authorised workspace; path traversal and
  symlink escapes are rejected.
- `shell.run` is approval-gated, runs with a secret-scrubbed environment and
  a workspace-pinned cwd; dangerous patterns are blocked.
- `web.fetch` enforces an SSRF gate (public IPs only, every redirect hop
  re-validated). Known limitation: DNS rebinding TOCTOU between validation
  and connect is not fully eliminated.
- Tool output and injected memories are marked untrusted; memory candidates
  containing secrets, PII or injection instructions are auto-rejected by the
  learning contract and never stored verbatim.
- The web UI/API binds to `127.0.0.1` only, rejects foreign hosts and
  cross-site writes, and cannot widen the authorised workspace.
- Side effects that may have happened are marked `uncertain` and never
  replayed after a crash.
