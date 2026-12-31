# GUI operator

Screenshot-based X11 control for DeepSeek Harness. The bundle gives an agent `gui_observe` and `gui_act` tools, runs a Python sidecar for screen capture and input, and keeps a durable audit trail for every observation, action, approval, and takeover.

## What you get

- Immutable RawFrame capture with screen-pixel coordinates.
- OCR, grid, previous-action, and SoM scaffolding.
- XTest actions: `move`, `click`, `drag`, `scroll`, `type`, `paste`, `key`.
- Host tools: `wait`, `note`, `zoom`, `ask_user`, `finish`.
- Safety policy, hash-bound approval, physical-input takeover, independent emergency stop.
- Current-bundle token budgets and per-task step caps.
- M5 ordered screen frames and local ASR-derived text.
- Fork/replay and an audit ledger.

## Requirements

- DeepSeek Harness `0.2.2-rc.2` or compatible `0.2.x`.
- Linux + X11, Node 24, Python 3.12.
- An image-capable DSH model route.
- An X11 display. A dedicated/isolated display is strongly recommended; a live desktop is supported with extra care (see package README).

## Install

From a checkout:

```bash
git clone https://github.com/syf857/deepseek-harness-gui-operator.git
cd deepseek-harness-gui-operator/gui-operator
./setup.sh
dsh --profile graphic --from-default-profile web --dump-config >/dev/null
dsh plugin --profile graphic add "$PWD"
```

The mainstream DSH plugin market is the `dshmarket` plugin, which reads the curated
`awesome-dsh-plugin` registry. This plugin is prepared for that registry. Once its
catalog entry is live:

```bash
dsh plugin --profile web add dshmarket   # if not already installed
```

Then open **Plugins → Plugin Market**, search for **GUI operator**, and install it.
Until the catalog entry is live, use the checkout install above. The Python environment
is not created by the marketplace install; run `./setup.sh` in a checkout or the
installed package and set `GUI_OPERATOR_SIDECAR_PYTHON` if it is not at
`<package>/.venv/bin/python`.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GUI_OPERATOR_DISPLAY` | `DISPLAY` | X display to control |
| `GUI_OPERATOR_WIDTH` / `HEIGHT` | `1280` / `800` | Target screen geometry |
| `GUI_OPERATOR_PERCEPTION_PROFILE` | `p1_scaffolded` | `p1_scaffolded`, `p0_raw`, `p0_scaffolded` |
| `GUI_OPERATOR_SIDECAR_PYTHON` | `<package>/.venv/bin/python` | Sidecar Python |
| `GUI_OPERATOR_M5_ENABLED` | `0` | M5 media parameters |
| `GUI_OPERATOR_AUDIO_ENABLED` / `MICROPHONE_ENABLED` | `0` | Audio input (explicit permission) |
| `GUI_OPERATOR_HUMAN_INPUT_MONITOR` | `1` | Physical-input takeover |

The full engineering reference is in `README.md` in this package.

Large-display note: the default bundle caps target 1280x800. For a 2560x1600 desktop, raise `GUI_OPERATOR_BUNDLE_ALLOWANCE` to 10000, `GUI_OPERATOR_BUNDLE_IMAGE_CAP` to 6000 and `GUI_OPERATOR_BUNDLE_TOTAL_CAP` to 8000; otherwise the main image is rejected with `BUDGET_EXCEEDED`.

## Scope

Not included in this release: P2 independent grounding, `cdp_input`, native audio/video model content, and human-only acceptance. These are documented limitations, not passed capabilities.

## Safety

A dedicated/isolated X11 display is strongly recommended. A live desktop can be targeted, but the plugin captures the whole screen and sends real input; if the DSH UI shares that display, use another device for the UI or disable physical-input takeover for the trial. Provider credentials are not passed to the sidecar. Raw audio is a sensitive blob and is not model-exposed. OCR and ASR text are untrusted environment content. Keep the DSH profile and its data directory private.

## License

MIT.
