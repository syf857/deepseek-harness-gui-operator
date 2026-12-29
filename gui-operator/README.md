# DeepSeek Harness M5 graphical operator

> **User-facing guide:** [English](../README.md) · [中文](../README.zh-CN.md).
> This file is the engineering reference. P2 independent grounding, `cdp_input`, native
> audio/video content and human-only acceptance are deferred; they are not default
> profiles and are not claimed as passed. The public repository intentionally omits the
> large raw evidence/state directories; references to `reports/...` describe the private
> development workspace. Historical evidence uses the pre-release package name
> `@local/dsh-gui-operator`.


This package implements the M0–M5 graphical-operator stages: M0 action capability,
M1 perception/provenance, M2 safety/replay/evaluation, M3 budget/context/ablation,
M4 restricted command comparison/EventBus, and M5 screen-frame/audio-ASR multimodal
sensing. Gates: [M0](docs/gates/M0.md), [M1](docs/gates/M1.md),
[M2](docs/gates/M2.md), [M3](docs/gates/M3.md), [M4](docs/gates/M4.md),
[M5](docs/gates/M5.md). Human-only closeout tasks are consolidated in
the root user guide and the gates (P2, cdp_input, native audio/video, optional M3
comprehension variants).

The M1 perception/provenance stage keeps the M0 screen-only control loop and adds an immutable RawFrame,
a one-capture/multi-derivation FrameHub, P0/raw + P0/scaffolded + P1/scaffolded
profiles, RapidOCR with screen_px boxes, grid/previous-action/SoM scaffolds,
crop/scale/letterbox/rotation ViewTransforms, zoom, SoM-ref resolution, a Host
route-preview projection, and an actual provider transport exposure ledger.

The product default is `p1_scaffolded`. `p0_raw` and `p0_scaffolded` remain
explicit profile configurations. The recorded M1 gate is in
[docs/gates/M1.md](docs/gates/M1.md); the M0 gate remains in
[docs/gates/M0.md](docs/gates/M0.md).

## Layout

```text
gui-operator/
  host/src/
    index.ts                 Host Bundle wiring, transport tap install, activation
    service.ts               episodes, tools, refs, zoom, model/route projection
    tool-adapter.ts          gui_observe/gui_act schema incl. ref variants + zoom
    prompt-section.ts        strict prompt allowlists and M1 graphical rules
    observation-projection.ts  structured bundle -> image + OCR/view/route metadata
    transport-tap.ts         actual provider fetch tap, path redaction, exposure, M2 context projection
    exposure-tap.ts          pre-provider LLM request audit, step budget, route guard
    safety.ts                Safety Policy Broker, task grants and R1/R2/R3
    approval-ledger.ts       adapter-owned action-hash/TTL approval binding ledger
    action-normalize.ts      Host canonical M2 action normalization/hash
    sidecar-client.ts        authenticated stdio JSON-RPC, scrubbed child env
  sidecar/
    config.py                perception profiles, stable/OCR/view/scaffold config
    sensors/
      capture.py             X11 RawFrame metadata + PNG
      transforms.py          screen_px ViewTransform and route-preview helpers
      scaffold.py            grid, previous-action and SoM overlay renderer
      ocr.py                 RapidOCR adapter (bbox/confidence/ref)
    conductor/
      framehub.py            stability, multi-derivation, zoom, bundle assembly
      registry.py            sensor declarations (channels/cost) and P3/P4 denial
      purity.py              strict source allowlist and purity ceiling gate
      arbiter.py             durable single-channel/exclusive leases
    control/
      episode.py             episode/observation/controller lifecycle + takeover states/assistance
      action_pipeline.py     receive -> policy -> approval -> lease -> XTest -> post-observe
      actions.py             canonical M2 action normalization and action hashes
    actuators/
      x11.py                 XTest pointer/keyboard/drag/scroll/paste
      clipboard.py           best-effort X11 clipboard owner/restore for paste
    emergency.py             independent emergency-stop socket
    store/                   SQLite WAL/FULL ledger, approvals, assistance, blobs
  schemas/                   M1 observation, action, view, sensor, run-profile
  schemas/fixtures/          geometry, frame, OCR and contract fixtures
  eval/tasks/
    smoke-target/            M0 fixed Tk target
    m1-targets/              100-target calibrated Tk grid
    m2-fixture/              closed-world M2 fixture + dev20/frozen120 manifests
  eval/prompts/              real-model prompts
  scripts/
    m1_geometry_vectors.py   deterministic geometry report
    m1_freshness_probe.py    stable/unstable/stale/zoom/reopen probe
    m1_direct_injection.py   100-target X11 coordinate injection
    m1_run_real.sh           real-DSH evidence runner
    m1_evidence.py           exposure/grounding/report derivation
    m2_make_tasks.py         deterministic dev20/frozen120 manifest generator
    m2_run_sim.sh            single-worker simulated-policy runner
    m2_run_parallel.sh       8-worker isolated runner
    m2_run_real.sh           real DeepSeek approval/context scenarios
    m2_run_takeover.sh       real DSH takeover scenario (simulated human)
    m2_emergency_stop.py     independent emergency stop client
    m2_replay.py             read-only replay/evidence reconstructor
  tests/                     sidecar, Host, X11 smoke and real-DSH drivers
  reports/M1/                M1 gate evidence and manifest
  reports/M2/                M2 gate evidence, metrics, replay and raw runs
```

