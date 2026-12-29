import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { GuiOperatorService } from '../../dist/service.js'

function hostConfig() {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-m1-'))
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
    exposureProvider: 'p',
    auditPath: path.join(dataDir, 'host-audit.jsonl'),
  }
}

function bundle() {
  return {
    schema_version: 'gui.observation/v0',
    observation_id: 'obs_1',
    episode_id: 'ep_1',
    target_id: 'vm_linux_0/display_0',
    visual_purity: 'P1',
    modalities: ['screen'],
    sources: ['SCREEN_RAW', 'SCREEN_DERIVED', 'CONTROL'],
    slots: [
      {
        sensor: 'capture',
        kind: 'image',
        ref: 'blob://sha256/image',
        raw_frame_id: 'f1',
        view_id: 'view_1',
        rendering: 'scaffolded',
        provenance: { source_class: 'SCREEN_DERIVED', visual_purity: 'P1', chain: ['capture', 'ocr', 'scaffold'] },
        geometry: { space: 'screen_px', x: 0, y: 0, width: 1280, height: 800 },
        view: {
          transform: {
            source_rect: { x: 0, y: 0, width: 1280, height: 800 },
            scale: 1,
            output: { width: 1280, height: 800 },
          },
          overlay_manifest: { grid: { step: 64 }, som_boxes: [{ ref: 'e1' }] },
        },
        prio: 0,
      },
      {
        sensor: 'ocr',
        kind: 'text_boxes',
        raw_frame_id: 'f1',
        items: [{ ref: 'e1', bbox: [100, 200, 300, 240], text: 'START', confidence: 0.99, raw_frame_id: 'f1' }],
        model: 'rapidocr_onnxruntime',
        model_version: 'rapidocr_onnxruntime/1.4.4',
        min_confidence: 0.6,
        max_items: 80,
        truncated: false,
        omitted_count: 0,
        space: 'screen_px',
        provenance: { source_class: 'SCREEN_DERIVED', visual_purity: 'P1', chain: ['capture', 'ocr'] },
        prio: 1,
      },
    ],
    events: [],
    control_hints: [],
    perception: { profile: 'p1_scaffolded', rendering: 'scaffolded', ocr_dropped: false, ocr_required: true },
    stability: { stable: true, observed_frames: 2 },
    control: { previous_action: null, source: 'AGENT_GENERATED' },
  }
}

function service() {
  const svc = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  svc.resolveRoute = async () => ({ provider: 'p', model: 'm', hasImage: true })
  return svc
}

test('M1 model projection keeps structured OCR, view transform and route preview calibration', async () => {
  const svc = service()
  const previewBytes = Buffer.from('preview-bytes')
  const ref = { attachmentId: 'sha256:abc', name: 'gui-obs_1.png', width: 1280, height: 800, mediaType: 'image/png' }
  const attachments = {
    async saveImages() { return [ref] },
    async readImageRequest() {
      return {
        variantId: 'variant-1',
        attachment: ref,
        data: previewBytes,
        mediaType: 'image/jpeg',
        bytes: previewBytes.length,
        width: 640,
        height: 400,
      }
    },
  }
  const llm = {
    imageRequestTarget() { return { width: 640, height: 400, maxBytes: 300000 } },
  }
  const agent = {
    session: { id: 'sess-m1' },
    ctx: { get(name) { return name === 'attachments' ? attachments : name === 'llm' ? llm : undefined } },
  }
  svc.sidecar = {
    async call(method) {
      assert.equal(method, 'blob.get')
      return {
        episode_id: 'ep_1',
        observation_id: 'obs_1',
        raw_frame_id: 'f1',
        view_id: 'view_1',
        ref: 'blob://sha256/image',
        raw_hash: 'sha256:raw',
        view_hash: 'sha256:view',
        media_type: 'image/png',
        bytes: 1,
        data_base64: Buffer.from('png').toString('base64'),
      }
    },
  }
  const result = await svc.modelValue(agent, {}, { ...bundleToObservation(), bundle: bundle() })
  assert.equal(result.observation_id, 'obs_1')
  assert.equal(result.visual_purity, 'P1')
  assert.equal(result.environment_slots.length, 2)
  assert.equal(result.ocr.items[0].ref, 'e1')
  assert.equal(result.view.transform.source_rect.width, 1280)
  assert.equal(result.route_preview.target.width, 640)
  assert.equal(result.route_preview.preview.width, 640)
  assert.equal(result.route_preview.preview.height, 400)
  assert.equal(result.route_preview.preview.media_type, 'image/jpeg')
  assert.equal(result.route_preview.preview.hash, 'sha256:' + createHash('sha256').update(previewBytes).digest('hex'))
  assert.equal(result.route_preview.preview.verified_bytes, true)
  assert.equal(result.route_preview.projection.view_to_preview_scale_x, 0.5)
  assert.equal(result.route_preview.projection.screen_to_preview_scale_x, 0.5)
  assert.equal(result.route_preview.projection.screen_to_preview_origin[0], 0)
  assert.equal(result.image.attachment_id, 'sha256:abc')
  assert.equal(result.content[0].type, 'text')
  assert.equal(result.content[1].type, 'image')
  const env = svc.environment.all()
  assert.equal(env.length, 1)
  assert.equal(env[0].preview_hash, result.route_preview.preview.hash)
  assert.equal(env[0].view_hash, 'sha256:view')
  assert.equal(env[0].ocr_item_count, 1)
})

