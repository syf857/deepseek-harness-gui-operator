# ADR-005: Agent-scope isolation and no PTC

- Status: accepted for M0
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded evidence; independent review pending

## Decision

The `graphic` preset is declared with an empty preset plugin list. The Host
plugin registers raw `gui_observe`/`gui_act` tools in each graphic agent's scope,
then applies:

1. `agent.ctx.tools.restrict({allow: []})` to remove inherited/global tools;
2. an agent-scope guard that rejects every name outside the two GUI tools;
3. no PTC/`run_code` mechanism in the preset or the profile.

The Host checks the agent's actual preset identity from the session header or
selection event before installing the scope. A new graphic agent receives the
selection event if the creation path did not log one.

## Why

- Scope-local tools are not removed by `restrict`; this preserves GUI tools while
  removing base/global shell, file, Web, subagent and other tools.
- A guard gives a second, explicit denial for any leaked non-whitelist execution.
- `when` is not an action schema filter and cannot substitute for a generated
  closed schema or a scope restriction.

## Alternatives rejected

- Prompt-only instructions (“do not use bash”): not a security boundary.
- `when` predicates hiding the whole GUI tool: cannot remove individual action
  branches and is not a tool authority.
- PTC/`run_code`: expands the model-facing execution surface and is forbidden in
  the graphic profile.

## Evidence and failure condition

The real DSH request headers recorded in `reports/M0/driver-gate-10.json` contain
only `gui_act` and `gui_observe`, with a closed seven-branch action schema.
`tests/host` checks restrict and guard behavior and a real-session preset event.
If any non-GUI tool appears in a graphic request, the Host fails closed at the
request audit; if a scope-local tool bypasses visibility, the guard denies it.

## Fork note (DSH 0.2.2)

A real Web `sessionController.fork` child has `isSeeded:true`, but its
`SessionHeader.parentSession` is `null`; the API returns only the child id. M0
is single-target, so a seeded graphic agent closes the active episode on that
target rather than relying on a parent id. The real test records the source
episode resolved to `null` after the fork and the child had no episode. A later
multi-target implementation must add an explicit supported parent identity.