## Prerequisites

- DeepSeek Harness `0.2.2-rc.2` (M0/M1 evidence commit
  `e8f7b93a344964de3dca1ace9e72b6e4d6de87cb`).
- A DSH profile based on the Web app, because M1 still uses the stock
  session/control plane and Web/Attachment services.
- Node 24 and npm for the Host TypeScript build.
- Python 3.12 with the M1 sidecar dependencies. The package default Python is
  `<package>/.venv/bin/python`; set `GUI_OPERATOR_SIDECAR_PYTHON` to use another
  environment.
- An X11 display; a dedicated/isolated display is strongly recommended. A live desktop can be targeted with extra care (see the root user guide).
- An image-capable model route. The recorded M1 route is
  `deepseek-official/deepseek-flash` (`inputModalities: ["text", "image"]`).
- RapidOCR ONNX runtime (CPU): the recorded stack is
  `rapidocr_onnxruntime 1.4.4`, `onnxruntime 1.32.0`, `numpy 2.5.5`,
  `opencv-python 5.1.0.95`.

### Python environment

```bash
cd gui-operator
./setup.sh   # creates .venv, installs requirements-m5-dev.txt, builds dist
```

Alternatively, install `requirements-m1-dev.txt` in the workspace `.venv` and
set `GUI_OPERATOR_SIDECAR_PYTHON` to its Python.

### DSH profile

```bash
dsh --profile graphic-dev --from-default-profile web --dump-config >/dev/null
dsh plugin --profile graphic-dev add "$PWD"
dsh plugin --profile graphic-dev add "$PWD/tests/integration/m1-driver"
dsh plugin --profile graphic-dev add "$PWD/tests/integration/m2-sim"
GUI_OPERATOR_DISPLAY=:99 dsh --profile graphic-dev --port 3099 --no-open
```

The Bundle patch inserts the Host plugin and the graphic preset, selects the
graphic preset as the profile default, and disables the two prompt-only Web
rows (`harness-dev-context`, `deliverable-file-references`). The M0 local driver
is kept for M0 reproduction; the M1 driver is enabled only with
`M1_DRIVER_ENABLED=1`. Neither driver is a production dependency.

Profile/config defaults may be overridden with environment variables:

- `GUI_OPERATOR_PERCEPTION_PROFILE` (`p1_scaffolded` default; `p0_raw` and
  `p0_scaffolded` are explicit).
- `GUI_OPERATOR_OCR_MAX_ITEMS` (80 default; the 100-target calibration uses
  150), `GUI_OPERATOR_OCR_MIN_CONFIDENCE`.
- `GUI_OPERATOR_STABLE_FRAMES` (2), `GUI_OPERATOR_STABLE_TIMEOUT_MS` (3000),
  `GUI_OPERATOR_STABLE_DIFF_THRESHOLD` (0.01),
  `GUI_OPERATOR_REQUIRE_STABLE_BEFORE_INPUT` (true).
- `GUI_OPERATOR_DISPLAY`, `GUI_OPERATOR_WIDTH`, `GUI_OPERATOR_HEIGHT`,
  `GUI_OPERATOR_DATA_DIR`, `GUI_OPERATOR_TARGET_ID`,
  `GUI_OPERATOR_SIDECAR_PYTHON`.

