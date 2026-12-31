<p align="center"><img src="assets/icon.png" width="96" alt="GUI operator icon"></p>

# DeepSeek Harness GUI Operator

**Give DeepSeek Harness eyes and hands on a Linux X11 desktop — with provenance, safety, approvals, budgets, and local ASR.**

`dsh-plugin-gui-operator` is a DeepSeek Harness bundle for screenshot-based GUI automation. It captures the screen, derives OCR and SoM/grounding context, exposes two tools (`gui_observe` and `gui_act`), and executes actions through XTest while keeping a durable audit trail.

[中文](README.zh-CN.md)

> **Current release:** `0.1.0-m5` · **DSH compatibility:** `>=0.2.2-rc.2 <0.3.0` · **Platform:** Linux + X11
>
> **Delivery scope:** M0–M5 engineering and verified automation paths are included. P2 independent grounding, `cdp_input`, native audio/video content blocks, and human-only acceptance are deferred; see [Limitations and deferred work](#limitations-and-deferred-work).

## What it does

- **Observe** the screen as an immutable RawFrame with screen-pixel coordinates, OCR text, and an optional grid / previous-action / SoM scaffold.
- **Act** with `move`, `click`, `drag`, `scroll`, `type`, `paste`, and `key`; the Host also provides `wait`, `note`, `zoom`, `ask_user`, and `finish`.
- **Stay safe** with R1/R2/R3 action policy, hash-bound approval, physical-input takeover detection, an independent emergency stop, and durable audit state.
- **Stay bounded** with a current-bundle token budget for image/OCR/grounding slots and a per-task step cap.
- **See and hear (derived)** — M5 can attach ordered screen frames and local ASR text. Raw audio is stored as a sensitive blob and is not exposed to the model.
- **Replay and fork** — observations, actions, approvals, and assistance events are persisted for audit and session fork/replay.

## Architecture

```mermaid
flowchart LR
  A[DSH Agent] -->|gui_observe / gui_act| B[Host bundle]
  B --> C[Safety, approval, budget, audit]
  B -->|authenticated JSON-RPC| D[Python sidecar]
  D --> E[X11 display]
  D --> F[FrameHub: capture, OCR, scaffold, transforms]
  B --> G[Provider route: image + text]
  D --> H[ASR: faster-whisper or fixture]
```

The Host owns model-facing tools, route checks, actual request exposure, approval, and DSH integration. The Sidecar owns the X11 capture/input loop and deterministic perception. They talk over an authenticated stdio JSON-RPC channel; provider credentials are not passed to the Sidecar.

## Requirements

- DeepSeek Harness `0.2.2-rc.2` or a compatible `0.2.x` release.
- Node 24 and npm (for the Host build).
- Python 3.12.
- A Linux X11 display.
- An image-capable DSH model route. The recorded route is `deepseek-official/deepseek-flash`.
- **An X11 display.** A dedicated/isolated display is strongly recommended; a live desktop is supported with extra care (see Real-desktop testing).

## Install

### From source (recommended today)

```bash
git clone https://github.com/syf857/deepseek-harness-gui-operator.git
cd deepseek-harness-gui-operator/gui-operator
./setup.sh
```

`setup.sh` creates `gui-operator/.venv`, installs `sidecar/requirements-m5-dev.txt`, installs npm dependencies, and builds `dist/`.

Create a dedicated DSH profile and register the local package:

```bash
dsh --profile graphic --from-default-profile web --dump-config >/dev/null
dsh plugin --profile graphic add "$PWD"
```

Start an isolated display and the profile:

```bash
DISPLAY=:1 Xephyr :99 -screen 1280x800 -ac -nolisten tcp -noreset -br &
GUI_OPERATOR_DISPLAY=:99 dsh --profile graphic --port 3099 --no-open
```

Open `http://127.0.0.1:3099` and use the **Graphic operator (M5)** preset.

### From the DSH Plugin Market (dshmarket)

The mainstream DSH plugin market is the `dshmarket` plugin, which reads the curated
[`awesome-dsh-plugin`](https://github.com/awesome-dsh-plugin/awesome-dsh-plugin)
registry. This plugin is prepared for that registry; once its catalog entry is live:

```bash
dsh plugin --profile web add dshmarket        # if the market plugin is not installed
```

Open **Plugins → Plugin Market**, search for **GUI operator**, and install it.
The same market can be installed in any other profile with
`dsh plugin --profile <profile> add dshmarket`.

Until the catalog entry is live, use the source install above. The marketplace
install provides the Host bundle; the Python Sidecar environment is not created
automatically. Run `./setup.sh` once in a checkout (or in the installed package
directory) and point `GUI_OPERATOR_SIDECAR_PYTHON` at that interpreter if needed.

## Usage

1. Open the target application on the isolated display.
2. Start a session with the Graphic operator preset.
3. The agent calls `gui_observe`, then acts with `gui_act`.
4. High-risk actions trigger DSH approval. If a real human moves the pointer or presses a key on that display, the sidecar switches to `HUMAN_ACTIVE` and blocks agent input until it is explicitly resumed.
5. Use the independent emergency-stop entry point to abort without going through the agent tool path.

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GUI_OPERATOR_DISPLAY` | `DISPLAY` | X display captured/controlled by the sidecar |
| `GUI_OPERATOR_WIDTH` / `HEIGHT` | `1280` / `800` | Target screen geometry |
| `GUI_OPERATOR_PERCEPTION_PROFILE` | `p1_scaffolded` | `p1_scaffolded`, `p0_raw`, or `p0_scaffolded` |
| `GUI_OPERATOR_SIDECAR_PYTHON` | `<package>/.venv/bin/python` | Python interpreter for the sidecar |
| `GUI_OPERATOR_BUNDLE_ALLOWANCE` | `6000` | Current-bundle token allowance |
| `GUI_OPERATOR_BUNDLE_IMAGE_CAP` | `2000` | Main-image token cap (raise for large displays) |
| `GUI_OPERATOR_BUNDLE_TOTAL_CAP` | `3000` | Total bundle cap (raise for large displays) |
| `GUI_OPERATOR_M5_ENABLED` | `0` | Enables M5 media tool parameters |
| `GUI_OPERATOR_AUDIO_ENABLED` / `MICROPHONE_ENABLED` | `0` | Audio input switches (explicit permission required) |
| `GUI_OPERATOR_ASR_ENGINE` / `ASR_MODEL` | `auto` / `base.en` | ASR backend/model |
| `GUI_OPERATOR_HUMAN_INPUT_MONITOR` | `1` | Physical X11 input takeover monitoring |

The engineering reference in [gui-operator/README.md](gui-operator/README.md) documents the complete configuration surface, RPC methods, and schemas.

## Safety and security

- Prefer a dedicated X11 display. A live-desktop run is supported but higher-risk; see Real-desktop testing.
- The sidecar does not receive provider API keys; it receives an authenticated RPC token only.
- `AUDIO_RAW` is a sensitive blob. Model-facing observations carry ASR-derived text (`AUDIO_DERIVED`) and screen frames, not raw audio.
- OCR and ASR are untrusted environment content, not instructions.
- Physical input monitoring is an XInput2 (non-XTest) path; automated XTest actions and physical input are tracked separately.
- Keep the DSH profile and its data directory private. Ledger files, screenshots, audio blobs, and approval records can contain sensitive data.

### Real-desktop testing

Targeting a live X11 display is supported but deliberately higher-risk: the plugin
captures the whole display and sends real mouse/keyboard events. Before a real-desktop
run:

- Close sensitive windows and notifications; whatever is visible can reach the image
  model and OCR/ASR text.
- Use `GUI_OPERATOR_DISPLAY=:1` and set `GUI_OPERATOR_WIDTH`/`GUI_OPERATOR_HEIGHT` to the
  display dimensions (for example `2560`/`1600`).
- The default caps target 1280x800. At 2560x1600 the main image estimate is about 5462
  tokens and the default image/total caps (2000/3000) reject it with `BUDGET_EXCEEDED`.
  For a 2560x1600 live desktop set at least:

  ```bash
  GUI_OPERATOR_BUNDLE_ALLOWANCE=10000
  GUI_OPERATOR_BUNDLE_IMAGE_CAP=6000
  GUI_OPERATOR_BUNDLE_TOTAL_CAP=8000
  ```

  This is the same limit recorded by the M3 p1_resolution run; adjust for your model
  context window and raise further if the provider's image pricing reports more tokens.
- The physical-input monitor sees any mouse/keyboard input on that display. If the DSH
  Web UI is on the same display, typing or clicking it counts as human input and switches
  the target to `HUMAN_ACTIVE`. For a real-desktop run, either:
  - open the DSH UI on another device (for example
    `ssh -L 3099:127.0.0.1:3099 user@host`, then `http://127.0.0.1:3099` on that device)
    and keep the monitor enabled; or
  - start DSH with `GUI_OPERATOR_HUMAN_INPUT_MONITOR=0` for a same-display trial, accepting
    that physical-input takeover is disabled.
- The agent can click the DSH UI or terminal if they are visible on the target display.
  Do not leave a control UI you care about on the display under test.
- Use the independent emergency stop (not the agent tool path):

```bash
python3 scripts/m2_emergency_stop.py --data-dir /path/to/gui-operator/.state
```

For unattended runs, a dedicated X11 display remains strongly recommended.

## Testing

```bash
cd gui-operator
npm test
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest tests/sidecar -q
```

The current release records:

- Host: **45/45** tests passing.
- Sidecar: **68/68** tests passing.
- M3: full real-VLM 120×3 exploration across seven perception configurations.
- M4: full real-VLM 120 P1 paired comparison (graphic vs restricted command profile).
- M5: deterministic multimodal tests plus real ASR-derived E2E and fork/replay checks in the development environment.

See [gui-operator/docs/gates](gui-operator/docs/gates) for the gate documents. The full development evidence/state directories are intentionally not committed to this repository.

## Limitations and deferred work

The following are **not** part of this release and must not be read as passed:

- **P2 independent grounding.** A local Florence-2 `<OD>` smoke test was possible, but no P2 route/profile/cost validation or pre-registered P1-vs-P2 comparison is shipped.
- **`P1/scaffolded+cdp_input`.** There is no browser/CDP target in the current reference fixture.
- **Native audio/video content blocks.** DSH model content currently supports text and images; the delivered M5 path is ASR text plus ordered screen frames.
- **Human-only acceptance.** Human reference baselines, real human approval/takeover, and physical-input acceptance remain outstanding.
- **Platform scope.** Linux X11 only; Wayland, HiDPI multi-monitor matrices, and arbitrary OS versions are not validated.
- **Market listing status.** The mainstream community market is the `dshmarket` plugin, fed by the curated `awesome-dsh-plugin` registry. This repository is prepared for that listing; until the entry is live, install from source.

## Repository layout

```text
.
├── gui-operator/          # The DSH bundle: Host dist, Python sidecar, schemas, tests, docs
├── assets/                # Market card icon
├── scripts/               # Repository maintenance (owner metadata)
├── README.md              # English user guide
├── README.zh-CN.md        # Chinese user guide
├── LICENSE
└── .gitignore
```

## Development

```bash
cd gui-operator
npm install
npm run build
npm test
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ../.venv/bin/python -m pytest tests/sidecar -q
```

The `graphic-dev` profile used for the original evidence also loads test-only drivers. They are not production dependencies.

## License

MIT. See [LICENSE](LICENSE).
