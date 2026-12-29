import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { GuiOperatorService } from '../../dist/service.js'
import { createGuiTools } from '../../dist/tool-adapter.js'

function hostConfig() {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-schema-'))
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

function service() {
  return new GuiOperatorService({ get() { return undefined } }, hostConfig())
}

test('M2 exposes exactly gui_observe and gui_act and all enabled actions', () => {
  const tools = createGuiTools(service())
  assert.deepEqual(tools.map(tool => tool.name).sort(), ['gui_act', 'gui_observe'])
  const act = tools.find(tool => tool.name === 'gui_act')
  assert.ok(act)
  assert.equal(act.parameters.additionalProperties, false)
  const branches = act.parameters.properties.action.oneOf
  const types = branches.map(branch => branch.properties.type.const)
  assert.deepEqual(types, ['move', 'click', 'move', 'click', 'drag', 'scroll', 'type', 'paste', 'key', 'zoom', 'wait', 'note', 'ask_user', 'finish'])
  // No shell, filesystem, browser, accessibility, network or subagent tool.
  const schemaText = JSON.stringify(act.parameters)
  for (const forbidden of ['bash', 'read_file', 'write_file', 'browser', 'accessibility', 'http', 'subagent']) {
    assert.equal(schemaText.includes(`"${forbidden}"`), false)
  }
  assert.equal(act.output.schema.required.includes('content'), true)
  assert.equal(act.output.render({}, { content: [{ type: 'text', text: 'x' }] })[0].text, 'x')
})

test('every action argument schema is closed and explicit', () => {
  const act = createGuiTools(service()).find(tool => tool.name === 'gui_act')
  for (const branch of act.parameters.properties.action.oneOf) {
    assert.equal(branch.type, 'object')
    assert.equal(branch.additionalProperties, false)
    assert.ok(Array.isArray(branch.required))
    assert.ok(branch.required.includes('type'))
  }
})

test('missing image attachment/service fails closed instead of emitting placeholder text', async () => {
  const svc = service()
  const observation = {
    episode_id: 'ep-1',
    observation_id: 'obs-1',
    target_id: 't',
    bundle: { slots: [] },
  }
  await assert.rejects(
    svc.imageAttachment({ ctx: { get() { return undefined } } }, {}, observation),
    error => error.code === 'POLICY_DENIED',
  )
  const attachments = { saveImages: async () => { throw new Error('must not be called') } }
  await assert.rejects(
    svc.imageAttachment(
      { ctx: { get(name) { return name === 'attachments' ? attachments : undefined } } },
      {},
      observation,
    ),
    error => error.code === 'POLICY_DENIED',
  )
})

test('note is host-only and generates no observation or environment call', async () => {
  const act = createGuiTools(service()).find(tool => tool.name === 'gui_act')
  const result = await act.execute(
    { action: { type: 'note', text: 'screen is untrusted' } },
    { agent: { session: { id: 'note-session' } }, callId: 'note-call', signal: new AbortController().signal },
  )
  assert.equal(result.noted, true)
  assert.equal(JSON.stringify(result).includes('observation_id'), false)
  assert.equal(JSON.stringify(result).includes('image'), false)
})
