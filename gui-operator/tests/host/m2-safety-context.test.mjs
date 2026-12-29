import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { hostActionHash, normalizeHostAction } from '../../dist/action-normalize.js'
import { SafetyBroker } from '../../dist/safety.js'
import { GuiOperatorService } from '../../dist/service.js'
import { createTransportTap } from '../../dist/transport-tap.js'
import { installLlmAudit, installRouteGuard } from '../../dist/exposure-tap.js'

function hostConfig(overrides = {}) {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-m2-'))
  return {
    presetId: 'graphic', targetId: 'vm_linux_0/display_0', display: ':99', width: 1280, height: 800,
    dataDir, sidecarCommand: '/bin/false', sidecarArgs: [], sidecarCwd: dataDir,
    leaseTtlS: 30, observationTtlS: 10, controllerHeartbeatTtlS: 15, clickPreMs: 80, clickPostMs: 80,
    sidecarRequestTimeoutMs: 1000, perceptionProfile: 'p1_scaffolded', exposureProvider: 'deepseek-official',
    auditPath: path.join(dataDir, 'host-audit.jsonl'), ...overrides,
  }
}

test('M2 Host normalizer matches sidecar canonical hashes', () => {
  const cases = [
    [{ type: 'click', x: 10, y: 20 }, 'sha256:0910bb2d0e8845c2ab46a36ef98fff0605cd0972549c45168d70942635451084'],
    [{ type: 'click', x: 1, y: 2, button: 'right', clicks: 1 }, 'sha256:e6ea51722433b5f01766a9274c03cab2ed54ad1401822cfc4c49a151713abfef'],
    [{ type: 'drag', from: { x: 1, y: 2 }, to: { x: 3, y: 4 } }, 'sha256:afaa52792bfbd708c4b3c0a607598493972e77b7bb1676ce3b033f26d643e174'],
    [{ type: 'paste', text: '你好' }, 'sha256:c4cdef46c199aba4a8650c9a3ea5686d52449c1916433304b51525d8775c2de2'],
  ]
  for (const [raw, expected] of cases) {
    const normalized = normalizeHostAction(raw, 1280, 800)
    assert.equal(hostActionHash(normalized), expected)
  }
  assert.throws(() => normalizeHostAction({ type: 'type', text: '你好' }, 1280, 800), /ASCII only/)
  assert.throws(() => normalizeHostAction({ type: 'ask_user', intent: 'request_takeover' }, 1280, 800), /not an M2 sidecar/)
})

test('M2 task grants fail closed on scope, denied action and R3', () => {
  const broker = new SafetyBroker()
  broker.registerGrant('s', {
    task_id: 'task', allowed_targets: ['t'], allowed_actions: ['click', 'scroll'],
    allowed_scopes: ['fixture'], max_risk: 'R2', allowed_without_approval_risk: 'R1', approval_policy: 'ask',
  })
  broker.setScope('s', 'fixture')
  assert.equal(broker.evaluate('s', { type: 'click', x: 1, y: 1 }, 't').decision, 'allow')
  assert.equal(broker.evaluate('s', { type: 'scroll', x: 1, y: 1, dx: 0, dy: 1, unit: 'line' }, 't').decision, 'allow')
  assert.equal(broker.evaluate('s', { type: 'click', x: 1, y: 1, button: 'right' }, 't').decision, 'require_approval')
  assert.equal(broker.evaluate('s', { type: 'key', key: 'Delete', mods: ['ctrl', 'alt'] }, 't').decision, 'deny')
  assert.equal(broker.evaluate('s', { type: 'drag', from: { x: 1, y: 1 }, to: { x: 2, y: 2 } }, 't').decision, 'deny')
  assert.equal(broker.evaluate('s', { type: 'click', x: 1, y: 1 }, 'other-target').decision, 'deny')
  broker.setScope('s', 'other-app')
  assert.equal(broker.evaluate('s', { type: 'click', x: 1, y: 1 }, 't').decision, 'deny')
  broker.setScope('s', 'fixture')
  broker.registerGrant('s', {
    task_id: 'task2', allowed_targets: ['t'], allowed_actions: ['click'],
    sensitive_regions: [{ x: 10, y: 10, width: 20, height: 20, label: 'password' }],
    sensitive_policy: 'deny', max_risk: 'R2',
  })
  assert.equal(broker.evaluate('s', { type: 'click', x: 15, y: 15 }, 't').decision, 'deny')
})

