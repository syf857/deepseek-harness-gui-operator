import assert from 'node:assert/strict'
import test from 'node:test'

import { createTransportTap } from '../../dist/transport-tap.js'

const ATTACHMENT_ID = 'sha256:' + 'a'.repeat(64)
const PREVIEW_BYTES = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFElEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==',
  'base64',
)

function fakeService(overrides = {}) {
  const events = []
  const env = {
    attachment_id: ATTACHMENT_ID,
    name: 'gui-obs_00000001.png',
    preview_hash: 'sha256:' + requireHash(PREVIEW_BYTES),
    preview_width: 2,
    preview_height: 2,
    visual_purity: 'P1',
    observation_id: 'obs_1',
    view_id: 'view_1',
  }
  return {
    events,
    env,
    service: {
      environmentAttachment(id, name) {
        if (id !== ATTACHMENT_ID) return undefined
        if (name !== undefined && name !== env.name) return undefined
        return env
      },
      isGraphicSession() { return true },
      runProfileHashForSession() { return 'sha256:run-profile' },
      recordExposure(event) { events.push(event) },
      ...overrides,
    },
  }
}

import { createHash } from 'node:crypto'
function requireHash(bytes) {
  return createHash('sha256').update(bytes).digest('hex')
}

function normalizeAccess(path = '/home/example/.dsh/normalized/gui-obs_00000001.png') {
  return ` Normalized copy (read-only; may be resized or re-encoded): "${path}" (2x2px, image/png). Source dimensions, format, and byte size may differ. Copy to a writable path ending in .png before editing.`
}

function handleText(withPath = true) {
  const base = `Image "gui-obs_00000001.png" (${ATTACHMENT_ID}); request preview 2x2px. It may be resized or re-encoded; source dimensions, format, and byte size may differ.`
  return withPath
    ? base.replace(' It may be resized or re-encoded; source dimensions, format, and byte size may differ.', normalizeAccess())
    : base
}

function body(fileId = 'file-1') {
  return JSON.stringify({
    model: 'deepseek-flash',
    tools: [{ name: 'gui_observe' }, { name: 'gui_act' }],
    messages: [
      {
        role: 'user',
        content: [
          { type: 'text', text: handleText() },
          { type: 'image', source: { type: 'file', file_id: fileId } },
          {
            type: 'text',
            text: JSON.stringify({
              schema_version: 'gui.observation/v0',
              producer: 'dsh-gui-operator/m1',
              environment_slots: ['screen', 'ocr'],
              observation_id: 'obs_1',
            }),
          },
        ],
      },
    ],
  })
}