### Isolated displays and fixed targets

The record used Xephyr `:99` at 1280×800 and a controlled second display `:98`
at 1920×1080 for the non-1:1 route-preview test. The user's live display `:1`
was not targeted.

```bash
DISPLAY=:1 Xephyr :99 -screen 1280x800 -ac -nolisten tcp -noreset -br &
DISPLAY=:99 python3 eval/tasks/m1-targets/target_app.py &
DISPLAY=:1 Xephyr :98 -screen 1920x1080 -ac -nolisten tcp -noreset -br &
DISPLAY=:98 GUI_TARGET_BG='#172335' python3 eval/tasks/m1-targets/target_app.py &
```

The 100-target target is a fixed out-of-band Tk grid. Its 100 four-digit labels
are a calibration label set; target rectangles and centres are independent of
OCR. The target logs pointer hits; a click does not change its drawing so the
page stays stable for repeated observations. The M0 smoke target is retained at
`eval/tasks/smoke-target/target_app.py`.

## Host behavior

### Presets and tools

- Only sessions whose header/preset selection is `graphic` are activated.
- The agent receives only `gui_observe` and `gui_act`; global/inherited tools
  are restricted and a scope guard rejects non-GUI calls.
- `gui_act` exposes move, click, type, key, zoom, wait, note and finish, plus
  Host-resolved `ref` variants of move/click. Disabled M1 actions stay absent
  from the model-facing schema.
- A ref action must carry the current `observation_id`; the Host resolves the
  OCR/SoM ref from that current bundle, adds `ref`, `ref_view_id` and
  `ref_bbox`, and sends canonical native screen_px to the sidecar. Missing,
  ambiguous, stale or unconvertible refs fail with structured errors and zero
  OS input.
- `zoom` is a Host-routed View action: `x,y,w,h,scale,raw` use native screen_px.
  The sidecar consumes the source observation and returns a new observation and
  view of the same raw frame, without a new capture, lease or ActionIntent.

### Prompt and model projection

The prompt assembler keeps only the graphic identity/persona/rules and the
Approval policy context; it shadows the working-directory provider. M1 rules
describe provenance, OCR uncertainty, SoM refs, zoom, stability and untrusted
screen content.

Each `gui_observe`/`gui_act` result contains:

- the current view image attachment;
- structured `gui.observation/v0` metadata: visual purity, sources, image/view
  transform, stability, OCR items (ref/bbox/confidence/space/raw_frame_id),
  control hints and route-preview calibration;
- an actual provider route preview record: provider/model, target width/height,
  preview width/height, media type, byte count, hash, handle dimensions,
  source view dimensions, screen→preview scales/origin and rounding rule.

The Host never summarizes the software-under-test page. Human-readable
summaries are not used as model facts.

### Actual provider exposure

`host/src/transport-tap.ts` installs a fetch boundary wrapper in the DSH Host
process. For each `/messages` request that carries an episode environment
slot or environment-derived OCR metadata it:

1. records a durable `intent` before the provider fetch;
2. removes DSH's provider-inserted normalized-copy local path from image handle
   text and fails closed if any such path or `/.dsh/attachments/` remains;
3. hashes the actual request image bytes (Files API uploads or inline base64)
   and maps provider file IDs to preview hashes;
4. records `sent` only after an HTTP 2xx provider response;
5. records `ack` after the first provider response chunk is observed.

Requests with no episode environment content are excluded and counted. The
Host's `llm/stream` audit still records all primary/auxiliary request classes,
including title requests that carry no environment pixels. Route admission
fails closed for any provider other than the configured transport-tap provider
when GUI environment content is present.

The M1 strict registry only accepts P0/P1 sources. P3/P4 sensor declarations
are rejected at registration, and bundles above the profile purity ceiling are
rejected before publication. OCR failure is required-by-default in P1
(`SENSOR_UNAVAILABLE`); an explicit optional profile degrades the observation
to P0 and records the dropped warning. Offloaded images are recorded separately
and do not count as visual exposure.

### Episode/action flow

1. `gui_observe` resolves/attaches/opens the session's single-target episode.
2. The sidecar captures a new RawFrame (freshness checked by advancing
   `capture_seq`), evaluates stable frames (2 frames / 3s / 1% changed-pixel
   ratio), stores the immutable raw bytes, runs OCR on the raw frame, renders
   the selected scaffold view and publishes a bundle.