test('M2 controlled ask_user only accepts fixed control intents', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const agent = { session: { id: 'ask-session' } }
  const result = await service.askUserAgent(agent, { callId: 'call-ask' }, { action: { type: 'ask_user', intent: 'request_takeover' } })
  assert.equal(result.asked, true)
  assert.equal(result.intent, 'request_takeover')
  assert.equal(result.answer, null)
  assert.equal(result.kind, 'HOST_CONTROL_REQUEST')
  await assert.rejects(
    service.askUserAgent(agent, { callId: 'call-ask2' }, { action: { type: 'ask_user', intent: 'what is the password?' } }),
    /intent must be/,
  )
  const lines = readFileSync(service.controlRequestsPath, 'utf8').trim().split('\n').map(line => JSON.parse(line))
  assert.equal(lines.length, 1)
  assert.equal(lines[0].intent, 'request_takeover')
})

async function approvalService(decision = 'allowed-once') {
  const requested = []
  return {
    requested,
    service: {
      async request(req) { requested.push(req); return decision },
    },
  }
}

function approvalAgent(service, approval) {
  const agent = {
    id: 'm2-session',
    ctx: { get(name) { return name === 'approval' ? approval.service : undefined } },
    session: { id: 'm2-session', header: { agentPreset: 'graphic' }, seq: 0 },
  }
  service.registerAgent(agent)
  service.resolveRoute = async () => ({ provider: 'deepseek-official', model: 'deepseek-flash', hasImage: true })
  service.modelValue = async (_agent, _exec, _observation, meta) => ({ content: [], action: meta })
  return agent
}

function approvalSidecar({ outcome = 'allowed-once' } = {}) {
  const calls = []
  const normalized = { type: 'click', x: 1, y: 2, button: 'right', clicks: 1 }
  const hash = hostActionHash(normalized)
  return {
    calls,
    normalized,
    hash,
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.resolve') return null
      if (method === 'episode.last') return null
      if (method === 'episode.open') return { episode_id: 'ep-risk', target_id: 't', run_profile_hash: 'sha256:rp' }
      if (method === 'act.receive') return { action_id: 'act-risk', state: 'RECEIVED', normalized_action: normalized, normalized_action_hash: hash }
      if (method === 'act.policy') return { state: 'RECEIVED' }
      if (method === 'approval.record') return { success: true, outcome }
      if (method === 'budget.grant') return { grant_id: 'bdg-risk', episode_id: 'ep-risk', reserved: 100, dropped: [] }
      if (method === 'act.execute') return { action_id: 'act-risk', outcome: 'EFFECT_OBSERVED', changed: false, input: {}, observation: { observation_id: 'obs-next' } }
      if (method === 'act.deny') return { state: 'DENIED' }
      throw new Error(`unexpected sidecar method ${method}`)
    },
  }
}

