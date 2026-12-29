import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { GuiOperatorService } from '../../dist/service.js'
import { GuiError } from '../../dist/errors.js'
import { installEventTap } from '../../dist/event-tap.js'

function hostConfig() {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-m3-'))
  return {
    presetId: 'graphic', targetId: 'vm_linux_0/display_0', display: ':99', width: 1280, height: 800,
    dataDir, sidecarCommand: '/bin/false', sidecarArgs: [], sidecarCwd: dataDir,
    leaseTtlS: 30, observationTtlS: 10, controllerHeartbeatTtlS: 15,
    clickPreMs: 80, clickPostMs: 80, sidecarRequestTimeoutMs: 1000,
    perceptionProfile: 'p1_scaffolded', exposureProvider: 'p', auditPath: path.join(dataDir, 'host-audit.jsonl'),
    bundleAllowance: 6000, bundleOcrEstimate: 350, bundleGroundingEstimate: 0,
    bundleImageCap: 2000, bundleOcrCap: 400, bundleGroundingCap: 500, bundleTotalCap: 3000,
    tipsVersion: 'v1', p2GroundingRoute: null,
  }
}

function mapping() {
  return { episodeId: 'ep_m3', sessionId: 'sess-m3', targetId: 'vm_linux_0/display_0', runProfileHash: 'sha256:rp' }
}

function agent() {
  return { session: { id: 'sess-m3' }, ctx: { get() { return undefined } } }
}

test('M3 Host grants current-bundle budget before observe and records usage', async () => {
  const svc = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  svc.mappings.set('sess-m3', mapping())
  svc.resolveRoute = async () => ({ provider: 'deepseek-official', model: 'deepseek-flash', hasImage: true })
  const calls = []
  svc.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.heartbeat') return {}
      if (method === 'budget.grant') return { grant_id: 'bdg_1', episode_id: 'ep_m3', reserved: 1400, dropped: [] }
      if (method === 'observe.get') return { observation_id: 'obs_1', bundle: {} }
      if (method === 'usage.record') return {}
      if (method === 'event.publish') return { accepted: true, sequence: 1 }
      throw new Error('unexpected ' + method)
    },
  }
  svc.modelValue = async () => ({ ok: true })
  const result = await svc.observeAgent(agent(), {})
  assert.deepEqual(result, { ok: true })
  assert.deepEqual(calls.map(call => call.method), ['episode.heartbeat', 'budget.grant', 'observe.get'])
  const grant = calls.find(call => call.method === 'budget.grant').params
  assert.equal(grant.episode_id, 'ep_m3')
  assert.equal(grant.allowance, 6000)
  assert.equal(grant.image_estimate_method, 'fallback-area/1')
  assert.equal(grant.caps.image, 2000)
  assert.equal(grant.allocation.history_output_and_schema_owner, 'agent_loop')
  assert.equal(grant.allocation.occupied_history_tokens, null)
  await svc.recordUsage('sess-m3', {
    type: 'assistant/message',
    data: { usage: { inputTokens: 1234, outputTokens: 56, totalTokens: 1290 }, message: { source: { provider: 'deepseek-official', model: 'deepseek-flash' } }, turn: 1, step: 2 },
  })
  const usage = calls.find(call => call.method === 'usage.record')
  assert.equal(usage.params.episode_id, 'ep_m3')
  assert.equal(usage.params.usage.inputTokens, 1234)
  assert.equal(usage.params.source, 'assistant/message')
  await svc.publishControlEvent('sess-m3', { kind: 'usage.recorded', source_class: 'CONTROL', payload: { ok: true } })
  assert.equal(calls.some(call => call.method === 'event.publish'), true)
})

test('M3 BUDGET_EXCEEDED stops before observe', async () => {
  const svc = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  svc.mappings.set('sess-m3', mapping())
  svc.resolveRoute = async () => ({ provider: 'deepseek-official', model: 'deepseek-flash', hasImage: true })
  const calls = []
  svc.sidecar = {
    async call(method) {
      calls.push(method)
      if (method === 'episode.heartbeat') return {}
      if (method === 'budget.grant') throw new GuiError('BUDGET_EXCEEDED', 'no room for main image')
      throw new Error('unexpected ' + method)
    },
  }
  await assert.rejects(() => svc.observeAgent(agent(), {}), error => error.code === 'BUDGET_EXCEEDED')
  assert.deepEqual(calls, ['episode.heartbeat', 'budget.grant'])
})

test('M3 event tap forwards only graphic-session typed usage facts', async () => {
  const handlers = []
  const ctx = { on(name, handler) { handlers.push({ name, handler }); return () => undefined } }
  const seen = []
  const service = {
    isGraphicSession: id => id === 'graphic',
    recordUsage: async (id, event) => { seen.push(['usage', id, event.type]); },
    publishControlEvent: async (id, event) => { seen.push(['event', id, event.kind]); },
  }
  installEventTap(ctx, service)
  assert.equal(handlers[0].name, 'session/event')
  handlers[0].handler({ id: 'other' }, { type: 'assistant/message', data: {} })
  handlers[0].handler({ id: 'graphic' }, { type: 'assistant/message', data: { usage: { inputTokens: 1 } } })
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.deepEqual(seen, [['usage', 'graphic', 'assistant/message'], ['event', 'graphic', 'usage.recorded']])
})