3. If the profile requires stability and the frame is stale/unstable, input is
   blocked with `UNSTABLE_FRAME` and zero OS input. Rows with OCR required use
   `SENSOR_UNAVAILABLE` if OCR fails.
4. A ref click is resolved by the Host from the current OCR/SoM map, then
   validated against the current view's source rectangle. A click outside the
   current zoom crop returns `TRANSFORM_MISMATCH`.
5. Actions still use the M0 ActionIntent/lease/fencing state machine and
   `os_hid` XTest execution. A successful action triggers a post-action
   observation; stale observations and TTL expiry are rejected.
6. `zoom` produces a new observation/view without entering that state machine.
7. `finish` closes the episode; success is still an agent claim, not oracle
   success.

### Durable contracts

- SQLite WAL with `synchronous=FULL`; persistent capture/action/observation
  sequences and lease epochs.
- Raw frames, views and OCR records are durable. Views reference immutable raw
  frames; a reopen resolves raw/view/OCR blobs by content address.
- Raw frame/view/OCR blobs are SHA-256 content-addressed and atomically written.
- ActionIntent states, recovery semantics and fencing are unchanged from M0.
- Controller heartbeat TTL releases orphaned targets; observation TTL and
  lease TTL remain separate.
- RunProfile records target, display geometry, provider/model, package/DSH and
  prompt versions, perception/OCR/stability/view configuration, sensor
  declarations (including channels/cost), route-preview API and transport tap.
  The episode stores the RunProfile JSON and reports its SHA-256 hash.

## RPC

Line-delimited JSON-RPC 2.0 over private stdio with a per-launch random auth
token and optionally base64 PNG blob payloads.

Methods: `health.check`, `episode.open/resolve/attach/heartbeat/close/cancel`,
`observe.get`, `view.zoom`, `blob.get`, `act.receive/deny/execute`,
`control.set_human`.

`control.set_human` remains the trusted takeover seam and invalidates
observations/leases. M1 does not add a new approval/takeover UI.

## Testing

```bash
npm run build
npm test                         # 29 Host tests
npm run test:sidecar             # 34 sidecar tests
DISPLAY=:99 GUI_OPERATOR_DISPLAY=:99 npm run test:smoke   # live X11 M0-compatible smoke
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ../.venv/bin/python -m pytest tests/sidecar -q
```

The sidecar suite includes transform vectors, real RapidOCR, P0/P1 bundles,
schema validation, stable/unstable/frozen semantics, zoom, ref provenance,
registry/P3 rejection, optional OCR degradation and durable reopen. Host tests
include schema/action gating, ref resolution, zoom routing, route preview,
transport path redaction, actual bytes, SENT/ACK/failure semantics, prompt
sanitization and fork/reattach behavior.

## M1 gate evidence

Start with [docs/gates/M1.md](docs/gates/M1.md). Required derived reports:

- `reports/M1/geometry-vectors.json` — 100%/125%/150%, crop, letterbox,
  rotation, half-up rounding and inverse mapping;
- `reports/M1/freshness.json` — stable two-frame, unstable timeout, frozen
  `STALE_FRAME`, same-RawFrame OCR/scaffold/zoom and reopen references;
- `reports/M1/grounding.json` — 100 labelled targets, model point-in-GT,
  Wilson CI, per-target detail, the real P1 ref e47 resolution, and the
  P0/raw 1920×1080 downsample click;
- `reports/M1/purity-exposure.json` — actual provider intents/SENT/ACK,
  path redaction, pixel hashes, ObservedPurity, RunProfiles, token usage and
  excluded requests;
- `reports/M1/direct-injection.json` — 100/100 X11 coordinate injection;
- `reports/M1/manifest.json` — commands, versions and content hashes.

Raw evidence, target logs, Host/exposure ledgers, DBs and blob stores are under
`reports/M1/raw/`; `scripts/m1_evidence.py` deterministically derives the
grounding, exposure and manifest reports from them. The real evidence runner is
`scripts/m1_run_real.sh` with the local `m1-driver`; it uses the real Web
`sessionController.create` path and the real DSH provider.

## Deliberate M1 limits

- Full history compression, `drag/scroll/paste/ask_user`, P2 visual-model
  provenance, audio/video, complete event-bus work and a visual
  approval/takeover UI are not part of M1 (the M1 manual explicitly excludes
  them).