function bundleToObservation() {
  const b = bundle()
  return {
    episode_id: b.episode_id,
    observation_id: b.observation_id,
    target_id: b.target_id,
    bundle: b,
  }
}

test('M1 ref resolution uses the current OCR bbox with one half-up rounding and provenance', () => {
  const svc = service()
  svc.observationBundles.set('obs_1', bundle())
  const resolved = svc.resolveRefAction({ type: 'click', ref: 'e1' }, 'obs_1')
  assert.equal(resolved.x, 200)
  assert.equal(resolved.y, 220)
  assert.equal(resolved.ref, 'e1')
  assert.equal(resolved.ref_view_id, 'view_1')
  assert.deepEqual(resolved.ref_bbox, [100, 200, 300, 240])
  assert.throws(() => svc.resolveRefAction({ type: 'click', ref: 'missing' }, 'obs_1'), error => error.code === 'TRANSFORM_MISMATCH')
  const ambiguous = bundle()
  ambiguous.slots[1].items.push({ ...ambiguous.slots[1].items[0] })
  svc.observationBundles.set('obs_ambiguous', ambiguous)
  assert.throws(() => svc.resolveRefAction({ type: 'click', ref: 'e1' }, 'obs_ambiguous'), error => error.code === 'TRANSFORM_MISMATCH')
  assert.throws(() => svc.resolveRefAction({ type: 'click', ref: 'e1', x: 1, y: 2 }, 'obs_1'), error => error.code === 'SCHEMA_UNSUPPORTED')
  assert.throws(() => svc.resolveRefAction({ type: 'click', ref: 'e1' }, 'obs_old'), error => error.code === 'STALE_OBSERVATION')
})

test('M1 zoomAgent maps planned w/h to the sidecar View service and needs no OS input', async () => {
  const svc = service()
  const calls = []
  svc.mappings.set('sess-m1', { episodeId: 'ep_1', sessionId: 'sess-m1', targetId: 'vm_linux_0/display_0', runProfileHash: 'sha256:rp' })
  svc.resolveRoute = async () => ({ provider: 'p', model: 'm', hasImage: true })
  svc.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.heartbeat') return {}
      if (method === 'budget.grant') return { episode_id: 'ep_1', reserved: 100, dropped: [], grant_id: 'bdg_test' }
      if (method === 'view.zoom') {
        return { observation_id: 'obs_2', bundle: bundle(), view: { id: 'view_2', transform: { source_rect: { x: 10, y: 10, width: 100, height: 80 } } } }
      }
      throw new Error('unexpected ' + method)
    },
  }
  svc.modelValue = async () => ({ zoomed: true })
  const agent = { session: { id: 'sess-m1' }, ctx: { get() { return undefined } } }
  const result = await svc.zoomAgent(agent, {}, { observation_id: 'obs_1', action: { type: 'zoom', x: 10, y: 10, w: 100, h: 80, scale: 2, raw: false } })
  assert.deepEqual(result, { zoomed: true })
  const zoom = calls.find(call => call.method === 'view.zoom')
  assert.equal(zoom.params.width, 100)
  assert.equal(zoom.params.height, 80)
  assert.equal(zoom.params.raw, false)
  assert.equal(calls.some(call => call.method === 'act.receive' || call.method === 'act.execute'), false)
})
