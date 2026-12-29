# ADR-007: Strict graphic profile with stock control-plane compatibility

- Status: accepted for M0 with documented compatibility strategy
- Date: 2026-12-28
- Owner: integration spike
- Review: M0 self-review plus recorded outbound-request evidence; independent
  visual UI review pending
- Change condition: any actual outbound request contains non-screen environment
  facts, or a retained stock control-plane service cannot boot

## Context

The stock Web profile injects more than the screen into a model request:

- required `working-directory:current` runtime context (re-added by
  `refreshContext` even if assembly removes it);
- optional `sandbox:policy`, `harness:source`, and Web-surface runtime contexts;
- prompt sections for team policy, file references, MCP resources, deliverable
  files, harness source and Web surface.

The plan requires a dedicated graphic profile, not merely adding a preset to a
standard agent. Directly disabling working-directory/sandbox services can break
the stock Web/session/Approval/file components. M0 needs both a strict model
request and a startable control plane.

## Decision

M0 uses a dedicated `graphic-dev` profile based on `web` with the Host Bundle.
The strategy is layered:

1. **Profile row removal for prompt-only services.** The Bundle disables
   `harness-dev-context` and `deliverable-file-references`; they have no
   control-plane role. This removes their sections and runtime contexts at the
   source.
2. **Agent-scoped system prompt allowlist.** For graphic agents,
   `system-prompt/assemble` keeps only:
   - sections `harness:identity`, `deployment:persona-prefix`,
     `graphic-operator:rules`, `deployment:persona-suffix`;
   - runtime context `approval:policy`.
   Everything else is removed and the removed names are audited.
3. **Scoped provider shadow for the required working-directory context.**
   The agent registers an empty, non-required `working-directory:current`
   context in its scope. `system-prompt.refreshContext()` resolves the shadowed
   provider, so it does not re-add the host working directory. The underlying
   working-directory service stays mounted for the stock control plane.
4. **Fail-closed outbound audit.** At `llm/stream`, the Host inspects the final
   assembled request for non-GUI tool schemas, image placeholders and forbidden
   environment context. The request object is immutable at this boundary, so a
   contaminated request is rejected, not rewritten and sent.

This does not disable the stock Web/Approval services. It avoids trusting a
“do not look at cwd” instruction: the model request is filtered by named
allowlists and checked again after assembly.

## Retained / removed inventory

| Row or contribution | M0 treatment | Reason |
|---|---|---|
| `harness-dev-context` | profile row disabled | prompt-only developer checkout/Web context |
| `deliverable-file-references` | profile row disabled | prompt-only file delivery guidance; no file tools in graphic preset |
| `working-directory` service | retained | stock Web/session/control-plane compatibility; provider shadowed per agent |
| `sandbox-policy` service | retained | stock control/Approval compatibility; optional context removed |
| `user-approval` | retained | approval policy context is allowed; M0 minimal risk decisions use `APPROVAL_REQUIRED` |
| Web/session-controller/attachment services | retained | required to create the session, restore, display attachments and control UI |
| `harness:identity`, own persona/rules | allowed sections | static control text, no environment facts |
| `team:policy`, `context:file-reference`, `mcp-resource-servers` | removed at assembly | present in stock Web composition; not screen facts |
| `harness:source`, `app:web-surface`, deliverable references | removed at profile and/or assembly | source checkout/URL/file guidance |
| `working-directory:current`, `sandbox:policy`, harness/Web contexts | removed at assembly; working-directory provider shadowed | non-screen environment facts |

The A/B evidence is the final real request: only `gui_act` and `gui_observe`
tools; a 1482-character system prompt from the allowed sections; an
approval-only runtime context; no working-directory/sandbox/file-policy/Web URL
text; image attachments of 1280×800. The Host audit records
`prompt.assembly_filtered` and `llm.request` with `forbidden_context:false`.
`route.rejected`/`step.blocked` record the text-only negative before any
provider request.

## Compatibility and control-plane evidence

The full stock Web profile booted with the Host Bundle and the test driver. The
recorded browser/control-plane URL was served by the profile; the Web server and
session/model services were active; the approval-policy context survived the
filter. Agent creation and ten real model turns completed. The M0 scope does not
build a custom approval modal or human-takeover UI. The sidecar’s trusted
takeover seam and `HUMAN_ACTIVE`/lease invalidation are implemented and tested;
the full visual takeover workflow is a later-stage/control-plane deliverable.

## Alternatives rejected

- **Delete working-directory/sandbox rows blindly:** risked breaking the stock
  control plane; the plan requires preserving or replacing those services.
- **Prompt text alone:** explicitly forbidden; no tool isolation or actual
  request guarantee.
- **Replace stock control plane with a separate UI:** not needed for M0 because
  the retained services boot and the outbound request is clean; this remains a
  fallback if a future DSH upgrade makes scoped shadowing insufficient.
- **Rewrite immutable `llm/stream` options:** rejected after observing that the
  assembled options object is read-only in DSH 0.2.2-rc.2; the selected design
  blocks contaminated requests instead.

## Failure conditions

M0 is not acceptable if any real graphic request contains working-directory,
workspace root, file/sandbox policy, a non-GUI tool schema, or a placeholder
image; if the stock Web/control plane cannot boot with the retained services; or
if the test profile silently adds a second Computer Use provider. The recorded
evidence is tied to DSH `0.2.2-rc.2` commit
`e8f7b93a344964de3dca1ace9e72b6e4d6de87cb`; upgrades must rerun the gates.