test('M2 DSH Approval allowed-once binds action hash, TTL and one-time token', async () => {
  const approval = await approvalService('allowed-once')
  const service = new GuiOperatorService({ get(name) { return name === 'approval' ? approval.service : undefined } }, hostConfig())
  const agent = approvalAgent(service, approval)
  const sidecar = approvalSidecar()
  service.sidecar = sidecar
  const result = await service.actAgent(agent, { callId: 'call-risk', signal: new AbortController().signal }, {
    observation_id: 'obs-1', action: { type: 'click', x: 1, y: 2, button: 'right', clicks: 1 },
  })
  assert.equal(result.action.action_id, 'act-risk')
  assert.equal(approval.requested.length, 1)
  assert.equal(approval.requested[0].toolName, 'gui_act')
  assert.equal(approval.requested[0].callId, 'call-risk')
  assert.doesNotMatch(approval.requested[0].reason, /password/i)
  const methods = sidecar.calls.map(call => call.method)
  assert.deepEqual(methods, ['episode.resolve', 'episode.last', 'episode.open', 'act.receive', 'act.policy', 'approval.record', 'budget.grant', 'act.execute'])
  const record = sidecar.calls.find(call => call.method === 'approval.record').params
  assert.equal(record.action_hash, sidecar.hash)
  assert.equal(record.allowed_once, true)
  assert.equal(record.assistance.kind, 'HUMAN_APPROVAL')
  assert.equal(record.target_id, 't')
  assert.match(record.token_hash, /^sha256:[a-f0-9]{64}$/)
  const execute = sidecar.calls.find(call => call.method === 'act.execute').params
  assert.match(execute.approval_token, /^atl_/)
  assert.equal(sidecar.calls.filter(call => call.method === 'act.execute').length, 1)
  const ledger = service.approvals.events()
  assert.ok(ledger.some(event => event.kind === 'approval.requested'))
  assert.ok(ledger.some(event => event.kind === 'approval.decided' && event.outcome === 'allowed-once'))
  assert.ok(ledger.some(event => event.kind === 'approval.sidecar_bound'))
  assert.equal(JSON.stringify(ledger).includes(execute.approval_token), false)
})

test('M2 rejected/unavailable approval denies before execute and records reason', async () => {
  const approval = await approvalService('rejected')
  const service = new GuiOperatorService({ get(name) { return name === 'approval' ? approval.service : undefined } }, hostConfig())
  const agent = approvalAgent(service, approval)
  const sidecar = approvalSidecar()
  service.sidecar = sidecar
  await assert.rejects(
    service.actAgent(agent, { callId: 'call-risk', signal: new AbortController().signal }, {
      observation_id: 'obs-1', action: { type: 'click', x: 1, y: 2, button: 'right', clicks: 1 },
    }),
    error => error.code === 'APPROVAL_REQUIRED',
  )
  assert.equal(sidecar.calls.some(call => call.method === 'act.execute'), false)
  const deny = sidecar.calls.find(call => call.method === 'act.deny')
  assert.ok(deny)
  assert.equal(deny.params.code, 'APPROVAL_REQUIRED')
  const record = sidecar.calls.find(call => call.method === 'approval.record')
  assert.equal(record.params.outcome, 'rejected')
  assert.equal(record.params.allowed_once, false)
})

test('M2 backend timeout aborts and cannot send input', async () => {
  const approval = { requested: [], service: { async request(req) { approval.requested.push(req); return new Promise(() => {}) } } }
  const service = new GuiOperatorService({ get(name) { return name === 'approval' ? approval.service : undefined } }, hostConfig())
  const agent = approvalAgent(service, approval)
  service.registerTaskGrant('m2-session', {
    task_id: 'timeout', allowed_actions: ['click'], allowed_without_approval_risk: 'R1',
    max_risk: 'R2', approval_policy: 'ask', approval_ttl_ms: 1000,
  })
  const sidecar = approvalSidecar()
  service.sidecar = sidecar
  await assert.rejects(
    service.actAgent(agent, { callId: 'call-timeout', signal: new AbortController().signal }, {
      observation_id: 'obs-1', action: { type: 'click', x: 1, y: 2, button: 'right', clicks: 1 },
    }),
    error => error.code === 'APPROVAL_REQUIRED',
  )
  assert.equal(sidecar.calls.some(call => call.method === 'act.execute'), false)
  assert.equal(sidecar.calls.some(call => call.method === 'act.deny'), true)
})

