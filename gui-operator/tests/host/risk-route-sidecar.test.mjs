import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { SidecarClient } from '../../dist/sidecar-client.js'
import { GuiOperatorService } from '../../dist/service.js'

function hostConfig(overrides = {}) {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-risk-'))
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
    ...overrides,
  }
}

test('M2 safety defaults: R1 allow, R2 approval, R3 system chord deny', () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  assert.equal(service.assessAction({ type: 'click', button: 'left' }).decision, 'allow')
  assert.equal(service.assessAction({ type: 'click', button: 'right' }).decision, 'require_approval')
  assert.equal(service.assessAction({ type: 'key', key: 'F4', mods: ['alt'] }).decision, 'require_approval')
  assert.equal(service.assessAction({ type: 'key', key: 'x', mods: ['super'] }).decision, 'require_approval')
  assert.equal(service.assessAction({ type: 'key', key: 'Delete', mods: ['ctrl', 'alt'] }).decision, 'deny')
  assert.equal(service.assessAction({ type: 'key', key: 'c', mods: ['ctrl'] }).decision, 'allow')
})

test('image route preflight accepts image-capable models and rejects text-only models', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig({ exposureProvider: 'p' }))
  const makeAgent = modalities => ({
    ctx: {
      get(name) {
        assert.equal(name, 'llm')
        return {
          async resolveModelInfo() {
            return { inputModalities: modalities }
          },
        }
      },
    },
    session: { id: 'route', requestHeader: () => ({ config: { provider: 'p', model: 'm' } }) },
  })
  const image = await service.resolveRoute(makeAgent(['text', 'image']), undefined)
  assert.deepEqual(image, { provider: 'p', model: 'm', hasImage: true })
  await assert.rejects(service.resolveRoute(makeAgent(['text']), undefined), /POLICY_DENIED/)
})

test('high-risk host action is denied before act.execute and sends no input', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const agent = {
    id: 'risk-session',
    ctx: { get() { return undefined } },
    session: { id: 'risk-session', header: { agentPreset: 'graphic' }, seq: 0 },
  }
  service.registerAgent(agent)
  service.resolveRoute = async () => ({ provider: 'p', model: 'm', hasImage: true })
  const calls = []
  service.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.resolve') return null
      if (method === 'episode.last') return null
      if (method === 'episode.open') return { episode_id: 'ep-risk', target_id: 't' }
      if (method === 'act.receive') {
        return {
          action_id: 'act-risk',
          state: 'RECEIVED',
          normalized_action: { type: 'click', x: 1, y: 2, button: 'right', clicks: 1 },
        }
      }
      if (method === 'act.policy') return { state: 'RECEIVED', safety_decision: 'require_approval' }
      if (method === 'act.deny') return { state: 'DENIED' }
      throw new Error(`unexpected method ${method}`)
    },
  }
  await assert.rejects(
    service.actAgent(
      agent,
      { callId: 'call-risk', signal: new AbortController().signal },
      {
        observation_id: 'obs-1',
        action: { type: 'click', x: 1, y: 2, button: 'right', clicks: 1 },
      },
    ),
    error => error.code === 'APPROVAL_REQUIRED',
  )
  assert.deepEqual(calls.map(call => call.method), [
    'episode.resolve',
    'episode.last',
    'episode.open',
    'act.receive',
    'act.policy',
    'act.deny',
  ])
  assert.equal(calls.some(call => call.method === 'act.execute'), false)
})

test('sidecar child does not inherit provider credentials from host environment', async () => {
  const previous = process.env.DEEPSEEK_API_KEY
  const previousMonitor = process.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR
  process.env.DEEPSEEK_API_KEY = 'test-provider-secret-must-not-pass'
  process.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR = '0'
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-env-'))
  const script = `
    const readline = require('node:readline');
    const rl = readline.createInterface({ input: process.stdin });
    rl.on('line', line => {
      const request = JSON.parse(line);
      process.stdout.write(JSON.stringify({
        jsonrpc: '2.0',
        id: request.id,
        result: { protocol_version: 'gui.rpc/v0', env: process.env }
      }) + '\\n');
    });
  `
  const client = new SidecarClient(hostConfig({
    dataDir,
    sidecarCommand: process.execPath,
    sidecarArgs: ['-e', script],
    auditPath: path.join(dataDir, 'audit.jsonl'),
  }))
  try {
    const result = await client.call('health.check', {})
    assert.equal(result.env.DEEPSEEK_API_KEY, undefined)
    assert.equal(result.env.GUI_OPERATOR_TOKEN !== undefined, true)
    assert.equal(result.env.GUI_OPERATOR_DISPLAY, ':99')
    assert.equal(result.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR, '0')
  } finally {
    await client.close()
    if (previous === undefined) delete process.env.DEEPSEEK_API_KEY
    else process.env.DEEPSEEK_API_KEY = previous
    if (previousMonitor === undefined) delete process.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR
    else process.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR = previousMonitor
  }
})