function responseJson(value) {
  return new Response(JSON.stringify(value), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

test('M1 transport tap records upload, redacts provider paths, proves actual bytes and SENT', async () => {
  const { events, service } = fakeService()
  let uploaded = null
  let sentBody = null
  let sentHeaders = null
  const baseFetch = async (url, init) => {
    if (String(url).endsWith('/files')) {
      uploaded = init?.body
      return responseJson({ id: 'file-1', bytes: PREVIEW_BYTES.length })
    }
    sentBody = init?.body
    sentHeaders = new Headers(init?.headers)
    return new Response('data: {"choices":[]}\n\n', { status: 200 })
  }
  const tap = createTransportTap({ baseFetch, service, provider: 'deepseek-official' })
  const form = new FormData()
  form.set('file', new File([PREVIEW_BYTES], 'dshfile_obs_00000001-1.png', { type: 'image/png' }))
  const uploadResponse = await tap.fetch('https://api.deepseek.com/anthropic/files', {
    method: 'POST',
    body: form,
  })
  assert.equal(uploadResponse.status, 200)
  assert.ok(uploaded instanceof FormData)

  const request = await tap.fetch('https://api.deepseek.com/anthropic/messages', {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      'x-deepseek-harness-session-id': 'sess-m1',
      'x-deepseek-harness-compact': '1',
    },
    body: body(),
  })
  assert.equal(request.status, 200)
  await new Promise(resolve => setTimeout(resolve, 20))
  assert.equal(typeof sentBody, 'string')
  assert.equal(sentBody.includes('Normalized copy (read-only'), false)
  assert.equal(sentBody.includes('/home/example/.dsh/normalized'), false)
  assert.equal(sentBody.includes('request preview 2x2px'), true)
  assert.equal(sentHeaders.get('x-deepseek-harness-session-id'), 'sess-m1')
  assert.equal(sentHeaders.get('content-type'), 'application/json')

  const kinds = events.map(event => event.kind)
  assert.deepEqual(kinds, ['file_upload', 'intent', 'sent', 'ack'])
  const fileEvent = events[0]
  assert.equal(fileEvent.file_id, 'file-1')
  const intent = events[1]
  assert.equal(intent.session_id, 'sess-m1')
  assert.equal(intent.purpose, 'compaction')
  assert.equal(intent.provider, 'deepseek-official')
  assert.equal(intent.model, 'deepseek-flash')
  assert.equal(intent.run_profile_hash, 'sha256:run-profile')
  assert.equal(intent.tools.includes('gui_observe'), true)
  assert.equal(intent.normalized_path_fields_redacted, 1)
  assert.equal(intent.normalized_path_present_after, false)
  assert.equal(intent.environment_metadata_count, 1)
  assert.equal(intent.ocr_metadata_count, 1)
  assert.equal(intent.visual_image_count, 1)
  assert.equal(intent.visual_images[0].pixels_verified, true)
  assert.equal(intent.visual_images[0].actual_hash, 'sha256:' + requireHash(PREVIEW_BYTES))
  assert.equal(intent.all_actual_pixels_verified, true)
  const sent = events[2]
  assert.equal(sent.http_status, 200)
  assert.equal(sent.visual_image_count, 1)
  const ack = events[3]
  assert.equal(ack.http_status, 200)
  assert.ok(ack.first_chunk_bytes > 0)
})

test('M1 transport tap records intent and failure but never SENT when fetch fails', async () => {
  const { events, service } = fakeService()
  const baseFetch = async () => { throw new Error('provider down') }
  const tap = createTransportTap({ baseFetch, service, provider: 'deepseek-official' })
  await assert.rejects(
    tap.fetch('https://api.deepseek.com/anthropic/messages', {
      method: 'POST',
      headers: { 'x-deepseek-harness-session-id': 'sess-fail' },
      body: body(),
    }),
    /provider down/,
  )
  assert.deepEqual(events.map(event => event.kind), ['intent', 'failed'])
  assert.equal(events.some(event => event.kind === 'sent'), false)
})

test('M1 transport tap audits graphic requests without environment content as excluded', async () => {
  const { events, service } = fakeService()
  const baseFetch = async () => new Response('{}', { status: 200 })
  const tap = createTransportTap({ baseFetch, service, provider: 'deepseek-official' })
  await tap.fetch('https://api.deepseek.com/anthropic/messages', {
    method: 'POST',
    headers: { 'x-deepseek-harness-session-id': 'sess-empty' },
    body: JSON.stringify({ model: 'deepseek-flash', messages: [{ role: 'user', content: 'hello' }] }),
  })
  assert.deepEqual(events.map(event => event.kind), ['excluded'])
  assert.equal(events[0].has_environment_content, false)
})

test('M1 transport tap redacts an offloaded env image and records it separately', async () => {
  const { events, service } = fakeService()
  let sentBody = null
  const baseFetch = async (url, init) => {
    sentBody = init?.body
    return new Response('{}', { status: 200 })
  }
  const tap = createTransportTap({ baseFetch, service, provider: 'deepseek-official' })
  const offloaded = `[image omitted to fit request image limits; "gui-obs_00000001.png" (${ATTACHMENT_ID}).${normalizeAccess()}]`
  await tap.fetch('https://api.deepseek.com/anthropic/messages', {
    method: 'POST',
    headers: { 'x-deepseek-harness-session-id': 'sess-offload' },
    body: JSON.stringify({
      model: 'deepseek-flash',
      messages: [{ role: 'user', content: [{ type: 'text', text: offloaded }] }],
    }),
  })
  assert.equal(typeof sentBody, 'string')
  assert.equal(sentBody.includes('Normalized copy (read-only'), false)
  const intent = events.find(event => event.kind === 'intent')
  assert.equal(intent.visual_image_count, 0)
  assert.equal(intent.offloaded_images.length, 1)
  assert.equal(intent.offloaded_images[0].attachment_id, ATTACHMENT_ID)
})

test('M1 transport tap records environment content from a non-graphic session', async () => {
  const { events, service } = fakeService({ isGraphicSession() { return false } })
  const baseFetch = async () => new Response('{}', { status: 200 })
  const tap = createTransportTap({ baseFetch, service, provider: 'deepseek-official' })
  await tap.fetch('https://api.deepseek.com/anthropic/messages', {
    method: 'POST',
    headers: { 'x-deepseek-harness-session-id': 'other-session' },
    body: JSON.stringify({
      model: 'deepseek-flash',
      messages: [{
        role: 'user',
        content: [
          { type: 'text', text: handleText() },
          { type: 'image', source: { type: 'file', file_id: 'file-other' } },
        ],
      }],
    }),
  })
  assert.equal(events.some(event => event.kind === 'intent'), true)
  assert.equal(events.some(event => event.kind === 'sent'), true)
  assert.equal(events.some(event => event.kind === 'excluded'), false)
})

test('M1 transport tap records a provider rejection and a later offload-only retry without visual SENT', async () => {
  const { events, service } = fakeService()
  const baseFetch = async (url, init) => {
    const body = JSON.parse(String(init.body))
    const isOffload = JSON.stringify(body).includes('image omitted to fit request image limits')
    if (!isOffload) return new Response('{"error":{"code":"IMAGE_OFFLOAD_REQUIRED"}}', { status: 413 })
    return new Response('{}', { status: 200 })
  }
  const tap = createTransportTap({ baseFetch, service, provider: 'deepseek-official' })
  await tap.fetch('https://api.deepseek.com/anthropic/messages', {
    method: 'POST',
    headers: { 'x-deepseek-harness-session-id': 'sess-offload-retry' },
    body: body(),
  })
  const offloaded = `[image omitted to fit request image limits; "gui-obs_00000001.png" (${ATTACHMENT_ID}).${normalizeAccess()}]`
  await tap.fetch('https://api.deepseek.com/anthropic/messages', {
    method: 'POST',
    headers: { 'x-deepseek-harness-session-id': 'sess-offload-retry' },
    body: JSON.stringify({
      model: 'deepseek-flash',
      messages: [{ role: 'user', content: [{ type: 'text', text: offloaded }] }],
    }),
  })
  const kinds = events.map(event => event.kind)
  assert.equal(kinds.includes('provider_rejected'), true)
  assert.equal(kinds.filter(kind => kind === 'sent').length, 1)
  const sent = events.find(event => event.kind === 'sent')
  assert.equal(sent.visual_image_count, 0)
  assert.equal(sent.offloaded_images.length, 1)
  const rejected = events.find(event => event.kind === 'provider_rejected')
  assert.equal(rejected.http_status, 413)
  assert.equal(rejected.http_ok, false)
})
