# ADR-002: Host–sidecar private stdio JSON-RPC

- Status: accepted for M0
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded evidence; independent review pending

## Decision

The Host starts a Python sidecar as a child process with a secret-scrubbed
environment and communicates over private stdin/stdout using line-delimited
JSON-RPC 2.0. Every request envelope carries an `id`, `protocol: "gui.rpc/v0"`,
the method/params and a per-launch random `auth` token. The token is not written
to logs and is not inherited by unrelated child tools; only display/runtime
variables and the sidecar-specific settings are passed.

The Host also has an explicit timeout for every call. Calls are serialized by the
sidecar's single request loop. On sidecar exit, a pending action call fails as
`OUTCOME_UNKNOWN`; other pending calls fail as `SENSOR_UNAVAILABLE`.

## Why

- A private pipe avoids exposing an unauthenticated TCP RPC endpoint and avoids
  giving the model a network/file/shell surface.
- The sidecar can persist receipts and recover after a Host restart without the
  Host knowing its internal Python classes.
- The explicit protocol field makes version mismatch a hard error (`SCHEMA_UNSUPPORTED`)
  rather than a best-effort parse.

## Alternatives

- **MCP as the M0 primary transport**: not used. MCP's image/cancellation/policy
  semantics were not needed for a single-process spike and a loopback MCP server
  would add another authority surface. No MCP spike is claimed.
- **Unix domain socket**: equivalent for local auth, but stdout framing is simpler
  for a process owned by the Host and has no path/lifetime cleanup problem.
- **In-process Python embedding**: would couple the Host runtime to Python and
  weaken the crash/recovery boundary; rejected.

## Evidence and failure condition

`sidecar/rpc_server.py` rejects missing/wrong protocol, wrong token, malformed
JSON and method errors with structured codes. `host/src/sidecar-client.ts`
removes DSH provider credentials from the child environment; a Host test proves
`DEEPSEEK_API_KEY` is absent from the sidecar environment while the sidecar token
is present. The real DSH run succeeded through this transport.

If MCP is adopted later, it must preserve the same tool isolation, timeout,
cancellation, unreplayable-action and WAL contracts and repeat the M0 gates.
