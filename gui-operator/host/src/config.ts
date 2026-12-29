import path from 'node:path'

export interface RawConfig {
  presetId?: string
  targetId?: string
  display?: string
  width?: number
  height?: number
  dataDir?: string
  sidecarCommand?: string
  sidecarArgs?: string[]
  sidecarCwd?: string
  leaseTtlS?: number
  observationTtlS?: number
  controllerHeartbeatTtlS?: number
  clickPreMs?: number
  clickPostMs?: number
  sidecarRequestTimeoutMs?: number
  perceptionProfile?: string
  exposureProvider?: string
  ocrMaxItems?: number
  ocrMinConfidence?: number
  stableFrames?: number
  stableTimeoutMs?: number
  stableDiffThreshold?: number
  requireStableBeforeInput?: boolean
  bundleAllowance?: number
  bundleOcrEstimate?: number
  bundleGroundingEstimate?: number
  bundleImageCap?: number
  bundleOcrCap?: number
  bundleGroundingCap?: number
  bundleTotalCap?: number
  tipsVersion?: string
  p2GroundingRoute?: string
  historyImages?: number
  toolResultWindow?: number
  compressEvery?: number
  audioEnabled?: boolean
  microphoneEnabled?: boolean
  audioFixture?: string | null
  asrFixture?: string | null
  videoEnabled?: boolean
  videoMaxFrames?: number
  videoIntervalMs?: number
  m5Enabled?: boolean
  outputReserveTokens?: number
}

export interface HostConfig {
  presetId: string
  targetId: string
  display: string
  width: number
  height: number
  dataDir: string
  sidecarCommand: string
  sidecarArgs: string[]
  sidecarCwd: string
  leaseTtlS: number
  observationTtlS: number
  controllerHeartbeatTtlS: number
  clickPreMs: number
  clickPostMs: number
  sidecarRequestTimeoutMs: number
  perceptionProfile: string
  exposureProvider: string
  ocrMaxItems: number
  ocrMinConfidence: number
  stableFrames: number
  stableTimeoutMs: number
  stableDiffThreshold: number
  requireStableBeforeInput: boolean
  bundleAllowance: number
  bundleOcrEstimate: number
  bundleGroundingEstimate: number
  bundleImageCap: number
  bundleOcrCap: number
  bundleGroundingCap: number
  bundleTotalCap: number
  tipsVersion: string
  p2GroundingRoute: string | null
  historyImages: number
  toolResultWindow: number
  compressEvery: number
  audioEnabled: boolean
  microphoneEnabled: boolean
  audioFixture: string | null
  asrFixture: string | null
  videoEnabled: boolean
  videoMaxFrames: number
  videoIntervalMs: number
  m5Enabled: boolean
  outputReserveTokens: number
  auditPath: string
}

function envNumber(name: string, fallback: number): number {
  const raw = process.env[name]
  if (raw === undefined || raw === '') return fallback
  const value = Number(raw)
  return Number.isFinite(value) && value >= 0 ? value : fallback
}

function envBool(name: string, fallback: boolean): boolean {
  const raw = process.env[name]
  if (raw === undefined || raw === '') return fallback
  if (['1', 'true', 'yes', 'on'].includes(raw.toLowerCase())) return true
  if (['0', 'false', 'no', 'off'].includes(raw.toLowerCase())) return false
  return fallback
}