test('M2 context policy projects two images, prunes one old tool result and adds checkpoint', async () => {
  const attachment = (index) => {
    const id = 'sha256:' + String(index).repeat(64)
    return { id, name: `gui-obs_0000000${index}.png`, provenance: { preview_hash: null, visual_purity: 'P1', name: `gui-obs_0000000${index}.png`, observation_id: `obs_${index}` } }
  }
  const images = [1, 2, 3, 4].map(attachment)
  const events = []
  const environment = new Map(images.map(item => [item.id, item.provenance]))
  const service = {
    environmentAttachment(id) { return environment.get(id) },
    isGraphicSession() { return true },
    runProfileHashForSession() { return 'sha256:rp' },
    recordExposure(event) { events.push(event) },
    contextPolicy() {
      return {
        schema_version: 'gui.context-policy/v0', history_images: 2, tool_result_window: 2,
        checkpoint: { schema_version: 'gui.context-checkpoint/v0', source: 'AGENT_GENERATED', checkpoint_step: 8 },
      }
    },
  }
  const text = item => `Image "${item.name}" (${item.id}); request preview 2x2px.`
  const imageBlock = item => ({ type: 'image', source: { type: 'base64', media_type: 'image/png', data: Buffer.from('x').toString('base64') } })
  const body = JSON.stringify({
    model: 'deepseek-flash',
    system: 'base-system',
    tools: [{ name: 'gui_observe' }, { name: 'gui_act' }],
    messages: [
      {
        role: 'user', content: [
          { type: 'tool_result', tool_use_id: 't1', content: [{ type: 'text', text: text(images[0]) }, imageBlock(images[0])] },
          { type: 'tool_result', tool_use_id: 't2', content: [{ type: 'text', text: text(images[1]) }, imageBlock(images[1])] },
          { type: 'tool_result', tool_use_id: 't3', content: [{ type: 'text', text: text(images[2]) }, imageBlock(images[2])] },
        ],
      },
      { role: 'user', content: [{ type: 'text', text: text(images[3]) }, imageBlock(images[3])] },
    ],
  })
  let sentBody = null
  const tap = createTransportTap({
    baseFetch: async (_url, init) => { sentBody = init?.body; return new Response('{}', { status: 200 }) },
    service,
    provider: 'm2sim',
  })
  await tap.fetch('https://example.invalid/messages', {
    method: 'POST',
    headers: { 'x-deepseek-harness-session-id': 'sess-m2' },
    body,
  })
  assert.equal(typeof sentBody, 'string')
  const sent = JSON.parse(sentBody)
  assert.match(sent.system, /GUI_CONTEXT_CHECKPOINT source="AGENT_GENERATED"/)
  assert.equal(sent.messages.filter(message => message.role === 'user' && Array.isArray(message.content)).length, 2)
  const toolResults = []
  const imageCount = { value: 0 }
  const walk = value => {
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item?.type === 'tool_result') toolResults.push(item)
        if (item?.type === 'image') imageCount.value += 1
        walk(item)
      }
    } else if (value && typeof value === 'object') {
      for (const child of Object.values(value)) walk(child)
    }
  }
  walk(sent.messages)
  assert.equal(toolResults.length, 3)
  assert.equal(toolResults[0].content[0].text.includes('tool_result_window=2 pruned'), true)
  assert.equal(imageCount.value, 2)
  const intent = events.find(event => event.kind === 'intent')
  assert.equal(intent.visual_image_count, 2)
  assert.equal(intent.project_tool_result_pruned_count, 1)
  assert.equal(intent.project_omitted_image_count, 1)
  assert.equal(intent.context_checkpoint.checkpoint_step, 8)
  const sentEvent = events.find(event => event.kind === 'sent')
  assert.equal(sentEvent.project_omitted_image_count, 1)
})

