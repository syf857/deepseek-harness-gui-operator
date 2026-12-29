# ADR-001: Linux X11 reference target

- Status: accepted for M0
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded evidence; independent review pending

## Decision

M0 uses a single Linux X11 display at 1280×800, 100% scale. The evidence display
is an isolated Xephyr `:99`; the user's live display is never an input target.
The reference VM image is not created in M0; Xephyr is the isolated substitute.

## Why

- Raw screen capture can be implemented with `mss` and XTest input with
  `python-xlib` without injecting a DOM or accessibility tree.
- One fixed geometry makes the `screen_px` contract and out-of-bounds rejection
  unambiguous.
- Xephyr lets destructive smoke tests run without operating the host desktop.

## Alternatives rejected for M0

- Wayland: no portable XTest-equivalent path in the selected stack.
- macOS/Windows: no validated provider or permission model in this spike.
- Multi-monitor/HiDPI: coordinate transforms need a calibration layer that is
  explicitly outside M0.

## Evidence and failure condition

`sidecar/sensors/capture.py` rejects any frame whose geometry differs from the
configured 1280×800. `sidecar/actuators/x11.py` rejects coordinates outside the
same geometry before XTest. The live smoke records 10/10 START clicks on the
fixed Tk target.

If a real target platform is required, this ADR must be replaced and every
coordinate, permission and gate test re-run; M0 must not claim cross-OS support.