export function resolveHostConfig(raw: RawConfig | undefined, packageRoot: string): HostConfig {
  const cfg = raw ?? {}
  const dataDir = cfg.dataDir
    ?? process.env.GUI_OPERATOR_DATA_DIR
    ?? path.join(packageRoot, '.state')
  return {
    presetId: cfg.presetId ?? 'graphic',
    targetId: cfg.targetId ?? process.env.GUI_OPERATOR_TARGET_ID ?? 'vm_linux_0/display_0',
    display: cfg.display ?? process.env.GUI_OPERATOR_DISPLAY ?? process.env.DISPLAY ?? '',
    width: cfg.width ?? envNumber('GUI_OPERATOR_WIDTH', 1280),
    height: cfg.height ?? envNumber('GUI_OPERATOR_HEIGHT', 800),
    dataDir,
    sidecarCommand: cfg.sidecarCommand
      ?? process.env.GUI_OPERATOR_SIDECAR_PYTHON
      ?? path.join(packageRoot, '.venv/bin/python'),
    sidecarArgs: cfg.sidecarArgs ?? ['-m', 'sidecar.rpc_server'],
    sidecarCwd: cfg.sidecarCwd ?? packageRoot,
    leaseTtlS: cfg.leaseTtlS ?? envNumber('GUI_OPERATOR_LEASE_TTL_S', 30),
    observationTtlS: cfg.observationTtlS ?? envNumber('GUI_OPERATOR_OBSERVATION_TTL_S', 10),
    controllerHeartbeatTtlS: cfg.controllerHeartbeatTtlS
      ?? envNumber('GUI_OPERATOR_CONTROLLER_HEARTBEAT_TTL_S', 15),
    clickPreMs: cfg.clickPreMs ?? envNumber('GUI_OPERATOR_CLICK_PRE_MS', 80),
    clickPostMs: cfg.clickPostMs ?? envNumber('GUI_OPERATOR_CLICK_POST_MS', 80),
    sidecarRequestTimeoutMs: cfg.sidecarRequestTimeoutMs
      ?? envNumber('GUI_OPERATOR_SIDECAR_TIMEOUT_MS', 30000),
    perceptionProfile: cfg.perceptionProfile
      ?? process.env.GUI_OPERATOR_PERCEPTION_PROFILE
      ?? 'p1_scaffolded',
    exposureProvider: cfg.exposureProvider
      ?? process.env.GUI_OPERATOR_EXPOSURE_PROVIDER
      ?? 'deepseek-official',
    ocrMaxItems: cfg.ocrMaxItems ?? envNumber('GUI_OPERATOR_OCR_MAX_ITEMS', 80),
    ocrMinConfidence: cfg.ocrMinConfidence ?? envNumber('GUI_OPERATOR_OCR_MIN_CONFIDENCE', 0.6),
    stableFrames: cfg.stableFrames ?? envNumber('GUI_OPERATOR_STABLE_FRAMES', 2),
    stableTimeoutMs: cfg.stableTimeoutMs ?? envNumber('GUI_OPERATOR_STABLE_TIMEOUT_MS', 3000),
    stableDiffThreshold: cfg.stableDiffThreshold ?? envNumber('GUI_OPERATOR_STABLE_DIFF_THRESHOLD', 0.01),
    requireStableBeforeInput: cfg.requireStableBeforeInput
      ?? (process.env.GUI_OPERATOR_REQUIRE_STABLE_BEFORE_INPUT === undefined
        ? true
        : process.env.GUI_OPERATOR_REQUIRE_STABLE_BEFORE_INPUT !== '0'),
    bundleAllowance: cfg.bundleAllowance ?? envNumber('GUI_OPERATOR_BUNDLE_ALLOWANCE', 6000),
    bundleOcrEstimate: cfg.bundleOcrEstimate ?? envNumber('GUI_OPERATOR_BUNDLE_OCR_ESTIMATE', 350),
    bundleGroundingEstimate: cfg.bundleGroundingEstimate ?? envNumber('GUI_OPERATOR_BUNDLE_GROUNDING_ESTIMATE', 0),
    bundleImageCap: cfg.bundleImageCap ?? envNumber('GUI_OPERATOR_BUNDLE_IMAGE_CAP', 2000),
    bundleOcrCap: cfg.bundleOcrCap ?? envNumber('GUI_OPERATOR_BUNDLE_OCR_CAP', 400),
    bundleGroundingCap: cfg.bundleGroundingCap ?? envNumber('GUI_OPERATOR_BUNDLE_GROUNDING_CAP', 500),
    bundleTotalCap: cfg.bundleTotalCap ?? envNumber('GUI_OPERATOR_BUNDLE_TOTAL_CAP', 3000),
    tipsVersion: cfg.tipsVersion ?? process.env.GUI_OPERATOR_TIPS_VERSION ?? 'v1',
    p2GroundingRoute: cfg.p2GroundingRoute ?? process.env.GUI_OPERATOR_P2_GROUNDING_ROUTE ?? null,
    historyImages: cfg.historyImages ?? envNumber('GUI_OPERATOR_HISTORY_IMAGES', 2),
    toolResultWindow: cfg.toolResultWindow ?? envNumber('GUI_OPERATOR_TOOL_RESULT_WINDOW', 8),
    compressEvery: cfg.compressEvery ?? envNumber('GUI_OPERATOR_COMPRESS_EVERY', 8),
    audioEnabled: cfg.audioEnabled ?? envBool('GUI_OPERATOR_AUDIO_ENABLED', false),
    microphoneEnabled: cfg.microphoneEnabled ?? envBool('GUI_OPERATOR_MICROPHONE_ENABLED', false),
    audioFixture: cfg.audioFixture ?? (process.env.GUI_OPERATOR_AUDIO_FIXTURE ?? null),
    asrFixture: cfg.asrFixture ?? (process.env.GUI_OPERATOR_ASR_FIXTURE ?? null),
    videoEnabled: cfg.videoEnabled ?? envBool('GUI_OPERATOR_VIDEO_ENABLED', false),
    videoMaxFrames: cfg.videoMaxFrames ?? envNumber('GUI_OPERATOR_VIDEO_MAX_FRAMES', 6),
    videoIntervalMs: cfg.videoIntervalMs ?? envNumber('GUI_OPERATOR_VIDEO_INTERVAL_MS', 250),
    m5Enabled: cfg.m5Enabled ?? envBool(
      'GUI_OPERATOR_M5_ENABLED',
      (cfg.audioEnabled ?? envBool('GUI_OPERATOR_AUDIO_ENABLED', false))
        || (cfg.microphoneEnabled ?? envBool('GUI_OPERATOR_MICROPHONE_ENABLED', false))
        || (cfg.videoEnabled ?? envBool('GUI_OPERATOR_VIDEO_ENABLED', false)),
    ),
    outputReserveTokens: cfg.outputReserveTokens ?? envNumber('GUI_OPERATOR_OUTPUT_RESERVE_TOKENS', 2000),
    auditPath: path.join(dataDir, 'host-audit.jsonl'),
  }
}
