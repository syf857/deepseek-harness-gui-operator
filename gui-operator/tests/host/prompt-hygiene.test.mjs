import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { installPromptHygiene } from '../../dist/prompt-section.js'
import { GuiOperatorService } from '../../dist/service.js'

function hostConfig() {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-prompt-'))
  return {
    presetId: 'graphic',
    targetId: 'vm_linux_0/display_0',
    display: ':99',
    width: 1280,
    height: 800,
    dataDir,
    sidecarCommand: '/bin/false',
    sidecarArgs: [],
    sidecarCwd: dataDir,
    leaseTtlS: 30,
    observationTtlS: 10,
    controllerHeartbeatTtlS: 15,
    clickPreMs: 80,
    clickPostMs: 80,
    sidecarRequestTimeoutMs: 1000,
    perceptionProfile: 'p1_scaffolded',
    exposureProvider: 'deepseek-official',
    auditPath: path.join(dataDir, 'host-audit.jsonl'),
  }
}

function graphicAgent(id = 'session-prompt') {
  return {
    id,
    ctx: {},
    session: { id, header: { agentPreset: 'graphic' }, seq: 0 },
  }
}

function serviceFor(agent) {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  service.registerAgent(agent)
  return service
}

test('assembly filter keeps only control sections and runtime contexts', async () => {
  const agent = graphicAgent()
  const service = serviceFor(agent)
  let handler
  installPromptHygiene({ on(_event, fn) { handler = fn } }, service)
  const result = await handler(
    null,
    { agent },
    async () => ({
      sections: [
        { name: 'harness:identity', text: 'identity' },
        { name: 'deployment:persona-prefix', text: 'persona' },
        { name: 'graphic-operator:rules', text: 'rules' },
        { name: 'harness:source', text: 'host checkout' },
        { name: 'app:web-surface', text: 'web URL' },
        { name: 'ui:deliverable-file-references', text: 'files' },
      ],
      contexts: [
        { name: 'approval:policy', text: 'approval' },
        { name: 'working-directory:current', text: 'host cwd' },
        { name: 'sandbox:policy', text: 'host sandbox' },
      ],
    }),
  )
  assert.deepEqual(result.sections.map(entry => entry.name), [
    'harness:identity',
    'deployment:persona-prefix',
    'graphic-operator:rules',
  ])
  assert.deepEqual(result.contexts.map(entry => entry.name), ['approval:policy'])
  assert.equal(JSON.stringify(result).includes('host checkout'), false)
  assert.equal(JSON.stringify(result).includes('/home/'), false)
  assert.equal(JSON.stringify(result).includes('http'), false)
})

test('non-graphic agents are not rewritten', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  let handler
  installPromptHygiene({ on(_event, fn) { handler = fn } }, service)
  const agent = { session: { id: 'standard', header: { agentPreset: 'standard' }, seq: 0 } }
  const original = { sections: [{ name: 'harness:source', text: 'ok' }], contexts: [] }
  const result = await handler(null, { agent }, async () => original)
  assert.equal(result, original)
})

test('request admission rejects non-GUI tools, hidden context and placeholders', () => {
  const agent = graphicAgent('session-inspect')
  const service = serviceFor(agent)
  const base = {
    sessionId: 'session-inspect',
    purpose: undefined,
    provider: 'deepseek-official',
    model: 'deepseek-flash',
    tools: [{ name: 'gui_act' }, { name: 'gui_observe' }],
    messages: [
      { role: 'system', content: [{ type: 'text', text: 'static rules' }] },
      {
        role: 'user',
        source: {
          kind: 'runtime-context',
          form: 'snapshot',
          sections: [{ name: 'approval:policy', text: 'Approval prompts are enabled.' }],
        },
        content: [{ type: 'text', text: '<system-reminder>approval</system-reminder>' }],
      },
    ],
  }
  assert.equal(service.inspectRequest(base).blocked, false)

  const badTool = { ...base, tools: [{ name: 'bash' }] }
  assert.equal(service.inspectRequest(badTool).blocked, true)

  const hidden = {
    ...base,
    messages: [
      ...base.messages,
      {
        role: 'user',
        source: { kind: 'runtime-context', sections: [{ name: 'working-directory:current' }] },
        content: [{ type: 'text', text: 'Current working directory: "/secret".' }],
      },
    ],
  }
  assert.equal(service.inspectRequest(hidden).blocked, true)

  const placeholder = {
    ...base,
    messages: [
      ...base.messages,
      {
        role: 'tool',
        source: { kind: 'tool' },
        content: [{ type: 'text', text: '[image omitted because this model accepts text only]' }],
      },
    ],
  }
  assert.equal(service.inspectRequest(placeholder).blocked, true)
})

test('request audit of a graphic request is session scoped', () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const record = {
    sessionId: 'not-graphic',
    tools: [{ name: 'bash' }],
    messages: [],
  }
  const inspection = service.inspectRequest(record)
  assert.equal(inspection.blocked, false)
  assert.equal(inspection.record.primary, true)
})

test('environment-bearing requests from another non-graphic session are audited and provider-gated', () => {
  const service = serviceFor(graphicAgent('graphic-env-map'))
  service.environment.record({
    attachment_id: 'sha256:' + 'b'.repeat(64),
    name: 'gui-obs_00000001.png',
    observation_id: 'obs_1',
    episode_id: 'ep_1',
    target_id: 't',
    raw_frame_id: 'f1',
    view_id: 'v1',
    view_hash: 'sha256:v',
    raw_frame_hash: 'sha256:r',
    preview_hash: 'sha256:p',
    preview_width: 1,
    preview_height: 1,
    preview_bytes: 1,
    preview_media_type: 'image/png',
    view_width: 1,
    view_height: 1,
    visual_purity: 'P1',
    sources: ['SCREEN_RAW', 'SCREEN_DERIVED'],
    ocr_item_count: 1,
    producer: 'dsh-gui-operator/m1',
    created_at: '2026-01-01T00:00:00Z',
  })
  const options = {
    sessionId: 'other-session',
    provider: 'deepseek-official',
    tools: [],
    messages: [{
      role: 'user',
      content: [{
        type: 'image',
        attachment: { attachmentId: 'sha256:' + 'b'.repeat(64), name: 'gui-obs_00000001.png' },
      }],
    }],
  }
  const supported = service.inspectRequest(options)
  assert.equal(supported.blocked, false)
  assert.equal(supported.record.has_environment_content, true)
  assert.equal(supported.record.environment_provider_supported, true)
  const unsupported = service.inspectRequest({ ...options, provider: 'other-provider' })
  assert.equal(unsupported.blocked, true)
  assert.match(unsupported.reason, /transport tap/)
})
