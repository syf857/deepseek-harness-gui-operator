import assert from 'node:assert/strict'
import { mkdtempSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { GuiOperatorService } from '../../dist/service.js'

function hostConfig(overrides = {}) {
  const dataDir = mkdtempSync(path.join(os.tmpdir(), 'gui-host-m5-'))
  return {
    presetId: 'graphic', targetId: 'vm_linux_0/display_0', display: ':99', width: 640, height: 480,
    dataDir, sidecarCommand: '/bin/false', sidecarArgs: [], sidecarCwd: dataDir,
    leaseTtlS: 30, observationTtlS: 10, controllerHeartbeatTtlS: 15, clickPreMs: 80, clickPostMs: 80,
    sidecarRequestTimeoutMs: 1000, perceptionProfile: 'p0_raw', exposureProvider: 'deepseek-official',
    auditPath: path.join(dataDir, 'host-audit.jsonl'),
    bundleAllowance: 6000, bundleOcrEstimate: 350, bundleGroundingEstimate: 0,
    bundleImageCap: 2000, bundleOcrCap: 400, bundleGroundingCap: 500, bundleTotalCap: 3000,
    tipsVersion: 'v1', p2GroundingRoute: null, historyImages: 2, toolResultWindow: 8, compressEvery: 8,
    outputReserveTokens: 2000, audioEnabled: true, microphoneEnabled: false, audioFixture: null, asrFixture: null,
    videoEnabled: true, videoMaxFrames: 2, videoIntervalMs: 5,
    ...overrides,
  }
}

function mapping(sessionId = 'sess-m5') {
  return { episodeId: 'ep_m5', sessionId, targetId: 'vm_linux_0/display_0', runProfileHash: 'sha256:rp' }
}

function agent(sessionId = 'sess-m5', ctxGet = () => undefined) {
  return { session: { id: sessionId }, ctx: { get: ctxGet } }
}

function audioBundle() {
  return {
    schema_version: 'gui.multimodal/v0', episode_id: 'ep_m5', target_id: 'vm_linux_0/display_0', observation_id: null,
    modalities: ['audio', 'asr'], visual_purity: null, modality_purity: { screen: null, video: null, audio: null },
    screen: null,
    video: { sensor: 'screen_short_frames', mode: 'fixed_sampling', interval_ms: 0, capture_seq_start: null, capture_seq_end: null, frame_budget: 0, frames: [], dropped: [], stable_wait_disabled: true },
    audio: { audio_id: 'aud_1', capture_window: { monotonic_start: 1, monotonic_end: 2 }, clock_domain: 'audio_device_0_monotonic', sample_rate: 16000, channels: 1, source_class: 'AUDIO_RAW', blob_ref: 'blob_1', linked_observation_id: null, links: [], raw_audio_model_exposed: false },
    asr: { source_class: 'AUDIO_DERIVED', model: 'fixture-asr', version: 'fixture-1', language: 'en', low_confidence_threshold: 0.6, injection_flag: false, segments: [{ start: 0.1, end: 0.4, text: 'ALERT TONE', confidence: 0.94, source_class: 'AUDIO_DERIVED', trust: 'UNTRUSTED_ENVIRONMENT_DATA', low_confidence: false, injection_suspected: false }] },
    modality_exposure: { model_route: 'deepseek-official/deepseek-flash', visual_sources: [], text_sources: ['AUDIO_DERIVED'], audio_raw_model_exposed: false, native_audio_content: false, native_video_content: false, native_route_status: 'ASR-derived + multi-frame images only; no native audio/video content block' },
    timing: { clock_domains: { screen: 'screen_capture_monotonic', audio: 'audio_device_0_monotonic' }, audio_capture_window: { monotonic_start: 1, monotonic_end: 2 }, note: 'test' },
    privacy: { permission: {}, raw_audio_model_exposed: false, raw_audio_in_report: false, asr_text_sensitive: true },
    dropped: [{ slot: 'video', reason: 'permission_or_disabled' }],
  }
}

function videoBundle() {
  const frame = { frame_id: 'f1', capture_seq: 3, capture_monotonic: 10.5, sequence_index: 0, source_class: 'SCREEN_RAW', visual_purity: 'P0', fresh: true, raw_hash: 'sha256:frame1', width: 640, height: 480 }
  return {
    schema_version: 'gui.multimodal/v0', episode_id: 'ep_m5', target_id: 'vm_linux_0/display_0', observation_id: null,
    modalities: ['video'], visual_purity: 'P0', modality_purity: { screen: null, video: 'P0', audio: null },
    screen: null,
    video: { sensor: 'screen_short_frames', mode: 'fixed_sampling', interval_ms: 5, capture_seq_start: 3, capture_seq_end: 3, frame_budget: 2, frames: [frame], dropped: [], stable_wait_disabled: true },
    audio: null, asr: null,
    modality_exposure: { model_route: 'deepseek-official/deepseek-flash', visual_sources: ['SCREEN_RAW'], text_sources: [], audio_raw_model_exposed: false, native_audio_content: false, native_video_content: false, native_route_status: 'ASR-derived + multi-frame images only; no native audio/video content block' },
    timing: { clock_domains: { screen: 'screen_capture_monotonic', audio: 'audio_device_0_monotonic' }, audio_capture_window: null, note: 'test' },
    privacy: { permission: {}, raw_audio_model_exposed: false, raw_audio_in_report: false, asr_text_sensitive: true },
    dropped: [{ slot: 'audio', reason: 'permission_or_disabled' }],
  }
}

test('M5 Host audio-only gui_observe returns AUDIO_DERIVED text, no image, no budget or attachment dependency', async () => {
  const svc = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  svc.mappings.set('sess-m5', mapping())
  svc.graphicSessionIds.add('sess-m5')
  svc.resolveRoute = async () => ({ provider: 'deepseek-official', model: 'deepseek-flash', hasImage: true })
  const calls = []
  svc.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.heartbeat') return {}
      if (method === 'multimodal.observe') return { bundle: audioBundle(), screen_observation: null }
      throw new Error('unexpected ' + method)
    },
  }
  const result = await svc.observeAgent(agent(), {}, undefined, { include_screen: false, include_audio: true })
  assert.equal(calls.some(call => call.method === 'budget.grant'), false)
  assert.equal(calls.some(call => call.method === 'observe.get'), false)
  assert.equal(result.visual_purity, null)
  assert.equal(result.sources.includes('AUDIO_DERIVED'), true)
  assert.equal(result.sources.includes('AUDIO_RAW'), false)
  assert.equal(result.content.filter(block => block.type === 'image').length, 0)
  assert.equal(result.content.filter(block => block.type === 'text').length, 1)
  assert.match(result.content[0].text, /ALERT TONE/)
  assert.match(result.content[0].text, /AUDIO_DERIVED/)
  assert.equal(result.modality_exposure.audio_raw_model_exposed, false)
  const inspection = svc.inspectRequest({
    sessionId: 'sess-m5', provider: 'other-provider', model: 'x', messages: [{ role: 'tool', content: result.content }], tools: [],
  })
  assert.equal(inspection.record.environment_metadata_count, 1)
  assert.equal(inspection.record.image_blocks, 0)
  assert.equal(inspection.blocked, true)
  assert.match(inspection.reason, /transport tap/)
})

