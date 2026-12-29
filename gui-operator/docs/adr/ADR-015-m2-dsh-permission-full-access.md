# ADR-015: M2/M5 permission mode — DSH Auto vs Full access

Status: accepted (2026-12-29, per user decision)

## Context

Earlier M2/M5 tests used `m2-sim` to force `approval.setPolicy(agent, 'ask')` and
auto-answer DSH Approval requests. The user asked for the product path to follow the
DSH harness's own permission presets and for "real human UI approval" to be optional.
DSH exposes Auto and Full access; its built-in `danger-full-access` preset writes
`sandbox=danger-full-access` and `approval=never`.

## Decision

- `Auto` (the default DSH permission): R2 actions still require the optional DSH
  Approval UI/answerer. The host's existing task grants target/action/scope, R3/unknown
  denial, sensitive regions and step/action budgets remain in force.
- `Full access` (DSH session approval policy `never`, typically the DSH
  `danger-full-access` preset): the Host's SafetyBroker bypasses the task target/
  action/scope allowlists, R3/unknown-risk denial, sensitive-region policy and the
  task's step/action budgets. This is an explicit, user-selected mode, not the default.
- The following hard boundaries remain in Full access: human takeover (`HUMAN_ACTIVE`),
  emergency socket/stop, episode/target identity gates, sidecar action normalization
  and the DSH Agent Loop's own context/model limits.
- Product profile `graphic-local` contains no `@local/m2-sim` / m0/m1 test drivers.
  The test profile `graphic-dev` keeps them. Test hooks set the DSH preset
  (`M2_DSH_PRESET`) and approval policy (`M2_DSH_APPROVAL`) after session creation.
- The Host detects Full access from the DSH approval-policy override (`never`), with
  the permission-preset current value and durable session `approval/policy` events as
  fallbacks. Missing/unavailable signals fail closed to Auto.

## Consequences

- Full access is materially more dangerous for GUI actions and must be labelled in the
  UI/evidence; it does not bypass takeover or emergency stop.
- The existing m2sim automated runs remain Auto by default and continue to validate
  approval binding. New unit tests cover the explicit Full-access branch.
- A human-UI approval run is now an option under Auto, not a requirement for all runs.

## Verification (2026-12-29)

- **Product Auto action**: with `graphic-local` and no Full-access selection,
  `m2-dev-018` succeeded in 7 model steps (oracle true) with exactly one DSH
  Approval request, answered allowed-once by the test driver's simulated answerer.
  The Host reported `full_access=false`, `preset_current=workspace-write`,
  `approval_override=ask`. The context dialog and OK click completed. Evidence:
  `reports/local-harness-smoke/auto-approval-r3/`.
- **Unit/integration**: `tests/host/m2-safety-context.test.mjs` covers the explicit
  Full-access branch (scope, target, R3 and sensitive-region bypass) and the DSH
  approval-policy `never` detection. Host 42/42 and sidecar 60/60 passed after the
  change.
- **Product real-desktop action**: with `graphic-local` (product package unchanged) and
  DSH `DSH_PERMISSION_MODE=danger-full-access`, `m2-dev-018` succeeded in 6 model steps
  (oracle true). The session carried `permission/preset=danger-full-access`,
  `sandbox/mode=danger-full-access` and `approval/policy=never`; approvals asked 0.
  The Host emitted `safety.full_access_action` with `safety/dsh-full-access` for both
  the right-click and the context-menu OK. Evidence:
  `reports/local-harness-smoke/full-access-r3/`.
- **Product Full-access takeover**: takeover still aborted the turn, blocked agent
  observation while the human was active, kept the action count unchanged and ended
  `assisted_takeover`; audit records the full-access action before takeover and no
  approval request. Evidence: `reports/local-harness-smoke/full-access-takeover/`.
- **Product Full-access emergency stop**: after the first full-access click completed,
  the independent sidecar socket returned `ok=true` and `HUMAN_ACTIVE` (75.3 ms).
  The model's subsequent attempts received six `HUMAN_ACTIVE` errors and no second
  action intent existed. Evidence:
  `reports/local-harness-smoke/full-access-emergency3/`.
- **Test-only controls**: to exercise the product profile without changing DSH
  permission, the smoke loaded `@local/m2-sim` through a `--patch` overlay with
  `M2_PRESERVE_DSH_PERMISSION=1` (permission/approval hooks are no-ops) and let the
  closed-world fixture cover the whole display (`GUI_TARGET_FULLSCREEN=1`) so desktop
  background video could not make the unchanged whole-screen stability gate fail.
- **Not claimed**: selection of Full access by clicking the browser UI option, a
  genuine human-UI approval, or a full 120x3 matrix rerun. The earlier successful
  `full-access9` used test-profile `m2-sim` hooks to set the preset; `full-access-r2`
  used the product profile but failed with `STALE_OBSERVATION`/`UNSTABLE_FRAME` because
  the real desktop background video moved the whole screen. The failed run is retained
  as history and is not counted as a pass.
