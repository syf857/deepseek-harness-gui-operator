import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { GRAPHIC_PERSONA_PREFIX, GRAPHIC_RULES } from '../../dist/prompt-section.js'
import { GuiOperatorService } from '../../dist/service.js'
import { installGraphicAgent } from '../../dist/tool-policy.js'

function hostConfig() {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-policy-'))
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

function fakeAgent() {
  const calls = { registered: [], restricted: [], guards: [], sections: [], contexts: [], listeners: [] }
  const tools = {
    register(definition) { calls.registered.push(definition) },
    restrict(value) { calls.restricted.push(value) },
    guard(handler) { calls.guards.push(handler) },
  }
  const systemPrompt = {
    section(value) { calls.sections.push(value) },
    context(value) { calls.contexts.push(value) },
  }
  const ctx = {
    tools,
    systemPrompt,
    on(event, handler) {
      calls.listeners.push({ event, handler })
      return () => {}
    },
  }
  return {
    agent: {
      id: 'session-policy',
      ctx,
      session: { id: 'session-policy', header: { agentPreset: 'graphic' }, seq: 0 },
    },
    calls,
  }
}

test('graphic agent gets GUI-only tools, scoped restriction, prompt and context shadows', () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const { agent, calls } = fakeAgent()
  service.registerAgent(agent)
  installGraphicAgent(agent, service)
  assert.deepEqual(calls.registered.map(tool => tool.name).sort(), ['gui_act', 'gui_observe'])
  assert.deepEqual(calls.restricted, [{ allow: [] }])
  assert.equal(calls.guards.length, 1)
  assert.equal(calls.guards[0]({ name: 'gui_observe' }), undefined)
  assert.equal(calls.guards[0]({ name: 'bash' }).info.code, 'POLICY_DENIED')
  assert.equal(calls.guards[0]({ name: 'subagent' }).info.code, 'POLICY_DENIED')
  assert.equal(calls.sections.length, 3)
  assert.equal(calls.sections[0].name, 'deployment:persona-prefix')
  assert.equal(calls.sections[0].text, GRAPHIC_PERSONA_PREFIX)
  assert.equal(calls.sections[1].name, 'graphic-operator:rules')
  assert.equal(calls.sections[1].text, GRAPHIC_RULES)
  assert.equal(calls.sections[2].name, 'graphic-operator:tips')
  assert.ok(calls.sections[2].text.includes('Optional control heuristics'))
  assert.equal(calls.contexts.length, 1)
  assert.deepEqual(
    {
      name: calls.contexts[0].name,
      required: calls.contexts[0].required,
      text: calls.contexts[0].text,
    },
    { name: 'working-directory:current', required: false, text: '' },
  )
  assert.equal(calls.listeners.length, 1)
  assert.equal(calls.listeners[0].event, 'tools/post-execute')
  assert.equal(calls.sections[0].interpolate, false)
  assert.equal(calls.sections[1].interpolate, false)
})

test('tool errors retain structured GUI codes in post-execute', async () => {
  const service = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  const { agent, calls } = fakeAgent()
  service.registerAgent(agent)
  installGraphicAgent(agent, service)
  const handler = calls.listeners[0].handler
  let passThrough = 0
  const next = async () => { passThrough += 1; return { kind: 'accept' } }
  const decision = await handler(
    { name: 'gui_act' },
    { isError: true, content: [{ type: 'text', text: 'STALE_OBSERVATION: old frame' }], error: { message: 'STALE_OBSERVATION: old frame' } },
    next,
  )
  assert.equal(passThrough, 0)
  assert.equal(decision.kind, 'block')
  assert.deepEqual(decision.info, { name: 'GuiOperatorError', code: 'STALE_OBSERVATION' })
  assert.deepEqual(decision.feedback, [{ type: 'text', text: 'STALE_OBSERVATION: old frame' }])
  // Non-GUI errors and non-CODE messages pass through.
  await handler({ name: 'bash' }, { isError: true, content: [], error: { message: 'STALE' } }, next)
  await handler({ name: 'gui_act' }, { isError: true, content: [], error: { message: 'plain error' } }, next)
  assert.equal(passThrough, 2)
})