test('M5 Host video-only gui_observe attaches ordered frames with route previews and no primary image', async () => {
  const refs = new Map()
  const attachments = {
    async saveImages(images) {
      const out = images.map(image => {
        const ref = { attachmentId: 'att_' + image.name.replace(/[^a-z0-9]/gi, '_'), name: image.name, width: 640, height: 480 }
        refs.set(ref.attachmentId, ref)
        return ref
      })
      return out
    },
    async readImageRequest(ref) {
      return { data: Buffer.from('preview'), width: 640, height: 480, mediaType: 'image/png', attachment: { attachmentId: 'prev_' + ref.attachmentId }, variantId: 'v1' }
    },
  }
  const llm = { imageRequestTarget() { return { width: 640, height: 480, maxBytes: 1000000 } } }
  const ctxGet = name => name === 'attachments' ? attachments : name === 'llm' ? llm : undefined
  const svc = new GuiOperatorService({ get() { return undefined } }, hostConfig())
  svc.mappings.set('sess-m5', mapping())
  svc.resolveRoute = async () => ({ provider: 'deepseek-official', model: 'deepseek-flash', hasImage: true })
  const calls = []
  svc.sidecar = {
    async call(method, params) {
      calls.push({ method, params })
      if (method === 'episode.heartbeat') return {}
      if (method === 'multimodal.observe') return { bundle: videoBundle(), screen_observation: null }
      if (method === 'video.frame.get') return { frame_id: params.frame_id, media_type: 'image/png', data_base64: Buffer.from('frame-1').toString('base64'), width: 640, height: 480 }
      throw new Error('unexpected ' + method)
    },
  }
  const result = await svc.observeAgent(agent('sess-m5', ctxGet), {}, undefined, { include_screen: false, include_video: true, video_frames: 1 })
  assert.equal(calls.some(call => call.method === 'budget.grant'), false)
  assert.equal(result.visual_purity, 'P0')
  assert.deepEqual(result.sources, ['SCREEN_RAW'])
  assert.equal(result.content.filter(block => block.type === 'image').length, 1)
  assert.equal(result.video_frames[0].image_index, 0)
  assert.equal(result.video_frames[0].route_preview.projection.source_rect.width, 640)
  assert.equal(result.content[1].type, 'text')
  assert.match(result.content[1].text, /SCREEN_RAW/)
})

test('M5 tool schema exposes media options only when media is enabled', async () => {
  const { createGuiTools } = await import('../../dist/tool-adapter.js')
  const baseline = new GuiOperatorService({ get() { return undefined } }, hostConfig({ audioEnabled: false, videoEnabled: false, microphoneEnabled: false, m5Enabled: false }))
  const media = new GuiOperatorService({ get() { return undefined } }, hostConfig({ audioEnabled: true, videoEnabled: true, microphoneEnabled: false, m5Enabled: true }))
  const baselineObserve = createGuiTools(baseline).find(tool => tool.name === 'gui_observe')
  const mediaObserve = createGuiTools(media).find(tool => tool.name === 'gui_observe')
  assert.deepEqual(Object.keys(baselineObserve.parameters.properties), [])
  assert.equal(baselineObserve.parameters.additionalProperties, false)
  assert.equal(mediaObserve.parameters.properties.include_video.type, 'boolean')
  assert.equal(mediaObserve.parameters.properties.include_audio.type, 'boolean')
  assert.equal(mediaObserve.parameters.properties.include_screen.type, 'boolean')
})
