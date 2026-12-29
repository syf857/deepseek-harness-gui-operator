# ADR-004: M0 action capability

- Status: accepted for M0
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded evidence; independent review pending

## Decision

The model-facing and sidecar-enabled M0 environment actions are:

- `move(x,y)`
- `click(x,y,button?,clicks?)`
- `type(text)` — ASCII only, at most 500 characters
- `key(key,mods?)`

Host-only control actions are `wait`, `note` and `finish`. Disabled action names
(`scroll`, `drag`, `paste`, `zoom`, `ask_user`) are absent from the generated
tool schema and return `ACTION_UNAVAILABLE` if they reach the sidecar validator.

The canonical M0 action schema still names the full M1+ vocabulary in its
documentation, but only enabled branches are emitted to the model. The sidecar
does not accept disabled branches and its executor never sees them.

## Why

- A small, explicitly typed vocabulary can be validated and tested completely in
  one spike.
- Mouse drag/scroll and paste/zoom need richer action/observation semantics and
  are not required to prove the screen-coordinate/lease/WAL spine.
- `wait` must not fake stability and `note` must not create environment evidence.

## Evidence and failure condition

`host/src/tool-adapter.ts` contains the closed `oneOf` schema; a Host test asserts
the exact seven action labels and absence of disabled labels. The sidecar
normalizer rejects out-of-range, NaN/non-integer, unknown and unsupported action
payloads before acceptance. `wait` re-observes and requires the latest fresh ID;
`note` returns host-only text with no observation; `finish` closes without an OS
lease and is tested without a post-observation.

Adding a new action requires a schema change, capability gate, coordinator/
executor support, post-observation semantics and negative tests. A disabled
action must not be forwarded and reported as “possibly succeeded”.
