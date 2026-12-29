# ADR-006: Computer Use provider coexistence

- Status: accepted for M0
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded evidence; independent review pending

## Decision

The Host reads the public `computerUse` registry's `providerName` before
activation. If an existing provider is registered, it refuses the M0 graphic
path with `POLICY_DENIED` and records a `provider.conflict` audit event. The M0
test profile installs no Computer Use provider (package list checked), so no
conflict exists in the recorded run.

M0 does not register itself into that registry. Its authority is its own
agent-scoped tools and target lease; the check prevents silently running two
input authorities in one profile.

## Why

- The registry exposes an explicit exclusive provider slot; reading the public
  `providerName` avoids guessing provider names or inspecting private state.
- The plan forbids silently sharing a provider slot or treating a provider name
  as an execution lease.

## Alternatives

- Ignore the registry and register anyway: rejected because two pointer
  authorities would make the source of input ambiguous.
- Reuse an existing provider: the plan allows this only if public interfaces
  prove compatibility; M0 did not perform that compatibility spike, so it is not
  assumed.
- Rename the provider to avoid collision: names are not authority; this is
  rejected.

## Evidence and failure condition

`GuiOperatorService.assertNoComputerUseProvider()` is called in plugin apply and
again at each graphic agent activation. A Host unit test supplies
`providerName='macos'` and asserts a `POLICY_DENIED` refusal and audit. The
recorded `graphic-dev` profile dependency list has no CUA bundle and the composed
configuration has no CUA provider row.

If the registry is absent, M0 does not pretend a provider exists. If a provider
is added later, profile activation must be re-run and the conflict path must
still fail closed.
