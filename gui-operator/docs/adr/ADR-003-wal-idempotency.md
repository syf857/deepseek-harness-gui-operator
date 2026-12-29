# ADR-003: SQLite WAL and durable ActionIntent

- Status: accepted for M0
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded evidence; independent review pending

## Decision

Use SQLite in WAL mode with `synchronous=FULL` for targets, episodes,
observations, action intents, audit events and persistent epoch sequences.
Image blobs are SHA-256-named files written through a temporary file and atomic
rename.

An environment action is persisted as `RECEIVED` before M0 safety/approval. At
execution, the sidecar writes `PREPARED`, then the atomic
`DISPATCHED` + observation-consumed transaction **before** any OS input. A
post-dispatch exception or a restart while an intent is `PREPARED`/`DISPATCHED`
becomes `OUTCOME_UNKNOWN`; no action is replayed. A restart while only
`LEASE_ACQUIRED` is recorded fails before dispatch.

## Why

- The commit boundary must be before the side effect; an in-memory lease or a
  post-input log would allow duplicate OS input after a crash.
- `synchronous=FULL` and WAL preserve the committed receipt/transition through
  process and OS crashes at the cost of higher latency.
- Storing `epoch` and action sequences in the database makes fencing monotonic
  across restarts; an epoch never restarts at zero.

## Alternatives

- In-memory queue: rejected because crash recovery would lose the receipt and
  invite duplicate input.
- JSON/WAL files without a transaction: possible, but dedupe, lease acquisition
  and observation consumption need one atomic transaction.
- Full event-sourcing database: overkill for M0; the split audit rows retain the
  facts needed to reconstruct the sequence.

## Evidence and failure condition

`sidecar/store/ledger.py` uses `PRAGMA journal_mode=WAL` and
`synchronous=FULL`. `ActionPipeline` marks dispatched with a single
`mark_dispatched` transaction. `tests/sidecar` verifies stale/duplicate receipts,
lease expiry, fencing across reopen, `LEASE_ACQUIRED`/`PREPARED`/`DISPATCHED`
restart recovery, no replay after `OUTCOME_UNKNOWN`, and blob hash storage.

If a store is replaced, the same crash-window and idempotency tests must be run;
an implementation that only logs after input is not acceptable.