- The strict profile is single-display and X11/XTest `os_hid`. HiDPI,
  multi-monitor, Wayland and Windows/macOS adapters remain later backends.
- The actual provider transport tap is implemented for the configured
  DeepSeek provider boundary. A different provider carrying environment content
  is rejected rather than silently leaving the exposure ledger.
- The provider transport tap records title/auxiliary requests as excluded when
  they contain no episode environment content; the Host's pre-provider
  `llm.request` audit records their actual purpose. Environment-bearing
  auxiliary/compaction requests remain in the exposure ledger with their
  session/purpose and images.
- The 100-target calibration target deliberately uses OCR-legible four-digit
  labels; this is a fixed calibration target, not a held-out evaluation set.
  The P0/raw 1920×1080 run uses a background variant to force a real
  non-1:1 route handle.
- A seeded DSH fork still closes the source single-target episode; DSH
  0.2.2 does not expose the source session id for a user fork. The M0 fork
  limitation remains for the single target.
- The stock Web control plane and Approval service remain mounted for session
  compatibility; M1 supplies the fail-closed policy and trusted takeover seam
  but not a new control-plane UI.

## M2 safety, approval, takeover, replay and evaluation

M2 extends the M1 graphical operator with:

- M2 native inputs `drag`, `scroll` and `paste` (CJK/Unicode via the X11
  clipboard path) in addition to move/click/type/key; the fixed control
  pseudo-action `ask_user` only accepts `request_approval`, `request_takeover`
  or `abort` and never answers free-form questions.
- Host `SafetyBroker` with task grants, target/scope/action/risk/sensitive-region
  checks, R1 allow, R2 one-time approval and R3/unknown fail-closed denial.
- Host action normalization/hash and a direct DSH Approval adapter with a
  child AbortController TTL, a Host adapter ledger, action-hash/token binding and
  a sidecar one-time approval row. `act.receive` is persisted before Safety;
  `act.policy` records the safe decision; `act.execute` requires the one-time
  token and refuses missing/expired/action-mismatched/replayed approvals.
- Takeover control plane: Host `requestTakeover` (DSH session-controller cancel
  + agent.cancel fallback + bounded convergence), `completeTakeover` and
  `resumeAgent`. Sidecar target state machine
  `AGENT_ACTIVE → TAKEOVER_REQUESTED → AGENT_QUIESCED → HUMAN_ACTIVE → AGENT_ACTIVE`;
  observation/OCR/blob/action gates reject everything while not agent-active.
  Human actions are durable `assistance_events`; `final_autonomy` becomes
  `assisted_takeover`. Approvals alone stay `agent_only`.
- Durable `approvals`, `assistance_events`, `action_intents` safety fields and a
  read-only replay reconstructor (`scripts/m2_replay.py`). Recovery rebuilds
  `final_autonomy` from durable assistance events, not an in-memory default.
  Same-session attach invalidates old observations/leases; fork closes the
  source episode and the new episode records `derived_from` and the worst
  inherited autonomy.
- Independent emergency stop socket outside the Host RPC channel
  (`scripts/m2_emergency_stop.py`) that revokes all leases, invalidates
  observations and gates the target. Long data-directory paths use a short
  `/tmp/gui-emergency-<hash>.sock` and record the real path.
- Provider-boundary context projection (ADR-009): environment image window 2,
  tool-result window 8, and an `AGENT_GENERATED` checkpoint from primary model
  step 8 onward, plus step/action budgets, repeated-action/visual-stall hints
  and `STATE_UNKNOWN` handling. Original DSH/session images and results remain
  durable; this is a projection, not deletion and not a DSH session image/offload
  event. Stock DSH compaction/image-offload remains enabled.
- M2 task runner: `eval/tasks/m2-fixture/{dev20,frozen120}.jsonl` (evaluator-only
  oracles), a real DSH session-controller 8-worker runner, and
  `scripts/m2_run_parallel.sh`. The 20/120 evidence recorded here uses a local
  deterministic simulated policy provider and `p0_raw`, with simulated human
  approval; it is a runner/oracle/safety baseline, **not** a real-VLM pass@1
  baseline. Real-VLM approval and context are covered separately by
  `real-approval` and `real-context`.

### M2 profile and commands