test('fork closes the source session episode and never opens a replacement', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const calls = []
  service.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.resolve') return { episode_id: 'ep-parent', session_id: 'parent' }
      if (method === 'episode.close') return { episode_id: 'ep-parent', state: 'CLOSED' }
      if (method === 'episode.open') throw new Error('fork must not open an episode during creation')
      throw new Error(`unexpected method ${method}`)
    },
  }
  const agent = {
    session: {
      id: 'fork-session',
      header: { agentPreset: 'graphic', parentSession: 'parent', isSeeded: true },
      seq: 0,
    },
  }
  await service.closeForkSourceEpisode(agent)
  assert.deepEqual(calls.map(call => call.method), ['episode.resolve', 'episode.close'])
  assert.equal(calls[1].params.episode_id, 'ep-parent')
  assert.equal(calls[1].params.reason, 'FORKED_TO_NEW_SESSION')
})

test('finish does not open a fresh episode just to close it', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const calls = []
  service.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.resolve') return null
      throw new Error(`unexpected method ${method}`)
    },
  }
  let concluded = 0
  const agent = {
    session: { id: 'finish-session', header: { agentPreset: 'graphic' }, seq: 0 },
  }
  const result = await service.finishAgent(
    agent,
    { concludeTurn() { concluded += 1 } },
    { action: { type: 'finish', status: 'success', summary: 'finished' } },
  )
  assert.equal(result.finished, true)
  assert.equal(result.oracle_verified, false)
  assert.equal(concluded, 1)
  assert.deepEqual(calls.map(call => call.method), ['episode.resolve'])
  assert.equal(calls.some(call => call.method === 'episode.open'), false)
})

test('effective graphic preset is recorded once in the session log', () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const appended = []
  const agent = {
    session: {
      id: 'preset-session',
      header: { agentPreset: 'graphic' },
      seq: 0,
      snapshotEvents: () => [{ type: 'agent-preset/selected', data: { agentPreset: 'graphic' } }],
      append: (type, data) => appended.push({ type, data }),
    },
  }
  service.ensurePresetSelection(agent)
  assert.deepEqual(appended, [])

  agent.session.snapshotEvents = () => []
  service.ensurePresetSelection(agent)
  assert.deepEqual(appended, [{ type: 'agent-preset/selected', data: { agentPreset: 'graphic' } }])
})

test('an existing computer-use provider makes M0 fail closed', () => {
  const service = new GuiOperatorService(
    { get(name) { return name === 'computerUse' ? { providerName: 'macos' } : undefined } },
    hostConfig(),
  )
  assert.throws(
    () => service.assertNoComputerUseProvider(),
    error => error.code === 'POLICY_DENIED' && /computer-use provider/.test(error.message),
  )
})

test('seeded user fork without a parent id closes the active single-target episode', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  service.mappings.set('source-session', {
    episodeId: 'ep-source',
    sessionId: 'source-session',
    targetId: 't',
  })
  const calls = []
  service.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.close') return { episode_id: 'ep-source', state: 'CLOSED' }
      if (method === 'episode.open') throw new Error('fork must not open an episode during creation')
      throw new Error(`unexpected method ${method}`)
    },
  }
  await service.closeForkSourceEpisode({
    session: {
      id: 'fork-session',
      header: { agentPreset: 'graphic', isSeeded: true },
      seq: 0,
    },
  })
  assert.deepEqual(calls.map(call => call.method), ['episode.close'])
  assert.equal(calls[0].params.episode_id, 'ep-source')
  assert.equal(calls[0].params.reason, 'FORKED_TO_NEW_SESSION')
  assert.equal(service.mappings.has('source-session'), false)
})
