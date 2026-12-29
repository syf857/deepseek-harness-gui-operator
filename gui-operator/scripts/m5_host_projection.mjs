import { readFileSync, writeFileSync } from 'node:fs'
import { buildMultimodalProjection } from '../dist/multimodal-projection.js'

const bundle = JSON.parse(readFileSync(new URL('../reports/M5/sample-bundle.json', import.meta.url), 'utf8'))
const images = (bundle.video?.frames ?? []).map((frame, index) => ({
  attachment: { attachmentId: `m5-frame-${index}`, mediaType: 'image/png', bytes: 1, width: frame.width, height: frame.height, name: `${frame.frame_id}.png` },
  frame_id: frame.frame_id,
  capture_seq: frame.capture_seq,
  capture_monotonic: frame.capture_monotonic,
}))
const projection = buildMultimodalProjection(bundle, images, { modelRoute: 'm2sim/m2-sim-policy' })
const evidence = {
  schema_version: 'gui.m5-host-projection-evidence/v0',
  status: 'text-image-projection-built',
  route: 'text/image (multiple image frames + ASR-derived text)',
  image_blocks: projection.content.filter(block => block.type === 'image').length,
  text_blocks: projection.content.filter(block => block.type === 'text').length,
  native_audio_content: projection.metadata.native_audio_content,
  native_video_content: projection.metadata.native_video_content,
  audio_raw_model_exposed: projection.metadata.audio?.raw_audio_model_exposed,
  modalities: projection.metadata.modalities,
  projection: { metadata: projection.metadata, content: projection.content },
}
writeFileSync(new URL('../reports/M5/host-projection.json', import.meta.url), JSON.stringify(evidence, null, 2) + '\n')
console.log(JSON.stringify({ images: evidence.image_blocks, texts: evidence.text_blocks, raw_audio_exposed: evidence.audio_raw_model_exposed }))