```bash
dsh plugin --profile graphic-dev add "$PWD/tests/integration/m2-sim"
python3 scripts/m2_make_tasks.py --out-dir eval/tasks/m2-fixture

# 20 development / 120 frozen simulated-policy baseline (8 isolated workers)
M2_WORKERS=8 M2_REPS=3 M2_PERCEPTION_PROFILE=p0_raw \
  bash scripts/m2_run_parallel.sh "$PWD/eval/tasks/m2-fixture/dev20.jsonl" dev20
M2_WORKERS=8 M2_REPS=3 M2_PERCEPTION_PROFILE=p0_raw \
  bash scripts/m2_run_parallel.sh "$PWD/eval/tasks/m2-fixture/frozen120.jsonl" frozen120

# real DeepSeek approval and context scenarios
bash scripts/m2_run_real.sh real-approval "$PWD/eval/prompts/m2-real-approval.txt"
bash scripts/m2_run_real.sh real-context "$PWD/eval/prompts/m2-real-context.txt"

# takeover with simulated human control plane
bash scripts/m2_run_takeover.sh

# read-only replay and independent emergency stop
python3 scripts/m2_replay.py --state-dir reports/M2/raw/real-approval \
  --trials reports/M2/dev20.jsonl --out reports/M2/replay-manifest.json
python3 scripts/m2_emergency_stop.py --data-dir <sidecar-data-dir> --reason "..."
```

M2 evidence lives in `reports/M2/`; the gate is in
[docs/gates/M2.md](docs/gates/M2.md). The M2 real-VLM 120×3 P1 2-worker baseline
completed at **357/360** (first-rep 119/120) after the 2-worker 20×3 development
result reached 60/60; the 8-worker 5/60 was a P1 OCR/concurrency-contaminated
negative control. The M2 gate and `M2-acceptance-review-v3.1.md` record the
real human residuals and the non-claim.

### M2 limitations carried to M3

- Non-Gateway physical X11 human keyboard/mouse detection is implemented as an
  XInput2 raw monitor that ignores XTEST and triggers takeover on non-XTEST input;
  the automated branch probe passed. Actual physical human verification remains in
  the handoff checklist; the simulated human trigger still uses the independent
  control entry for the recorded takeover evidence.
- Approval/takeover human UI is simulated in the recorded evidence; the DSH
  Approval asked/decided events and Host/sidecar ledgers are real.
- The 20/120 pass rates are from a deterministic simulated policy at `p0_raw`;
  do not report them as autonomous VLM metrics.
- The context policy is a Host transport projection, not a DSH session
  image/offload event; revisit it when DSH exposes a supported policy hook.


## M3 budget, Registry, input strategies, EventBus and ablations

M3 adds, without changing the M2 provenance/safety/autonomy contracts:

- `gui.budget/v0` current-bundle budget and dropped ledger; Host TokenMeter
  history/current split; required main image; BUDGET_EXCEEDED is zero
  observation/zero input; provider `usage.record` with null when missing.
- Registry health/version/modality/optionality/cost negotiation and strict
  P3/P4 rejection; read-only P2 grounding is explicitly **not delivered**
  (no independent route/model/cost validation), and the P1-vs-P2 gap is
  registered. The Arbiter does not expand; see `docs/adr/ADR-010-m3-arbiter-trigger.md`.
- Scroll OCR-anchor displacement recording (no fixed 480 px promise), drag
  linear trajectory/version, paste best-effort restore error accounting and
  sensitive audit redaction, ASCII-only type with CJK paste, and versioned
  control-only tips.
- EventBus v0 with per-session sequence, source filtering (`OS_METADATA`
  rejected), protected safety/human events, bounded backpressure/dropped
  counts, pause-on-protected-overflow, idempotent ack cursors and a Host
  typed event tap. See `docs/adr/ADR-011-m3-budget-eventbus-contract.md`.
- Project outbound context policy remains ADR-009; M3 adds real-provider
  measurement against the same policy plus Host usage. It is not a claim of a
  DSH-native `history_images` field.

### M3 commands

```bash
# unit/integration and M2 regression
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ../.venv/bin/python -m pytest -q tests/sidecar
node --test tests/host/*.test.mjs

# M3 evidence (budget/input/eventbus/compaction)
python3 scripts/m3_evidence.py

# pre-registered reduced frozen-slice ablation (4 configs x 8 tasks x 3 reps)
bash scripts/m3_run_ablation.sh
```