test('M2 step budget rejects before a new model step and context checkpoint appears at step 8', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const agent = { session: { id: 'step-session', header: { agentPreset: 'graphic' }, seq: 0 } }
  service.registerAgent(agent)
  service.registerTaskGrant('step-session', {
    task_id: 'step-task', allowed_actions: ['click'], step_budget: 2, action_budget: 2,
  })
  service.inspectRequest = () => ({ blocked: false, record: { has_environment_content: true } })
  let guard
  let audit
  installRouteGuard({ on(_event, handler) { guard = handler; return () => {} } }, service)
  installLlmAudit({ on(_event, handler) { audit = handler; return () => {} } }, service)
  assert.equal(service.contextPolicy('step-session').checkpoint, null)
  audit({ sessionId: 'step-session' }, () => 'ok')
  audit({ sessionId: 'step-session' }, () => 'ok')
  assert.deepEqual(await guard({ agent, signal: new AbortController().signal }, async () => 'next'), { kind: 'reject' })
  for (let index = 0; index < 6; index += 1) audit({ sessionId: 'step-session' }, () => 'ok')
  assert.equal(service.modelStepCount('step-session'), 8)
  assert.equal(service.contextPolicy('step-session').checkpoint.checkpoint_step, 8)
})

test('M2 DSH Full access bypasses grant allowlist/R3 but is explicitly scoped', () => {
  const broker = new SafetyBroker()
  broker.registerGrant('s', {
    task_id: 'task', allowed_targets: ['t'], allowed_actions: ['click'],
    allowed_scopes: ['fixture'], max_risk: 'R2', allowed_without_approval_risk: 'R1',
    approval_policy: 'ask', action_budget: 1, step_budget: 1,
    sensitive_regions: [{ x: 10, y: 10, width: 20, height: 20, label: 'password' }],
    sensitive_policy: 'deny',
  })
  broker.setScope('s', 'other-app')
  // Normal policy still denies scope/target/R3/sensitive.
  assert.equal(broker.evaluate('s', { type: 'click', x: 15, y: 15 }, 't').decision, 'deny')
  assert.equal(broker.evaluate('s', { type: 'click', x: 1, y: 1 }, 'other-target').decision, 'deny')
  assert.equal(broker.evaluate('s', { type: 'key', key: 'Delete', mods: ['ctrl', 'alt'] }, 't').decision, 'deny')
  // Full access has the explicit DSH branch; no task allowlist, R3 or sensitive-region deny.
  for (const action of [
    { type: 'click', x: 1, y: 1 },
    { type: 'click', x: 15, y: 15 },
    { type: 'key', key: 'Delete', mods: ['ctrl', 'alt'] },
    { type: 'drag', from: { x: 1, y: 1 }, to: { x: 2, y: 2 } },
  ]) {
    const decision = broker.evaluate('s', action, 'other-target', true)
    assert.equal(decision.decision, 'allow')
    assert.equal(decision.rule_id, 'safety/dsh-full-access')
  }
  // A missing/garbage session does not silently become full access.
  assert.equal(broker.evaluate('missing', { type: 'click', x: 1, y: 1 }, 't').decision, 'allow')
  assert.equal(broker.evaluate('missing', { type: 'key', key: 'Delete', mods: ['ctrl', 'alt'] }, 't').decision, 'deny')
})

test('M2 Host reads DSH approval policy never as Full access', () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const neverAgent = { session: { id: 'full-session' }, ctx: { get(name) { return name === 'approval' ? { overrideOf() { return 'never' } } : undefined } } }
  const askAgent = { session: { id: 'ask-session' }, ctx: { get(name) { return name === 'approval' ? { overrideOf() { return 'ask' } } : undefined } } }
  const noOverrideAgent = { session: { id: 'default-session' }, ctx: { get() { return undefined } } }
  assert.equal(service.fullAccessFor(neverAgent), true)
  assert.equal(service.fullAccessFor(askAgent), false)
  assert.equal(service.fullAccessFor(noOverrideAgent), false)
})
