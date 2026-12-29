# ADR-009: M2 outbound context policy as a provider-boundary projection

- Status: accepted for M2 (explicit v3 target revision)
- Date: 2026-12-28
- Scope: DSH `0.2.2-rc.2`, profile `graphic-dev`, package `0.1.0-m2`
- Related: plan v3.0 two-image/eight-step target; M2 manual T07/G4; M1 exposure ledger

## Context

Plan v3.0 targets a project-level context policy: keep approximately the two
most recent main-route images, compress or summarize every eight steps, and make
image offload semantics durable and auditable. DSH 0.2.2 already ships:

- `compaction-image-offload`: reactive, provider-budget-triggered image offload;
- `compaction-basic`: token-pressure compaction with an LLM summary;
- `compaction-tool-result-pruner`: a stock tool-result pruner;
- provider-side image budget errors and the Files-API fallback.

Those mechanisms are necessary but not sufficient for the v3 target. They do not
guarantee a two-images/eight-step window, they are not deterministic at an exact
step boundary, and stock offload is triggered by a provider rejection rather
than by a project policy. DSH's compaction engine and the Host transport are
separate: an adapter can affect what the provider sees, while stock compaction
owns the durable session's token-pressure decisions.

## Decision

M2 implements the v3 target as a deterministic **outbound context projection**
at the Host's provider transport tap. This is an explicit v3 revision, not a
claim that DSH stock compaction implements the target.

1. **Environment image window = 2.** The last two environment-derived screen
   images in the provider request are retained. Older environment images are
   replaced with explicit text markers. User-provided task images are never
   removed by this policy. The durable DSH session, attachment store, sidecar
   blob store and raw/view ledgers remain unchanged.
2. **Tool-result window = 8.** The provider's last eight `tool_result` blocks
   are retained. Older blocks keep their `tool_use_id` and `is_error` but their
   model-facing content becomes a stable marker. The durable session still
   contains the complete original result. This is not a sidecar action history
   rewrite.
3. **Checkpoint every 8 primary model steps.** The Host counts primary
   graphic-model requests (not compaction or auxiliary requests). From step 8
   onward, an `AGENT_GENERATED` checkpoint is appended to the provider's system
   string. It carries only control state and evidence references: task
   constraints, recent action identities/outcomes, two recent observation
   identities/hashes/purity/OCR counts, and pending-approval state. It must not
   carry environment facts, OCR/ASR semantics, passkeys, credentials, oracle
   labels, or a new user instruction. The checkpoint is not a new user message.
4. **Order.** The transport first prunes old tool results, then appends the
   checkpoint, then applies the environment-image window, then scans/redacts
   handles and proves the actual bytes. The exposure ledger records the policy
   input, omitted attachment IDs, pruned tool IDs, checkpoint hash and the final
   image count that was sent. A non-2xx provider response is never recorded as
   `SENT`; it becomes `provider_rejected`.
5. **Offload semantic.** An omitted environment image is permanently absent
   from every later provider projection once it falls outside the two-image
   window, unless a new explicit policy revision is deployed. The Host records
   the omission in the exposure ledger. The DSH session still resolves the
   image attachment after reopen/fork. This is a projection-level durable
   offload; it is not represented as the DSH `image/offload` session event.
6. **Stock compaction remains.** Token-pressure compaction and provider image
   budget offload remain enabled. The project projection runs before the
   provider and is measured independently. Stock compaction's own requests are
   not given the checkpoint; environment content in them is still measured by
   the M1 tap.

## Why this shape

- DSH 0.2.2 does not expose a generic project policy hook that can rewrite the
  provider-boundary image/tool-retention window at an exact step. Adding a new
  DSH compaction backend would couple the project policy to one engine and
  would still require route/provider-budget handling.
- The Host transport is already the M1 proof point for actual provider bytes,
  path redaction, upload/inline hashes and `SENT`/`ACK`. The same boundary can
  deterministically remove old content and record exactly what was exposed.
- The projection is testable with real outbound bodies and with the fake
  provider fetch used by the Host tests. The M1 transport tests remain valid.

## Evidence

- `reports/M2/context-policy.json` (unit/transport and real-provider evidence)
- Host `tests/host/m2-safety-context.test.mjs`
- M1 `reports/M1/purity-exposure.json` for the unchanged real-provider proof
- M2 real-provider run under `reports/M2/raw/real-context` when available

## Trade-offs and limits

- The projection is route-local: another adapter that bypasses `fetch` would
  not see it. The M2 profile requires the DeepSeek provider route and refuses
  providers without the verified transport tap. The local simulated policy
  provider is explicitly a test harness, not a provider exposure proof.
- It does not replace token-pressure compaction. A very long text history can
  still trigger stock compaction. The project window and the compaction engine
  are complementary.
- Offload is durable for the provider projection, not a deletion of the
  evidence. This is intentional: replay and fork must still resolve the
  original raw frames and images.
- The checkpoint is supplementary. It does not delete old text; the tool-result
  window and stock compaction do. The target's “compress every eight steps” is
  therefore satisfied by checkpoint plus tool-result pruning, with stock
  compaction retained for token pressure.
- A future DSH release that exposes a supported project-level policy hook
  should move this projection into that hook; this ADR should then be revised.