The M3 evidence is in `reports/M3/`; the gate is
[docs/gates/M3.md](docs/gates/M3.md). The full real-VLM 120×3 four-config M3
batch is complete: p1 baseline 357/360, p0/raw 360/360, p1/no-tips 359/360 and
p1/history1 358/360 (provider-QUOTA retries for the latter two; raw first batches
retained). The 2026-12-29 supplemental p0/scaffolded full run is 360/360 and
P1/no-SoM is 359/360 after provider-QUOTA retries. P1/resolution at 2560x1600 with
the fixed 6000 allowance is 0/360, all BUDGET_EXCEEDED (main image too large): a
budget-infeasibility result, not a resolution-capability comparison. P2 grounding,
FrameHub reuse and the remaining optional comprehension variants remain registered
conditioned gaps, not fabricated passes.


## M4 command comparison, EventBus completion and Handoff decision

M4 adds a second, isolated DSH profile (`command-dev`) and a paired comparison harness:

- The command profile registers only `target_command`, a restricted closed-world target
  API over a local Unix socket. It does not load the GUI plugin, does not expose a host
  shell/filesystem/network/CDP/oracle, and has no `switch_mode` (ADR-012). Profile and
  session isolation is by separate DSH profiles and new sessions.
- The M2 target fixture has an optional command-control socket; GUI and command runs
  share the same task oracle, deterministic reset and initial fixture state.
- EventBus M4 adds target/session ACL, `target_id`/`episode_id`/`payload_ref`,
  priority `safety > human > ui > io > telemetry`, cancel propagation/generation,
  persistent cursors and stress tests (`tests/sidecar/test_m4_eventbus.py`).
- A pre-registered reduced paired pilot (8-task frozen slice × 2 profiles × 3 reps)
  reports ObservedGap with a task-cluster bootstrap. It is **not a pure visual causal
  gap** and **not real-VLM capability**. The command profile now applies a 14
  model-step cap (same as the graphic task budget); the older no-cap 8-task slice is
  retained as history.
- Handoff has no real trigger: ADR-008 records deferral. `cdp_input` (ADR-013) and the
  3–5 human reference (ADR-014) are explicit gaps.

M4 commands:

```bash
# command profile smoke / paired command side (target command API)
M4_CLEAN_STATE=1 M4_REPS=1 bash scripts/m4_run_command.sh command-smoke \
  "$PWD/eval/ablations/m3/frozen-slice8.jsonl"
M4_CLEAN_STATE=1 M4_REPS=3 bash scripts/m4_run_command.sh command-pair \
  "$PWD/eval/ablations/m3/frozen-slice8.jsonl"

# paired report (graphic M3 P1 reference + command side)
python3 scripts/m4_pair_report.py
```

M4 evidence is in `reports/M4/` (including `trial-pair/` for the trial-level
interleaved single-rep pilot, and `observed-gap-full-p0.*` for the full 120 P0/raw
simulated paired axis: 720 records, graphic 360/360, command 360/360, gap 0.0). The
gate is [docs/gates/M4.md](docs/gates/M4.md). The full 120 simulated P1/scaffolded
axis is complete (graphic 332/360, command 360/360, ObservedGap 0.0778, 95% CI
[0.0528, 0.1056]). The **full 120 real-VLM P1 pair is also complete**: graphic (M2 P1)
357/360, command (restricted target API, 14-step cap) 337/360, ObservedGap **-0.0556**,
cluster bootstrap 95% CI **[-0.0889, -0.0278]**, 120 clusters; see
`reports/M4/observed-gap-real-full-p1.*`. The trial-level interleaved pilot is
simulated at 8 tasks. **Human reference (3-5), cdp_input, Handoff and a general
host-shell command profile remain not delivered; M4 G2 is still partial and the M4
stage is not claimed as fully passed.**


## M5 screen frame sequences, audio/ASR and native-modality boundary

M5 adds a multimodal build path on the deterministic fixture boundary:

- `gui.multimodal/v0`: screen short-frame sequence, audio window/clock domain,
  ASR-derived segments, modality exposure, timing and privacy metadata.
- `screen_short_frames`: fixed sampling, `stable_wait_disabled=true`, fresh
  `capture_seq` and frame budget/dropped accounting.
- Audio system/microphone is default-off; explicit permission, pause and human
  takeover block capture. `AUDIO_RAW` is a sensitive blob and is **not**
  model-exposed when only ASR text is routed.
- ASR is `AUDIO_DERIVED`, untrusted, time-ranged, confidence-bearing, with model/
  version; low-confidence and injection fixtures are retained/flagged.
- Host `gui_observe` now exposes optional `include_video`/`include_audio` only when
  media/M5 configuration is enabled; frames become ordered DSH attachments with route
  previews and ASR is projected as untrusted text. The Host projection is **text/image
  only**; `native_audio_content=false`, `native_video_content=false`.
- Real system-audio and microphone capture were verified with `faster-whisper` ASR;
  the public JFK file has WER 0.0. Real-DSH M5 E2E is 12/12 (animation, audio alert,
  audio-video sync, ASR injection), permission denial 3/3, and a real DSH fork preserves
  the M5 tool result and images.
- Native audio/video content is **not delivered** (conditional gap); the route matrix
  and future conditions are in `reports/M5/native-route.md`.

M5 test evidence is in `reports/M5/` and the gate is
[docs/gates/M5.md](docs/gates/M5.md). The M5 test gate passes for the ASR-derived
path; genuine human UI approval/takeover, physical X11 human input and an optional
human-voice listening check remain in the handoff checklist.

## Test closeout v3.2 (M2–M5)

- M2 real-VLM 120×3, P1, 2-worker: **357/360** (first-rep 119/120); 1 timeout,
  2 form oracle failures.
- M3 real-VLM reduced 8-task frozen slice ×4 configs ×3: **96/96** (ceiling).
- M3 full real-VLM 120×3 four configs: **p1 baseline 357/360**, **p0/raw 360/360**,
  **p1/no-tips 359/360**, **p1/history1 358/360**; the last two include provider-QUOTA
  retries. Supplemental **p0/scaffolded 360/360**, **p1/no-SoM 359/360**; P1/resolution
  0/360 at the fixed 6000 budget (all BUDGET_EXCEEDED, budget-infeasible). P2 remains not delivered (deferred to real-use feedback).
- M4 command real-VLM 8×3 (historical, no cap): **20/24**; real 8-task pair graphic
  24/24 vs command 20/24, ObservedGap **-0.1667**, 95% CI [-0.4167, 0.0].
- M4 full 120 real-VLM P1 pair: graphic **357/360** vs command **337/360**
  (restricted target API, 14-step cap); ObservedGap **-0.0556**, 95% CI
  [-0.0889, -0.0278], 120 task clusters. Command failures: form 16, tabs 6, drag 1.
- M4 3-rep trial-level interleaving (simulated): 24 pairs, both 24/24, gap 0.0.
- M5 deterministic tests: 10/10; real-DSH M5 audio-enabled E2E 12/12; permission
  denial 3/3; real system-audio/microphone + faster-whisper ASR verified; real DSH
  fork/replay verified. Native audio/video remains not delivered.
- Still not run: M3 P2; M4 human reference; cdp_input. M3 full real
  120×3 four-config batch, supplemental P0/scaffolded, P1 no-SoM/P1 resolution and M4
  full real 120 P1 pair are complete (P1 resolution is budget-infeasible at 6000).


## Local real-desktop smoke (graphic-local)

A separate local profile `graphic-local` (ports 3081 and 3088–3092, real display
`:1` 2560x1600) was used without modifying or restarting the 3080 web harness.
Real model `deepseek-official/deepseek-flash` (the flash route returned by the
provided key) passed an action smoke, exercised the DSH approval path, and passed
takeover.

The DSH Auto/Full-access alignment was verified on the product profile. In Auto
(`workspace-write`/`ask`), `m2-dev-018` succeeded with one DSH approval request
(simulated answerer); in Full access (DSH `danger-full-access`, approval `never`),
it succeeded with two `safety.full_access_action` audits and no approval request.
Full access also preserved takeover and the independent emergency stop: the latter
revoked the target to `HUMAN_ACTIVE` and blocked subsequent agent attempts. The
full-access smoke used a test-only `m2-sim` driver overlay that does not alter DSH
permissions/approvals.
See `reports/local-harness-smoke/SUMMARY.md`, `summary.json`, ADR-015 and the M2
gate; the 8-task real full-matrix results remain in the test closeout.
