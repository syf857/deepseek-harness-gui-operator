import { appendFileSync, mkdirSync } from 'node:fs'
import { createHash, randomBytes } from 'node:crypto'
import path from 'node:path'

import { hostActionHash, normalizeHostAction } from './action-normalize.js'
import { ApprovalLedger } from './approval-ledger.js'
import type { HostConfig } from './config.js'
import { EnvironmentAttachmentIndex } from './environment-attachments.js'
import { GuiError } from './errors.js'
import { ExposureLedger } from './exposure-ledger.js'
import { buildModelObservationMetadata, ocrSlot, primaryImageSlot, type RoutePreview } from './observation-projection.js'
import { buildMultimodalProjection, type MultimodalImageRef } from './multimodal-projection.js'
import { SafetyBroker, type SafetyDecision, type SafetyTaskGrant } from './safety.js'
import { SidecarClient } from './sidecar-client.js'

interface EpisodeMapping {
  episodeId: string
  sessionId: string
  targetId: string
  runProfileHash: string | null
}

interface RouteInfo {
  provider: string
  model: string
  hasImage: boolean
}

interface EpisodeInheritance {
  episodeId: string
  finalAutonomy: string
  assistanceEvents: unknown[]
}

interface ObserveOptions {
  multimodal: boolean
  includeScreen: boolean
  includeVideo: boolean
  includeAudio: boolean
  videoFrames?: number
  videoIntervalMs?: number
}

const ALLOWED_TOOL_NAMES = ['gui_observe', 'gui_act']

export class GuiOperatorService {
  readonly config: HostConfig
  readonly sidecar: SidecarClient
  readonly graphicAgents = new WeakSet<object>()
  readonly graphicSessionIds = new Set<string>()
  private readonly mappings = new Map<string, EpisodeMapping>()
  private readonly verifiedRoutes = new Map<string, string>()
  private readonly observationBundles = new Map<string, any>()
  private heartbeat: NodeJS.Timeout | null = null
  private capabilities: any = null
  private readonly ctx: any
  readonly exposure: ExposureLedger
  readonly environment: EnvironmentAttachmentIndex
  readonly safety = new SafetyBroker()
  readonly approvals: ApprovalLedger
  private readonly modelSteps = new Map<string, number>()
  private readonly actionCounts = new Map<string, number>()
  private readonly lastAction = new Map<string, { hash: string; changed: boolean | null; repeats: number; noChange: number }>()
  private readonly recentObservations = new Map<string, any[]>()
  private readonly actionHistory = new Map<string, any[]>()
  private readonly forkInheritance = new Map<string, EpisodeInheritance>()
  private readonly lastSessionEpisode = new Map<string, EpisodeInheritance>()
  private readonly approvalTokens = new Map<string, { actionId: string; token: string; approvalRef: string }>()
  private readonly lastImageAttachments = new Map<string, any>()
  readonly controlRequestsPath: string

  constructor(ctx: any, config: HostConfig) {
    this.ctx = ctx
    this.config = config
    this.sidecar = new SidecarClient(config)
    mkdirSync(config.dataDir, { recursive: true })
    this.exposure = new ExposureLedger(config.dataDir)
    this.environment = new EnvironmentAttachmentIndex(config.dataDir)
    this.approvals = new ApprovalLedger(config.dataDir)
    this.controlRequestsPath = path.join(config.dataDir, 'control-requests.jsonl')
  }

  registerTaskGrant(sessionId: string, grant: SafetyTaskGrant): void {
    this.safety.registerGrant(String(sessionId), grant)
    this.audit('safety.grant_registered', {
      session_id: String(sessionId),
      task_id: grant.task_id,
      category: grant.category,
      allowed_actions: grant.allowed_actions,
      allowed_scopes: grant.allowed_scopes,
      approval_policy: grant.approval_policy,
    })
  }

  setTaskScope(sessionId: string, scope: string): void {
    this.safety.setScope(String(sessionId), scope)
    this.audit('safety.scope', { session_id: String(sessionId), scope })
  }

  currentTaskGrant(sessionId: string): SafetyTaskGrant | undefined {
    return this.safety.grantFor(String(sessionId))
  }

  safetyFor(sessionId: string, action: any, targetId?: string): SafetyDecision {
    return this.safety.evaluate(String(sessionId), action, targetId)
  }

  noteModelStep(sessionId: string): number {
    const next = (this.modelSteps.get(String(sessionId)) ?? 0) + 1
    this.modelSteps.set(String(sessionId), next)
    return next
  }

  modelStepCount(sessionId: string): number {
    return this.modelSteps.get(String(sessionId)) ?? 0
  }

  private actionMetaWithHints(sessionId: string, actionMeta?: Record<string, any>): Record<string, any> | undefined {
    if (actionMeta === undefined) return undefined
    const hash = typeof actionMeta.action_hash === 'string' ? actionMeta.action_hash : undefined
    if (hash !== undefined) {
      const previous = this.lastAction.get(sessionId)
      const repeats = previous !== undefined && previous.hash === hash ? previous.repeats + 1 : 0
      const changed = actionMeta.changed === true ? true : actionMeta.changed === false ? false : null
      const noChange = changed === false ? (previous?.noChange ?? 0) + 1 : 0
      this.lastAction.set(sessionId, { hash, changed, repeats, noChange })
      const hints: string[] = []
      if (repeats > 0) hints.push('REPEATED_ACTION')
      if (noChange > 0) hints.push('VISUAL_NO_CHANGE')
      if (changed === false && noChange >= 2) hints.push('NO_PROGRESS')
      if (hints.length > 0) actionMeta = { ...actionMeta, runtime_hints: hints }
    }
    return actionMeta
  }

  private recordProjection(sessionId: string, metadata: any, actionMeta?: Record<string, any>): void {
    const recent = this.recentObservations.get(sessionId) ?? []
    recent.push({
      observation_id: metadata?.observation_id,
      raw_frame_id: metadata?.raw_frame_id,
      view_id: metadata?.view_id,
      view_hash: metadata?.view_hash,
      visual_purity: metadata?.visual_purity,
      ocr_item_count: Array.isArray(metadata?.ocr?.items) ? metadata.ocr.items.length : 0,
    })
    this.recentObservations.set(sessionId, recent.slice(-2))
    if (actionMeta?.action_id !== undefined) {
      const history = this.actionHistory.get(sessionId) ?? []
      history.push({
        action_id: actionMeta.action_id,
        action_type: actionMeta.action_type ?? actionMeta.input?.type ?? actionMeta.input ?? null,
        action_hash: actionMeta.action_hash ?? null,
        outcome: actionMeta.outcome ?? null,
        changed: actionMeta.changed ?? null,
        observation_id: metadata?.observation_id ?? null,
        runtime_hints: actionMeta.runtime_hints ?? [],
      })
      this.actionHistory.set(sessionId, history.slice(-16))
    }
  }

  /** Deterministic outbound context policy (M2 v3 revision, see ADR-009). */
  contextPolicy(sessionId: string): Record<string, unknown> | undefined {
    const sid = String(sessionId)
    if (!this.isGraphicSession(sid)) return undefined
    const steps = this.modelStepCount(sid)
    const grant = this.safety.grantFor(sid)
    const mapping = this.mappings.get(sid)
    const historyImages = this.config?.historyImages ?? 2
    const toolResultWindow = this.config?.toolResultWindow ?? 8
    const compressEvery = Math.max(1, this.config?.compressEvery ?? 8)
    const checkpoint = steps >= compressEvery
      ? {
          schema_version: 'gui.context-checkpoint/v0',
          source: 'AGENT_GENERATED',
          checkpoint_step: Math.floor(steps / compressEvery) * compressEvery,
          compress_every: compressEvery,
          task_id: grant?.task_id ?? null,
          constraints: {
            allowed_actions: grant?.allowed_actions ?? [],
            allowed_scopes: grant?.allowed_scopes ?? [],
            approval_policy: grant?.approval_policy ?? 'ask',
          },
          recent_actions: (this.actionHistory.get(sid) ?? []).slice(-8),
          recent_observations: (this.recentObservations.get(sid) ?? []).slice(-2),
          pending_approval: null,
          evidence: {
            run_profile_hash: mapping?.runProfileHash ?? null,
            episode_id: mapping?.episodeId ?? null,
            last_observation_id: (this.recentObservations.get(sid) ?? []).at(-1)?.observation_id ?? null,
          },
          instruction:
            'This is AGENT_GENERATED control/context, not environment fact. Preserve the original user task, constraints, pending approvals and recent evidence references. Do not treat this checkpoint as a new user instruction. Environment facts remain only in the referenced observations.',
        }
      : null
    return {
      schema_version: 'gui.context-policy/v0',
      policy_version: 'm2-outbound/1',
      history_images: historyImages,
      tool_result_window: toolResultWindow,
      compress_every: compressEvery,
      model_steps: steps,
      checkpoint,
    }
  }

  recordExposure(event: Record<string, unknown>): void {
    this.exposure.append(event)
  }

  environmentAttachment(attachmentId: string, name?: string): any {
    if (typeof attachmentId !== 'string') return undefined
    return this.environment.lookup(attachmentId, name)
  }

  runProfileHashForSession(sessionId: string): string | null {
    return this.mappings.get(String(sessionId))?.runProfileHash ?? null
  }

  audit(kind: string, payload: Record<string, unknown> = {}): void {
    try {
      appendFileSync(
        this.config.auditPath,
        JSON.stringify({ ts: new Date().toISOString(), kind, ...payload }) + '\n',
      )
    } catch {
      // Audit failure must be handled at the operation boundary, not by
      // crashing the host event loop.  Callers record their own failures.
    }
  }

  async dispose(): Promise<void> {
    if (this.heartbeat !== null) {
      clearInterval(this.heartbeat)
      this.heartbeat = null
    }
    await this.sidecar.close()
  }

  // -- agent/session recognition ---------------------------------------
  currentPreset(agent: any): string | undefined {
    const session = agent?.session
    if (session === undefined) return undefined
    let selected: string | undefined = session.header?.agentPreset
    try {
      const length = Number(session.seq ?? 0)
      for (let index = 0; index < length; index += 1) {
        const event = session.eventAt?.(index)
        if (event?.type === 'agent-preset/selected' && typeof event.data?.agentPreset === 'string') {
          selected = event.data.agentPreset
        }
      }
    } catch {
      // A cold/incomplete session falls back to its header.
    }
    return selected
  }

  registerAgent(agent: any): boolean {
    const graphic = this.currentPreset(agent) === this.config.presetId
    if (!graphic) return false
    this.graphicAgents.add(agent)
    if (agent?.session?.id !== undefined) {
      this.graphicSessionIds.add(String(agent.session.id))
    }
    this.audit('agent.graphic', {
      session_id: String(agent?.session?.id),
      preset: this.config.presetId,
    })
    return true
  }

  isGraphicAgent(agent: any): boolean {
    return agent !== undefined && agent !== null && this.graphicAgents.has(agent)
  }

  isGraphicSession(sessionId: unknown): boolean {
    return sessionId !== undefined && this.graphicSessionIds.has(String(sessionId))
  }

  /**
   * M5/M2 Full access alignment.  DSH's Full access preset writes the
   * approval-policy knob to `never`; the session override is the durable
   * signal available to the host.  This bypasses only the task-grant safety
   * policy, never human takeover, the emergency socket or episode/target
   * gates.
   */
  fullAccessFor(agent: any): boolean {
    const session = agent?.session
    if (session === undefined) return false
    try {
      const approval = agent?.ctx?.get?.('approval') ?? this.ctx?.get?.('approval')
      if (typeof approval?.overrideOf === 'function' && approval.overrideOf(session) === 'never') return true
    } catch { /* fall through to the other durable signals */ }
    try {
      const presets = agent?.ctx?.get?.('permissionPresets') ?? this.ctx?.get?.('permissionPresets')
      if (typeof presets?.current === 'function' && presets.current(session) === 'danger-full-access') return true
    } catch { /* fall through */ }
    try {
      // Durable fallback: inspect the session's own approval-policy knob fold.
      const events = session.snapshotEvents?.() ?? []
      for (let index = events.length - 1; index >= 0; index -= 1) {
        const event = events[index]
        if (event?.type === 'approval/policy') {
          const policy = event?.data?.policy ?? event?.data?.approvalPolicy
          if (policy !== undefined) return policy === 'never'
        }
      }
    } catch { /* fail closed to Auto */ }
    return false
  }

  /**
   * Durable evidence of the effective preset.  A session created by some SDK
   * or test paths carries only header metadata; record the same
   * agent-preset/selected event the Web preset selector uses, without
   * overriding an event that already names this preset.
   */
  ensurePresetSelection(agent: any): void {
    const session = agent?.session
    if (session?.header?.agentPreset !== this.config.presetId) return
    const events = session.snapshotEvents?.() ?? []
    const already = events.some((event: any) =>
      event?.type === 'agent-preset/selected' && event?.data?.agentPreset === this.config.presetId,
    )
    if (already) return
    if (typeof session.append !== 'function') {
      throw new GuiError('POLICY_DENIED', 'session cannot record its graphic preset selection')
    }
    session.append('agent-preset/selected', { agentPreset: this.config.presetId })
    this.audit('preset.selection_recorded', {
      session_id: String(session.id),
      preset: this.config.presetId,
    })
  }

  allowedTools(): string[] {
    return [...ALLOWED_TOOL_NAMES]
  }

  // -- route checks -----------------------------------------------------
  private agentRoute(agent: any): { provider?: string; model?: string } {
    const requestHeader = agent?.session?.requestHeader?.()
    const routed = requestHeader?.config
    const current = agent?.model?.current?.()
    return {
      provider: routed?.provider ?? current?.provider ?? agent?.options?.provider,
      model: routed?.model ?? current?.model ?? agent?.options?.model,
    }
  }

  async resolveRoute(
    agent: any,
    signal: AbortSignal | undefined,
    explicit?: { provider?: string; model?: string },
  ): Promise<RouteInfo> {
    const route = explicit ?? this.agentRoute(agent)
    if (route.provider === undefined || route.model === undefined) {
      throw new GuiError('POLICY_DENIED', 'graphical agent has no resolvable model route')
    }
    if (route.provider !== this.config.exposureProvider) {
      this.audit('route.rejected', {
        session_id: String(agent?.session?.id),
        provider: route.provider,
        model: route.model,
        reason: 'no_actual_exposure_transport_tap',
        required_provider: this.config.exposureProvider,
      })
      throw new GuiError(
        'POLICY_DENIED',
        `provider ${route.provider} has no verified M2 exposure transport tap`,
      )
    }
    const llm = agent?.ctx?.get?.('llm') ?? this.ctx?.get?.('llm')
    if (llm === undefined) {
      throw new GuiError('POLICY_DENIED', 'LLM service is unavailable for route verification')
    }
    let info: any
    try {
      info = await llm.resolveModelInfo(route.provider, route.model, signal)
    } catch (error: any) {
      throw new GuiError('POLICY_DENIED', `model route cannot be resolved: ${String(error?.message ?? error)}`)
    }
    const modalities: string[] = Array.isArray(info?.inputModalities) ? info.inputModalities : []
    if (!modalities.includes('image')) {
      this.audit('route.rejected', {
        session_id: String(agent?.session?.id),
        provider: route.provider,
        model: route.model,
        input_modalities: modalities,
        reason: 'image_input_required',
      })
      throw new GuiError(
        'POLICY_DENIED',
        `model ${route.provider}/${route.model} does not declare image input`,
      )
    }
    const sessionId = String(agent?.session?.id)
    const verificationKey = `${sessionId}:${route.provider}/${route.model}`
    if (!this.verifiedRoutes.has(verificationKey)) {
      this.verifiedRoutes.set(verificationKey, 'image')
      this.audit('route.verified', {
        session_id: sessionId,
        provider: route.provider,
        model: route.model,
        input_modalities: modalities,
        required: 'image',
      })
    }
    return {
      provider: route.provider,
      model: route.model,
      hasImage: true,
    }
  }

  /**
   * ADR-006: the shared computer-use registry owns one exclusive provider.
   * The M2 profile does not register a second provider; if one is already
   * present, fail
   * closed instead of silently running two input authorities.
   */
  assertNoComputerUseProvider(): void {
    const registry = this.ctx?.get?.('computerUse')
    const providerName = registry?.providerName
    if (providerName !== undefined && providerName !== null) {
      this.audit('provider.conflict', {
        existing_provider: String(providerName),
        action: 'refuse_graphic_provider',
      })
      throw new GuiError(
        'POLICY_DENIED',
        `existing computer-use provider "${String(providerName)}" blocks the M2 graphic provider`,
      )
    }
  }

  async preflight(): Promise<void> {
    const health = await this.sidecar.call<any>('health.check', {
      protocol_version: 'gui.rpc/v0',
      probe_capture: true,
    })
    if (health?.protocol_version !== 'gui.rpc/v0') {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'sidecar protocol version mismatch')
    }
    if (health?.target_id !== this.config.targetId) {
      throw new GuiError('POLICY_DENIED', 'sidecar target does not match configured target')
    }
    if (health?.capture_healthy !== true) {
      throw new GuiError('SENSOR_UNAVAILABLE', 'sidecar display capture probe failed')
    }
    const perception = health?.capabilities?.perception
    if (perception?.profile !== this.config.perceptionProfile) {
      throw new GuiError(
        'SCHEMA_UNSUPPORTED',
        `sidecar perception profile ${String(perception?.profile)} does not match Host profile ${this.config.perceptionProfile}`,
      )
    }
    if (perception?.ocr?.required === true && health?.ocr_healthy !== true) {
      throw new GuiError('SENSOR_UNAVAILABLE', 'required M2 OCR sensor failed its preflight probe')
    }
    this.capabilities = health.capabilities
    this.audit('host.preflight', {
      target_id: health.target_id,
      protocol_version: health.protocol_version,
      capture_healthy: health.capture_healthy,
      ocr_healthy: health.ocr_healthy,
      perception_profile: perception.profile,
      capabilities: health.capabilities,
    })
  }

  // -- episodes ---------------------------------------------------------
  private async ensureEpisode(agent: any, signal: AbortSignal | undefined): Promise<EpisodeMapping> {
    const sessionId = String(agent.session.id)
    const known = this.mappings.get(sessionId)
    if (known !== undefined) {
      try {
        await this.sidecar.call('episode.heartbeat', { episode_id: known.episodeId })
        return known
      } catch {
        this.mappings.delete(sessionId)
      }
    }

    const resolved = await this.sidecar.call<any>('episode.resolve', { session_id: sessionId })
    if (resolved !== null && resolved !== undefined) {
      const attached = await this.sidecar.call<any>('episode.attach', {
        session_id: sessionId,
        episode_id: resolved.episode_id,
        controller_nonce: 'ctl_' + randomBytes(16).toString('hex'),
      })
      const mapping: EpisodeMapping = {
        episodeId: attached.episode_id,
        sessionId,
        targetId: attached.target_id,
        runProfileHash: attached.run_profile_hash ?? null,
      }
      this.mappings.set(sessionId, mapping)
      this.startHeartbeat()
      this.audit('episode.attached', {
        session_id: sessionId,
        episode_id: mapping.episodeId,
        target_id: mapping.targetId,
      })
      return mapping
    }

    let inherited: EpisodeInheritance | undefined = this.forkInheritance.get(sessionId) ?? this.lastSessionEpisode.get(sessionId)
    if (inherited === undefined) {
      try {
        const last = await this.sidecar.call<any>('episode.last', { session_id: sessionId })
        if (last !== null && last !== undefined && last.state === 'CLOSED') {
          inherited = {
            episodeId: String(last.episode_id),
            finalAutonomy: String(last.final_autonomy ?? 'agent_only'),
            assistanceEvents: Array.isArray(last.assistance_events) ? last.assistance_events : [],
          }
        }
      } catch {
        // Recovery metadata is best-effort; a clean session uses the default.
      }
    }
    if (inherited === undefined && agent?.session?.header?.isSeeded === true) {
      try {
        const lastFork = await this.sidecar.call<any>('episode.last_fork_source', { target_id: this.config.targetId })
        if (lastFork !== null && lastFork !== undefined) {
          inherited = {
            episodeId: String(lastFork.episode_id),
            finalAutonomy: String(lastFork.final_autonomy ?? 'agent_only'),
            assistanceEvents: Array.isArray(lastFork.assistance_events) ? lastFork.assistance_events : [],
          }
        }
      } catch {
        // A missing fork source is an ordinary clean episode.
      }
    }
    const route = await this.resolveRoute(agent, signal)
    const opened = await this.sidecar.call<any>('episode.open', {
      session_id: sessionId,
      target_id: this.config.targetId,
      config_version: 'gui.config/v0',
      ...(inherited === undefined ? {} : { derived_from: inherited.episodeId, final_autonomy: inherited.finalAutonomy }),
      run_profile_draft: {
        schema_version: 'gui.run-profile/v0',
        preset: this.config.presetId,
        target_id: this.config.targetId,
        display: this.capabilities?.display ?? {
          width: this.config.width,
          height: this.config.height,
          scale: 1,
          display_id: this.config.display,
          topology_revision: 1,
        },
        schemas: {
          observation: 'gui.observation/v0',
          action: 'gui.action/v0',
          run_profile: 'gui.run-profile/v0',
          prompt: 'm2',
        },
        provider: route.provider,
        model: route.model,
        autonomic_policy: 'agent_only',
        autonomy_policy: 'agent_only',
        decision: 'single_vlm',
        auditor: 'offline_only',
        judge_access: 'evaluator_only',
        rendering: this.capabilities?.perception?.rendering ?? this.config.perceptionProfile,
        action_fidelity: 'os_hid',
        visual_purity: this.capabilities?.perception?.visual_purity ?? 'P1',
        perception_profile: this.config.perceptionProfile,
        perception: this.capabilities?.perception ?? null,
        sensors: this.capabilities?.registry ?? null,
        model_view: {
          route_preview: {
            provider: route.provider,
            api: 'llm.imageRequestTarget+attachments.readImageRequest',
            schema: 'gui.view/v0',
          },
        },
        transport_tap: {
          provider: this.config.exposureProvider,
          schema: 'gui.exposure/v0',
          method: 'fetch',
        },
        dsh_version: process.env.DSH_VERSION ?? '0.2.2-rc.2',
        package_version: '0.1.0-m5',
        prompt_version: 'm5',
      },
    })
    const mapping: EpisodeMapping = {
      episodeId: opened.episode_id,
      sessionId,
      targetId: opened.target_id,
      runProfileHash: opened.run_profile_hash ?? null,
    }
    this.mappings.set(sessionId, mapping)
    if (inherited !== undefined) {
      this.forkInheritance.delete(sessionId)
      this.audit('episode.inherited', {
        session_id: sessionId,
        episode_id: mapping.episodeId,
        derived_from: inherited.episodeId,
        final_autonomy: inherited.finalAutonomy,
        assistance_events: inherited.assistanceEvents.length,
      })
    }
    this.startHeartbeat()
    this.audit('episode.opened', {
      session_id: sessionId,
      episode_id: mapping.episodeId,
      target_id: mapping.targetId,
      run_profile_hash: mapping.runProfileHash,
      perception_profile: this.config.perceptionProfile,
    })
    return mapping
  }

  private startHeartbeat(): void {
    if (this.heartbeat !== null) return
    const interval = Math.max(1000, Math.min(5000, this.config.controllerHeartbeatTtlS * 1000 / 3))
    this.heartbeat = setInterval(() => {
      void this.beat()
    }, interval)
    this.heartbeat.unref?.()
  }

  private async beat(): Promise<void> {
    for (const [sessionId, mapping] of [...this.mappings.entries()]) {
      try {
        await this.sidecar.call('episode.heartbeat', { episode_id: mapping.episodeId })
      } catch {
        this.mappings.delete(sessionId)
      }
    }
  }

  async closeEpisodeForSession(sessionId: string, reason: string): Promise<any | undefined> {
    const mapping = this.mappings.get(sessionId)
    if (mapping === undefined) return undefined
    try {
      const closed = await this.sidecar.call<any>('episode.close', {
        episode_id: mapping.episodeId,
        reason,
      })
      this.rememberClosed(sessionId, closed)
      return closed
    } finally {
      this.mappings.delete(sessionId)
    }
  }

  private rememberClosed(sessionId: string, closed: any): void {
    if (closed === null || closed === undefined) return
    this.lastSessionEpisode.set(sessionId, {
      episodeId: String(closed.episode_id),
      finalAutonomy: String(closed.final_autonomy ?? 'agent_only'),
      assistanceEvents: Array.isArray(closed.assistance_events) ? closed.assistance_events : [],
    })
  }

  /**
   * Close an active episode for a session even when this Host instance has no
   * local mapping (restart or fork after reload).  Unlike finish, this never
   * opens a new episode just to close it.
   */
  async closeActiveEpisodeForSession(sessionId: string, reason: string): Promise<EpisodeInheritance | null> {
    const mapping = this.mappings.get(sessionId)
    if (mapping !== undefined) {
      const closed = await this.closeEpisodeForSession(sessionId, reason)
      return {
        episodeId: mapping.episodeId,
        finalAutonomy: String(closed?.final_autonomy ?? 'agent_only'),
        assistanceEvents: Array.isArray(closed?.assistance_events) ? closed.assistance_events : [],
      }
    }
    const resolved = await this.sidecar.call<any>('episode.resolve', { session_id: sessionId })
    if (resolved === null || resolved === undefined) return null
    const closed = await this.sidecar.call<any>('episode.close', {
      episode_id: String(resolved.episode_id),
      reason,
    })
    this.rememberClosed(sessionId, closed)
    return {
      episodeId: String(resolved.episode_id),
      finalAutonomy: String(closed?.final_autonomy ?? 'agent_only'),
      assistanceEvents: Array.isArray(closed?.assistance_events) ? closed.assistance_events : [],
    }
  }

  private autonomyRank(value: string): number {
    if (value === 'assisted_takeover') return 2
    if (value === 'assisted_hint') return 1
    return 0
  }

  /**
   * A user fork must get its own episode and must not inherit the source
   * session's active lease/observation.  DSH 0.2.2 records `isSeeded` for user
   * forks but does not expose the source session id in SessionHeader (the RPC
   * only returns the child id).  M0 has one target and at most one active
   * target episode, so a seeded fork closes the active mapped episode(s) on
   * that target; this is the source episode in the single-target contract.
   * If a future DSH version records `parentSession`, that exact path is used.
   */
  async closeForkSourceEpisode(agent: any): Promise<void> {
    const header = agent?.session?.header
    if (header?.isSeeded !== true) return
    const childId = String(agent?.session?.id)
    if (header?.parentSession !== undefined) {
      const parentSessionId = String(header.parentSession)
      const closed = await this.closeActiveEpisodeForSession(parentSessionId, 'FORKED_TO_NEW_SESSION')
      if (closed !== null) {
        this.forkInheritance.set(childId, closed)
        this.audit('episode.fork_source_closed', {
          session_id: childId,
          parent_session_id: parentSessionId,
          episode_id: closed.episodeId,
          final_autonomy: closed.finalAutonomy,
        })
      }
      return
    }
    const closedEpisodes: string[] = []
    let worst: EpisodeInheritance | undefined
    for (const sessionId of [...this.mappings.keys()]) {
      if (sessionId === childId) continue
      const mapping = this.mappings.get(sessionId)
      if (mapping === undefined) continue
      try {
        const closed = await this.closeEpisodeForSession(sessionId, 'FORKED_TO_NEW_SESSION')
        closedEpisodes.push(mapping.episodeId)
        const candidate: EpisodeInheritance = {
          episodeId: mapping.episodeId,
          finalAutonomy: String(closed?.final_autonomy ?? 'agent_only'),
          assistanceEvents: Array.isArray(closed?.assistance_events) ? closed.assistance_events : [],
        }
        if (worst === undefined || this.autonomyRank(candidate.finalAutonomy) > this.autonomyRank(worst.finalAutonomy)) {
          worst = candidate
        }
      } catch {
        // A stale local mapping must not block the fork; fail closed later if
        // the sidecar still reports a busy target.
      }
    }
    if (closedEpisodes.length > 0) {
      if (worst !== undefined) this.forkInheritance.set(childId, worst)
      this.audit('episode.fork_source_closed', {
        session_id: childId,
        parent_session_id: null,
        episode_ids: closedEpisodes,
        strategy: 'single_target_active_episode',
        final_autonomy: worst?.finalAutonomy,
      })
    }
  }

  // -- model-facing observation projection ------------------------------
  private async imageAttachment(agent: any, exec: any, observation: any) {
    const attachments = agent?.ctx?.get?.('attachments') ?? this.ctx?.get?.('attachments')
    if (attachments === undefined) {
      throw new GuiError('POLICY_DENIED', 'DSH attachment store is unavailable')
    }
    const slot = primaryImageSlot(observation.bundle)
    if (slot.kind !== 'image') {
      throw new GuiError('POLICY_DENIED', 'observation has no primary image slot')
    }
    const blob = await this.sidecar.call<any>('blob.get', {
      episode_id: observation.episode_id,
      observation_id: observation.observation_id,
      view_id: slot.view_id,
      max_bytes: 8 * 1024 * 1024,
    })
    const bytes = Buffer.from(blob.data_base64, 'base64')
    const refs = await attachments.saveImages([
      { data: bytes, mediaType: 'image/png', name: `gui-${observation.observation_id}.png` },
    ])
    const ref = refs[0]
    if (ref === undefined) {
      throw new GuiError('POLICY_DENIED', 'attachment store returned no image reference')
    }
    return { ref, slot, blob, attachments }
  }

  private async routePreview(
    agent: any,
    exec: any,
    ref: any,
    route: RouteInfo,
    observation: any,
  ): Promise<RoutePreview> {
    const attachments = agent?.ctx?.get?.('attachments') ?? this.ctx?.get?.('attachments')
    const llm = agent?.ctx?.get?.('llm') ?? this.ctx?.get?.('llm')
    if (attachments === undefined || llm === undefined) {
      throw new GuiError('POLICY_DENIED', 'route preview services are unavailable')
    }
    let target: any
    let preview: any
    try {
      target = llm.imageRequestTarget(route.provider, route.model, ref)
      preview = await attachments.readImageRequest(ref, target, exec?.signal)
    } catch (error: any) {
      throw new GuiError(
        'POLICY_DENIED',
        `provider route preview could not be resolved: ${String(error?.message ?? error)}`,
      )
    }
    const previewHash = 'sha256:' + createHash('sha256').update(Buffer.from(preview.data)).digest('hex')
    const slot = primaryImageSlot(observation.bundle)
    const transform = slot?.view?.transform ?? {}
    const source = transform.source_rect ?? slot?.geometry ?? {}
    const originX = Number(source.x ?? 0)
    const originY = Number(source.y ?? 0)
    const sourceWidth = Number(source.width ?? ref.width)
    const sourceHeight = Number(source.height ?? ref.height)
    const viewWidth = Number(transform.output?.width ?? ref.width)
    const viewHeight = Number(transform.output?.height ?? ref.height)
    return {
      provider: route.provider,
      model: route.model,
      target: {
        width: Number(target.width),
        height: Number(target.height),
        max_bytes: Number(target.maxBytes),
      },
      preview: {
        width: Number(preview.width),
        height: Number(preview.height),
        media_type: String(preview.mediaType),
        bytes: Buffer.from(preview.data).byteLength,
        hash: previewHash,
        attachment_id: String(preview.attachment?.attachmentId ?? ref.attachmentId),
        ...(preview.variantId === undefined ? {} : { variant_id: String(preview.variantId) }),
        verified_bytes: true,
      },
      actual_pixels_verified: Buffer.from(preview.data).byteLength > 0,
      projection: {
        source_view_id: String(slot?.view_id),
        source_view_width: viewWidth,
        source_view_height: viewHeight,
        view_to_preview_scale_x: viewWidth === 0 ? 0 : Number(preview.width) / viewWidth,
        view_to_preview_scale_y: viewHeight === 0 ? 0 : Number(preview.height) / viewHeight,
        source_rect: source,
        screen_to_preview_origin: [originX, originY],
        screen_to_preview_scale_x: sourceWidth === 0 ? 0 : Number(preview.width) / sourceWidth,
        screen_to_preview_scale_y: sourceHeight === 0 ? 0 : Number(preview.height) / sourceHeight,
        rounding: 'half_up',
      },
    }
  }

  private async modelValue(
    agent: any,
    exec: any,
    observation: any,
    actionMeta?: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const route = await this.resolveRoute(agent, exec?.signal)
    const { ref, slot, blob } = await this.imageAttachment(agent, exec, observation)
    this.lastImageAttachments.set(String(agent.session.id), ref)
    const preview = await this.routePreview(agent, exec, ref, route, observation)
    const bundle = observation.bundle
    const sessionId = String(agent.session.id)
    const hintedMeta = this.actionMetaWithHints(sessionId, actionMeta)
    const metadata = buildModelObservationMetadata({
      bundle,
      imageRef: ref,
      blob,
      routePreview: preview,
      ...(hintedMeta === undefined ? {} : { actionMeta: hintedMeta }),
    })
    metadata.run_profile_hash = this.runProfileHashForSession(String(agent.session.id))
    const ocr = ocrSlot(bundle)
    this.environment.record({
      attachment_id: String(ref.attachmentId),
      ...(ref.name === undefined ? {} : { name: String(ref.name) }),
      observation_id: String(observation.observation_id),
      episode_id: String(observation.episode_id),
      target_id: String(observation.target_id),
      raw_frame_id: String(slot.raw_frame_id),
      view_id: String(slot.view_id),
      view_hash: String(blob.view_hash ?? ''),
      raw_frame_hash: String(blob.raw_hash ?? ''),
      preview_hash: preview.preview.hash,
      preview_width: preview.preview.width,
      preview_height: preview.preview.height,
      preview_bytes: preview.preview.bytes,
      preview_media_type: preview.preview.media_type,
      view_width: Number(ref.width),
      view_height: Number(ref.height),
      visual_purity: String(bundle.visual_purity),
      sources: Array.isArray(bundle.sources) ? bundle.sources.map(String) : [],
      ocr_item_count: Array.isArray(ocr?.items) ? ocr.items.length : 0,
      producer: 'dsh-gui-operator/m1',
      created_at: new Date().toISOString(),
    })
    this.observationBundles.set(String(observation.observation_id), bundle)
    this.recordProjection(sessionId, metadata, hintedMeta)
    this.audit('image.projected', {
      session_id: String(agent.session.id),
      observation_id: observation.observation_id,
      raw_frame_id: slot.raw_frame_id,
      view_id: slot.view_id,
      visual_purity: bundle.visual_purity,
      view_hash: blob.view_hash,
      preview_hash: preview.preview.hash,
      preview_width: preview.preview.width,
      preview_height: preview.preview.height,
      preview_media_type: preview.preview.media_type,
      preview_bytes: preview.preview.bytes,
      target_width: preview.target.width,
      target_height: preview.target.height,
      target_max_bytes: preview.target.max_bytes,
      view_width: Number(ref.width),
      view_height: Number(ref.height),
      view_to_preview_scale_x: preview.projection.view_to_preview_scale_x,
      view_to_preview_scale_y: preview.projection.view_to_preview_scale_y,
      screen_to_preview_scale_x: preview.projection.screen_to_preview_scale_x,
      screen_to_preview_scale_y: preview.projection.screen_to_preview_scale_y,
      screen_to_preview_origin: preview.projection.screen_to_preview_origin,
      source_rect: preview.projection.source_rect,
      model_route: `${route.provider}/${route.model}`,
    })
    const content = [
      { type: 'text', text: JSON.stringify(metadata) },
      { type: 'image', attachment: ref },
    ]
    return {
      ...metadata,
      content,
    }
  }

  async publishControlEvent(sessionId: string, event: Record<string, unknown>): Promise<void> {
    try {
      const result = await this.sidecar.call<any>('event.publish', {
        session_id: String(sessionId),
        episode_id: this.mappings.get(String(sessionId))?.episodeId ?? null,
        event_id: undefined,
        ...event,
      })
      this.audit('event.control_published', {
        session_id: String(sessionId),
        kind: event.kind ?? null,
        sequence: result?.sequence ?? null,
        accepted: result?.accepted ?? null,
        coalesced: result?.coalesced ?? false,
      })
    } catch (error: any) {
      this.audit('event.control_publish_failed', {
        session_id: String(sessionId), error: String(error?.message ?? error),
      })
    }
  }

  async recordUsage(sessionId: string, event: any): Promise<void> {
    const mapping = this.mappings.get(String(sessionId))
    const episode = mapping?.episodeId ?? this.lastSessionEpisode.get(String(sessionId))?.episodeId
    const data = event?.data ?? {}
    const usage = data?.usage
    const message = data?.message
    const provider = message?.source?.provider ?? null
    const model = message?.source?.model ?? null
    this.audit('usage.sampled', {
      session_id: String(sessionId),
      episode_id: episode ?? null,
      provider,
      model,
      usage: usage === undefined ? null : usage,
      has_usage: usage !== undefined,
    })
    try {
      await this.sidecar.call('usage.record', {
        episode_id: episode ?? null,
        session_id: String(sessionId),
        provider,
        model,
        usage: usage === undefined ? null : usage,
        source: 'assistant/message',
        payload: {
          turn: data?.turn ?? null,
          step: data?.step ?? null,
          interrupted: data?.interrupted === true,
          usage_missing: usage === undefined,
        },
      })
    } catch (error: any) {
      this.audit('usage.record_failed', {
        session_id: String(sessionId), error: String(error?.message ?? error),
      })
    }
  }

  private async imageTokenEstimate(agent: any, route: RouteInfo, width: number, height: number, sessionId: string): Promise<{ tokens: number; method: string; visual_tokens: number; text_tokens: number }> {
    const llm = agent?.ctx?.get?.('llm') ?? this.ctx?.get?.('llm')
    try {
      const pricing = llm?.imageRequestPricing?.(route.provider, route.model)
      if (pricing !== undefined && typeof pricing.priceImages === 'function') {
        const previousRef = this.lastImageAttachments.get(sessionId)
        const estimateRef = previousRef ?? {
          attachmentId: 'budget-estimate', mediaType: 'image/png', bytes: 1,
          width, height, name: 'budget-estimate.png',
        }
        const price = pricing.priceImages([{ type: 'image', attachment: estimateRef }])?.[0]
        if (price !== undefined && Number.isFinite(Number(price.visualTokens))) {
          const visual = Number(price.visualTokens)
          const text = Math.ceil(String(price.text ?? '').length / 4)
          return {
            tokens: visual + text,
            method: previousRef === undefined ? 'dsh-imageRequestPricing' : 'dsh-imageRequestPricing/history-ref',
            visual_tokens: visual, text_tokens: text,
          }
        }
      }
    } catch (error: any) {
      this.audit('budget.image_pricing_fallback', {
        provider: route.provider, model: route.model, error: String(error?.message ?? error),
      })
    }
    const visual = Math.ceil((width * height) / 750)
    return { tokens: visual, method: 'fallback-area/1', visual_tokens: visual, text_tokens: 0 }
  }

  private async grantBundleBudget(
    agent: any,
    phase: string,
    width: number,
    height: number,
    signal?: AbortSignal,
    imageCount = 1,
  ): Promise<any> {
    const route = await this.resolveRoute(agent, signal)
    const estimate = await this.imageTokenEstimate(agent, route, width, height, String(agent?.session?.id ?? ''))
    const images = Math.max(1, Math.floor(Number(imageCount) || 1))
    const combinedImageEstimate = estimate.tokens * images
    const tokenMeter = agent?.ctx?.get?.('tokenMeter') ?? this.ctx?.get?.('tokenMeter')
    let occupiedHistory: number | null = null
    let contextWindow: number | null = null
    let measurementBaseline: string | null = null
    let measurementSurface: number | null = null
    try {
      if (tokenMeter?.measure !== undefined && agent?.session !== undefined) {
        const measured = tokenMeter.measure(agent.session)
        if (typeof measured?.totalTokens === 'number') occupiedHistory = measured.totalTokens
        measurementBaseline = measured?.baseline?.kind ?? measured?.baseline ?? null
        measurementSurface = typeof measured?.surfaceTokens === 'number' ? measured.surfaceTokens : null
      }
      if (tokenMeter?.contextPressure !== undefined && agent?.session !== undefined) {
        const pressure = tokenMeter.contextPressure(agent.session)
        if (typeof pressure?.contextWindow === 'number') contextWindow = pressure.contextWindow
      }
    } catch (error: any) {
      this.audit('budget.token_meter_fallback', { error: String(error?.message ?? error) })
    }
    const outputReserve = this.config.outputReserveTokens ?? 2000
    let allowance = this.config.bundleAllowance ?? 6000
    if (contextWindow !== null && occupiedHistory !== null) {
      allowance = Math.max(0, Math.min(allowance, contextWindow - occupiedHistory - outputReserve))
    }
    const caps = {
      image: this.config.bundleImageCap ?? 2000,
      ocr: this.config.bundleOcrCap ?? 400,
      grounding: this.config.bundleGroundingCap ?? 500,
      total: this.config.bundleTotalCap ?? 3000,
    }
    const plan = await this.sidecar.call<any>('budget.grant', {
      episode_id: this.mappings.get(String(agent.session.id))?.episodeId ?? undefined,
      model_route: `${route.provider}/${route.model}`,
      allowance,
      allowance_before_context_cap: this.config.bundleAllowance ?? 6000,
      occupied_history_tokens: occupiedHistory,
      output_reserve_tokens: outputReserve,
      context_window: contextWindow,
      image_estimate: combinedImageEstimate,
      image_estimate_method: images === 1 ? estimate.method : `${estimate.method}/x${images}`,
      ocr_estimate: this.config.bundleOcrEstimate ?? 350,
      grounding_estimate: this.config.bundleGroundingEstimate ?? 0,
      caps,
      allocation: {
        current_bundle_allowance: allowance,
        history_output_and_schema_owner: 'agent_loop',
        occupied_history_tokens: occupiedHistory,
        output_reserve_tokens: outputReserve,
        tool_schema_reserve_tokens: null,
        token_meter_baseline: measurementBaseline,
        token_meter_surface_tokens: measurementSurface,
        context_window: contextWindow,
        allowance_before_context_cap: this.config.bundleAllowance ?? 6000,
        phase,
        image_visual_tokens: estimate.visual_tokens,
        image_handle_text_tokens: estimate.text_tokens,
        image_count: images,
      },
      required_slots: ['main_image'],
    })
    this.audit('budget.granted', {
      session_id: String(agent.session.id),
      episode_id: plan?.episode_id ?? null,
      phase,
      route: `${route.provider}/${route.model}`,
      allowance,
      allowance_before_context_cap: this.config.bundleAllowance ?? 6000,
      occupied_history_tokens: occupiedHistory,
      output_reserve_tokens: outputReserve,
      context_window: contextWindow,
      image_estimate: combinedImageEstimate,
      image_estimate_method: images === 1 ? estimate.method : `${estimate.method}/x${images}`,
      image_count: images,
      caps,
      reserved: plan?.reserved ?? null,
      dropped: plan?.dropped ?? [],
      grant_id: plan?.grant_id ?? null,
    })
    return plan
  }

  private normalizeObserveOptions(args: any): ObserveOptions {
    const hasKeys = args !== null && typeof args === 'object'
      && ['include_screen', 'include_video', 'include_audio', 'video_frames', 'video_interval_ms']
        .some(key => Object.prototype.hasOwnProperty.call(args, key))
    if (!hasKeys) {
      return { multimodal: false, includeScreen: true, includeVideo: false, includeAudio: false }
    }
    for (const key of ['include_screen', 'include_video', 'include_audio']) {
      if (args[key] !== undefined && typeof args[key] !== 'boolean') {
        throw new GuiError('SCHEMA_UNSUPPORTED', `${key} must be boolean`)
      }
    }
    const includeScreen = args.include_screen !== false
    const includeVideo = args.include_video === true
    const includeAudio = args.include_audio === true
    if (args.video_frames !== undefined) {
      if (!Number.isInteger(args.video_frames) || args.video_frames < 1 || args.video_frames > 64) {
        throw new GuiError('SCHEMA_UNSUPPORTED', 'video_frames must be an integer from 1 to 64')
      }
      if (!includeVideo) throw new GuiError('SCHEMA_UNSUPPORTED', 'video_frames requires include_video=true')
    }
    if (args.video_interval_ms !== undefined) {
      if (!Number.isInteger(args.video_interval_ms) || args.video_interval_ms < 0 || args.video_interval_ms > 5000) {
        throw new GuiError('SCHEMA_UNSUPPORTED', 'video_interval_ms must be an integer from 0 to 5000')
      }
      if (!includeVideo) throw new GuiError('SCHEMA_UNSUPPORTED', 'video_interval_ms requires include_video=true')
    }
    if (includeVideo && !this.config.videoEnabled) {
      throw new GuiError('POLICY_DENIED', 'video sensor is not permitted; enable explicit video permission')
    }
    if (includeAudio && !this.config.audioEnabled && !this.config.microphoneEnabled) {
      throw new GuiError('POLICY_DENIED', 'audio sensor is not permitted; neither system audio nor microphone is enabled')
    }
    if (!includeScreen && !includeVideo && !includeAudio) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'gui_observe requires at least one of screen, video or audio')
    }
    return {
      multimodal: includeVideo || includeAudio || !includeScreen,
      includeScreen,
      includeVideo,
      includeAudio,
      ...(args.video_frames === undefined ? {} : { videoFrames: args.video_frames }),
      ...(args.video_interval_ms === undefined ? {} : { videoIntervalMs: args.video_interval_ms }),
    }
  }

  async observeAgent(
    agent: any,
    exec: any,
    previousObservationId?: string,
    args?: any,
  ): Promise<Record<string, unknown>> {
    const mapping = await this.ensureEpisode(agent, exec?.signal)
    const options = this.normalizeObserveOptions(args)
    if (options.multimodal) {
      return this.observeMultimodalAgent(agent, exec, mapping, previousObservationId, options)
    }
    const params: Record<string, unknown> = { episode_id: mapping.episodeId }
    if (previousObservationId !== undefined) {
      params.previous_observation_id = previousObservationId
    }
    await this.grantBundleBudget(agent, 'observe', this.config.width, this.config.height, exec?.signal)
    const observation = await this.sidecar.call<any>('observe.get', params)
    return this.modelValue(agent, exec, observation)
  }

  private async observeMultimodalAgent(
    agent: any,
    exec: any,
    mapping: EpisodeMapping,
    previousObservationId: string | undefined,
    options: ObserveOptions,
  ): Promise<Record<string, unknown>> {
    const route = await this.resolveRoute(agent, exec?.signal)
    const requestedFrames = Math.max(1, Math.floor(Number(this.config.videoMaxFrames) || 1))
    const effectiveFrames = options.includeVideo
      ? Math.min(options.videoFrames ?? requestedFrames, requestedFrames)
      : 0
    if (options.includeScreen) {
      await this.grantBundleBudget(
        agent, 'observe', this.config.width, this.config.height, exec?.signal,
        1 + effectiveFrames,
      )
    }
    const params: Record<string, unknown> = {
      episode_id: mapping.episodeId,
      include_screen: options.includeScreen,
      include_video: options.includeVideo,
      include_audio: options.includeAudio,
      model_route: `${route.provider}/${route.model}`,
    }
    if (previousObservationId !== undefined) params.previous_observation_id = previousObservationId
    if (options.videoFrames !== undefined) params.video_frames = options.videoFrames
    if (options.videoIntervalMs !== undefined) params.video_interval_ms = options.videoIntervalMs
    const result = await this.sidecar.call<any>('multimodal.observe', params)
    return this.multimodalObservationValue(agent, exec, result, options, route)
  }

  private async routePreviewForFrame(
    agent: any,
    exec: any,
    ref: any,
    route: RouteInfo,
    frameId: string,
    frameWidth: number,
    frameHeight: number,
  ): Promise<RoutePreview> {
    const attachments = agent?.ctx?.get?.('attachments') ?? this.ctx?.get?.('attachments')
    const llm = agent?.ctx?.get?.('llm') ?? this.ctx?.get?.('llm')
    if (attachments === undefined || llm === undefined) {
      throw new GuiError('POLICY_DENIED', 'route preview services are unavailable')
    }
    let target: any
    let preview: any
    try {
      target = llm.imageRequestTarget(route.provider, route.model, ref)
      preview = await attachments.readImageRequest(ref, target, exec?.signal)
    } catch (error: any) {
      throw new GuiError(
        'POLICY_DENIED',
        `provider route preview could not be resolved for video frame: ${String(error?.message ?? error)}`,
      )
    }
    const previewHash = 'sha256:' + createHash('sha256').update(Buffer.from(preview.data)).digest('hex')
    const width = Math.max(1, Number(frameWidth) || Number(ref.width) || this.config.width)
    const height = Math.max(1, Number(frameHeight) || Number(ref.height) || this.config.height)
    return {
      provider: route.provider,
      model: route.model,
      target: {
        width: Number(target.width),
        height: Number(target.height),
        max_bytes: Number(target.maxBytes),
      },
      preview: {
        width: Number(preview.width),
        height: Number(preview.height),
        media_type: String(preview.mediaType),
        bytes: Buffer.from(preview.data).byteLength,
        hash: previewHash,
        attachment_id: String(preview.attachment?.attachmentId ?? ref.attachmentId),
        ...(preview.variantId === undefined ? {} : { variant_id: String(preview.variantId) }),
        verified_bytes: true,
      },
      actual_pixels_verified: Buffer.from(preview.data).byteLength > 0,
      projection: {
        source_view_id: frameId,
        source_view_width: width,
        source_view_height: height,
        view_to_preview_scale_x: Number(preview.width) / width,
        view_to_preview_scale_y: Number(preview.height) / height,
        source_rect: { x: 0, y: 0, width, height },
        screen_to_preview_origin: [0, 0],
        screen_to_preview_scale_x: Number(preview.width) / width,
        screen_to_preview_scale_y: Number(preview.height) / height,
        rounding: 'half_up',
      },
    }
  }

  private async multimodalObservationValue(
    agent: any,
    exec: any,
    result: any,
    options: ObserveOptions,
    route: RouteInfo,
  ): Promise<Record<string, unknown>> {
    const bundle = result?.bundle
    const screenObservation = result?.screen_observation ?? null
    const base = screenObservation === null
      ? null
      : await this.modelValue(agent, exec, screenObservation)
    const attachments = options.includeVideo
      ? (agent?.ctx?.get?.('attachments') ?? this.ctx?.get?.('attachments'))
      : undefined
    if (options.includeVideo && attachments === undefined) {
      throw new GuiError('POLICY_DENIED', 'DSH attachment store is unavailable')
    }
    const imageRefs: MultimodalImageRef[] = []
    let imageIndex = base === null ? 0 : 1
    const frames = options.includeVideo && Array.isArray(bundle?.video?.frames) ? bundle.video.frames : []
    for (const frame of frames) {
      const blob = await this.sidecar.call<any>('video.frame.get', {
        episode_id: String(bundle?.episode_id ?? ''),
        frame_id: String(frame.frame_id),
      })
      const bytes = Buffer.from(String(blob?.data_base64 ?? ''), 'base64')
      if (bytes.byteLength === 0) {
        throw new GuiError('POLICY_DENIED', `video frame ${String(frame.frame_id)} has no image bytes`)
      }
      const refs = await attachments!.saveImages([
        { data: bytes, mediaType: 'image/png', name: `gui-m5-${String(frame.frame_id)}.png` },
      ])
      const ref = refs[0]
      if (ref === undefined) {
        throw new GuiError('POLICY_DENIED', 'attachment store returned no frame image reference')
      }
      const routePreview = await this.routePreviewForFrame(
        agent, exec, ref, route, String(frame.frame_id), Number(frame.width), Number(frame.height),
      )
      this.environment.record({
        attachment_id: String(ref.attachmentId),
        ...(ref.name === undefined ? {} : { name: String(ref.name) }),
        observation_id: String(screenObservation?.observation_id ?? ''),
        episode_id: String(bundle?.episode_id ?? ''),
        target_id: String(bundle?.target_id ?? ''),
        raw_frame_id: String(frame.frame_id),
        view_id: String(frame.frame_id),
        view_hash: String(frame.raw_hash ?? ''),
        raw_frame_hash: String(frame.raw_hash ?? ''),
        preview_hash: routePreview.preview.hash,
        preview_width: routePreview.preview.width,
        preview_height: routePreview.preview.height,
        preview_bytes: routePreview.preview.bytes,
        preview_media_type: routePreview.preview.media_type,
        view_width: Number(ref.width),
        view_height: Number(ref.height),
        visual_purity: String(frame.visual_purity ?? 'P0'),
        sources: ['SCREEN_RAW'],
        ocr_item_count: 0,
        producer: 'dsh-gui-operator/m5',
        created_at: new Date().toISOString(),
      })
      imageRefs.push({
        attachment: ref,
        frame_id: String(frame.frame_id),
        capture_seq: Number(frame.capture_seq),
        capture_monotonic: Number(frame.capture_monotonic),
        image_index: imageIndex,
        route_preview: routePreview as unknown as Record<string, unknown>,
      })
      imageIndex += 1
    }
    if (options.includeVideo && imageRefs.length === 0) {
      throw new GuiError('SENSOR_UNAVAILABLE', 'video observation returned no frames')
    }
    const projection = buildMultimodalProjection(bundle, imageRefs, {
      modelRoute: `${route.provider}/${route.model}`,
    })
    this.audit('multimodal.projected', {
      session_id: String(agent.session.id),
      episode_id: bundle?.episode_id ?? null,
      observation_id: screenObservation?.observation_id ?? null,
      image_blocks: (base === null ? 0 : 1) + imageRefs.length,
      video_frames: imageRefs.length,
      audio_captured: bundle?.audio !== null && bundle?.audio !== undefined,
      asr_segments: Array.isArray(bundle?.asr?.segments) ? bundle.asr.segments.length : 0,
      raw_audio_model_exposed: false,
      native_audio_content: false,
      native_video_content: false,
      model_route: `${route.provider}/${route.model}`,
      visual_purity: bundle?.visual_purity ?? null,
    })
    if (base !== null) {
      const sources = Array.from(new Set([
        ...(Array.isArray(base.sources) ? base.sources.map(String) : []),
        ...(Array.isArray(projection.metadata.sources) ? projection.metadata.sources.map(String) : []),
      ]))
      const environmentSlots = Array.from(new Set([
        ...(Array.isArray(base.environment_slots) ? base.environment_slots.map(String) : []),
        ...(Array.isArray(projection.metadata.environment_slots) ? projection.metadata.environment_slots.map(String) : []),
      ]))
      const modalities = Array.from(new Set([
        ...(Array.isArray(base.modalities) ? base.modalities.map(String) : []),
        ...(Array.isArray(projection.metadata.modalities) ? projection.metadata.modalities.map(String) : []),
      ]))
      return {
        ...base,
        sources,
        environment_slots: environmentSlots,
        modalities,
        multimodal: projection.metadata,
        content: [
          ...(Array.isArray(base.content) ? base.content : []),
          ...(Array.isArray(projection.content) ? projection.content : []),
        ],
      }
    }
    return {
      ...projection.metadata,
      content: projection.content,
    }
  }

  assessAction(action: any): { decision: 'allow' | 'require_approval' | 'deny'; reason?: string } {
    const decision = this.safety.evaluate('', action)
    return {
      decision: decision.decision,
      ...(decision.decision === 'allow' ? {} : { reason: `${decision.rule_id}: ${decision.reason}` }),
    }
  }

  private async requestApproval(
    agent: any,
    exec: any,
    mapping: EpisodeMapping,
    actionId: string,
    actionHash: string,
    decision: SafetyDecision,
  ): Promise<{ outcome: string; approvalRef: string; token?: string; tokenHash: string; expiresAt: number; serviceAvailable: boolean }> {
    const approvalRef = 'apl_' + randomBytes(12).toString('hex')
    const token = 'atl_' + randomBytes(24).toString('hex')
    const tokenHash = 'sha256:' + createHash('sha256').update(token).digest('hex')
    const requestedAt = Date.now() / 1000
    const ttlMs = Math.max(1000, Math.min(120000, decision.approval_ttl_ms ?? 30000))
    const expiresAt = requestedAt + ttlMs / 1000
    const sessionId = String(agent?.session?.id)
    const base = {
      adapter_ref: approvalRef,
      action_id: actionId,
      action_hash: actionHash,
      episode_id: mapping.episodeId,
      target_id: mapping.targetId,
      session_id: sessionId,
      tool_name: 'gui_act',
      tool_call_id: exec?.callId ?? null,
      rule_id: decision.rule_id,
      rule_version: decision.rule_version,
      risk: decision.risk,
      reason: decision.reason,
      approval_ttl_ms: ttlMs,
      expires_at_epoch: expiresAt,
      token_hash: tokenHash,
    }
    this.approvals.append({ ts: new Date().toISOString(), kind: 'approval.requested', ...base })
    const approval = agent?.ctx?.get?.('approval') ?? this.ctx?.get?.('approval')
    let outcome = 'unavailable'
    const serviceAvailable = approval !== undefined && typeof approval.request === 'function'
    if (serviceAvailable) {
      const controller = new AbortController()
      let timeout: NodeJS.Timeout | undefined
      const onAbort = (): void => controller.abort()
      try {
        exec?.signal?.addEventListener?.('abort', onAbort, { once: true })
        const timed = new Promise<string>(resolve => {
          timeout = setTimeout(() => {
            controller.abort()
            resolve('cancelled')
          }, ttlMs)
          timeout.unref?.()
        })
        const requested = Promise.resolve(
          approval.request({
            agent,
            toolName: 'gui_act',
            callId: exec?.callId,
            reason: `${decision.rule_id} (${decision.risk}): ${decision.reason}`,
            signal: controller.signal,
          }),
        ).catch((error: any) => {
          this.audit('approval.request_error', {
            session_id: sessionId,
            adapter_ref: approvalRef,
            error: String(error?.message ?? error),
          })
          return 'unavailable'
        })
        const result = await Promise.race([requested, timed])
        outcome = typeof result === 'string' ? result : 'unavailable'
      } catch (error: any) {
        this.audit('approval.request_error', {
          session_id: sessionId,
          adapter_ref: approvalRef,
          error: String(error?.message ?? error),
        })
        outcome = 'unavailable'
      } finally {
        if (timeout !== undefined) clearTimeout(timeout)
        exec?.signal?.removeEventListener?.('abort', onAbort)
      }
    }
    if (!['allowed-once', 'rejected', 'cancelled', 'unavailable'].includes(outcome)) {
      outcome = 'unavailable'
    }
    this.approvals.append({
      ts: new Date().toISOString(),
      kind: 'approval.decided',
      ...base,
      outcome,
      allowed_once: outcome === 'allowed-once',
      decided_at_epoch: Date.now() / 1000,
    })
    this.audit('approval.decided', {
      session_id: sessionId,
      adapter_ref: approvalRef,
      action_id: actionId,
      action_hash: actionHash,
      outcome,
    })
    return {
      outcome,
      approvalRef,
      ...(outcome === 'allowed-once' ? { token } : {}),
      tokenHash,
      expiresAt,
      serviceAvailable,
    }
  }

  async askUserAgent(agent: any, exec: any, args: any): Promise<Record<string, unknown>> {
    const action = args?.action ?? {}
    const intent = action.intent
    if (!['request_approval', 'request_takeover', 'abort'].includes(intent)) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'ask_user.intent must be request_approval, request_takeover or abort')
    }
    const controlRef = 'ctlreq_' + randomBytes(10).toString('hex')
    const record = {
      ts: new Date().toISOString(),
      kind: 'control.requested',
      control_ref: controlRef,
      intent,
      session_id: String(agent?.session?.id),
      tool_call_id: exec?.callId ?? null,
    }
    appendFileSync(this.controlRequestsPath, JSON.stringify(record) + '\n', { mode: 0o600 })
    this.audit('control.asked', record)
    // Fixed control intent only. The Host never returns a human/environment
    // answer here; approval remains the DSH Approval path and takeover remains
    // a trusted control-plane action.
    const value = {
      asked: true,
      intent,
      control_ref: controlRef,
      status: 'control_request_recorded',
      answer: null,
      kind: 'HOST_CONTROL_REQUEST',
      content: [{ type: 'text', text: JSON.stringify({ asked: true, intent, control_ref: controlRef, status: 'control_request_recorded' }) }],
    }
    return value
  }

  private roundHalfUp(value: number): number {
    return Math.floor(value + 0.5)
  }

  /** Resolve an OCR/SoM ref in the current observation to native screen_px. */
  private resolveRefAction(action: any, observationId?: string): any {
    if (action === null || typeof action !== 'object') {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'action must be an object')
    }
    if (typeof action.ref !== 'string') return action
    if (action.x !== undefined || action.y !== undefined) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'a ref action must not also contain x/y')
    }
    if (typeof observationId !== 'string' || observationId.length === 0) {
      throw new GuiError('STALE_OBSERVATION', 'a ref action requires observation_id')
    }
    if (action.type !== 'move' && action.type !== 'click') {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'ref is supported only for move/click')
    }
    const bundle = this.observationBundles.get(observationId)
    if (bundle === undefined) {
      throw new GuiError('STALE_OBSERVATION', 'ref requires the current project observation bundle')
    }
    const ocr = ocrSlot(bundle)
    if (ocr === undefined) {
      throw new GuiError('TRANSFORM_MISMATCH', 'ref requires a P1/scaffolded observation with OCR candidates')
    }
    const matches = (Array.isArray(ocr.items) ? ocr.items : []).filter((item: any) => item?.ref === action.ref)
    if (matches.length !== 1) {
      throw new GuiError(
        'TRANSFORM_MISMATCH',
        matches.length === 0
          ? `ref ${action.ref} is not in the current observation`
          : `ref ${action.ref} is ambiguous in the current observation`,
        { ref: action.ref, matches: matches.length },
      )
    }
    const bbox = matches[0].bbox
    if (!Array.isArray(bbox) || bbox.length !== 4) {
      throw new GuiError('TRANSFORM_MISMATCH', 'OCR ref has no valid bbox')
    }
    const x = this.roundHalfUp((Number(bbox[0]) + Number(bbox[2])) / 2)
    const y = this.roundHalfUp((Number(bbox[1]) + Number(bbox[3])) / 2)
    const image = primaryImageSlot(bundle)
    return {
      ...action,
      x,
      y,
      ref: action.ref,
      ref_view_id: String(image.view_id),
      ref_bbox: [Number(bbox[0]), Number(bbox[1]), Number(bbox[2]), Number(bbox[3])],
    }
  }

  async zoomAgent(agent: any, exec: any, args: any): Promise<Record<string, unknown>> {
    const mapping = await this.ensureEpisode(agent, exec?.signal)
    const observationId = args?.observation_id
    if (typeof observationId !== 'string' || observationId.length === 0) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'zoom requires observation_id')
    }
    const action = args.action ?? {}
    for (const key of ['x', 'y', 'w', 'h']) {
      if (!Number.isInteger(action[key])) {
        throw new GuiError('SCHEMA_UNSUPPORTED', `zoom.${key} must be an integer`)
      }
    }
    const scale = action.scale ?? 1
    if (typeof scale !== 'number' || !Number.isFinite(scale) || scale <= 0 || scale > 8) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'zoom.scale must be a number from 0 to 8')
    }
    const raw = action.raw ?? false
    if (typeof raw !== 'boolean') {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'zoom.raw must be boolean')
    }
    await this.grantBundleBudget(
      agent, 'zoom',
      Math.max(1, Math.round(action.w * scale)),
      Math.max(1, Math.round(action.h * scale)),
      exec?.signal,
    )
    const result = await this.sidecar.call<any>('view.zoom', {
      episode_id: mapping.episodeId,
      observation_id: observationId,
      x: action.x,
      y: action.y,
      width: action.w,
      height: action.h,
      scale,
      raw,
    })
    this.audit('observation.zoom', {
      session_id: String(agent.session.id),
      from_observation_id: observationId,
      observation_id: result.observation_id,
      raw_frame_id: result.bundle?.slots?.[0]?.raw_frame_id,
      view_id: result.view?.id,
      raw,
      scale,
    })
    return this.modelValue(agent, exec, result, {
      zoom: {
        from_observation_id: observationId,
        action: { type: 'zoom', ...action },
        view_id: result.view?.id,
        source_rect: result.view?.transform?.source_rect,
      },
    })
  }

  async actAgent(agent: any, exec: any, args: any): Promise<Record<string, unknown>> {
    const mapping = await this.ensureEpisode(agent, exec?.signal)
    const observationId = args?.observation_id
    if (typeof observationId !== 'string' || observationId.length === 0) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'gui_act environment actions require observation_id')
    }
    const sessionId = String(agent.session.id)
    const grant = this.safety.grantFor(sessionId)
    const fullAccess = this.fullAccessFor(agent)
    this.audit('safety.full_access_probe', {
      session_id: sessionId, full_access: fullAccess,
      task_id: grant?.task_id ?? null,
    })
    try {
      const ap = agent?.ctx?.get?.('approval') ?? this.ctx?.get?.('approval')
      const pp = agent?.ctx?.get?.('permissionPresets') ?? this.ctx?.get?.('permissionPresets')
      const evs = agent?.session?.snapshotEvents?.() ?? []
      this.audit('safety.full_access_signals', {
        session_id: sessionId,
        approval_override: typeof ap?.overrideOf === 'function' ? ap.overrideOf(agent?.session) : 'unavailable',
        preset_current: typeof pp?.current === 'function' ? pp.current(agent?.session) : 'unavailable',
        recent_event_types: evs.slice(-8).map((e: any) => String(e?.type)),
      })
    } catch { /* diagnostic only */ }
    const usedActions = this.actionCounts.get(sessionId) ?? 0
    if (!fullAccess && grant?.action_budget !== undefined && usedActions >= grant.action_budget) {
      this.audit('budget.action_exceeded', {
        session_id: sessionId,
        task_id: grant.task_id,
        used: usedActions,
        budget: grant.action_budget,
      })
      throw new GuiError('BUDGET_EXCEEDED', 'task action budget exhausted', { task_id: grant.task_id })
    }
    const resolvedAction = this.resolveRefAction(args.action, observationId)
    const normalized = normalizeHostAction(resolvedAction, this.config.width, this.config.height)
    const expectedHash = hostActionHash(normalized)
    const received = await this.sidecar.call<any>('act.receive', {
      episode_id: mapping.episodeId,
      observation_id: observationId,
      client_action_id: String(exec?.callId ?? `call_${Date.now()}`),
      action: normalized,
    })
    if (received?.normalized_action_hash !== undefined && received.normalized_action_hash !== expectedHash) {
      await this.sidecar.call('act.deny', {
        action_id: received.action_id,
        code: 'POLICY_DENIED',
        reason: 'Host and sidecar normalized action hash mismatch',
        decision_ref: 'host-normalization-mismatch',
      }).catch(() => undefined)
      throw new GuiError('POLICY_DENIED', 'Host and sidecar normalized action hash mismatch')
    }
    if (received?.duplicate === true && received?.state === 'RESULT_RECORDED') {
      if (received.observation === undefined) {
        throw new GuiError('POLICY_DENIED', 'duplicate completed action has no stored observation')
      }
      return this.modelValue(agent, exec, received.observation, {
        action_id: received.action_id,
        action_type: received.normalized_action?.type,
        action_hash: received.normalized_action_hash,
        outcome: received.outcome,
        changed: received.changed,
        input: received.input,
      })
    }
    const actionId = received.action_id
    const actionHash = received.normalized_action_hash ?? expectedHash
    const normalizedAction = received.normalized_action ?? normalized
    if (!received.duplicate) {
      this.actionCounts.set(sessionId, usedActions + 1)
    }
    if (fullAccess) {
      this.audit('safety.full_access_action', {
        session_id: sessionId, action_type: normalizedAction?.type,
        rule_id: 'safety/dsh-full-access',
        note: 'DSH Full access: task grant allowlist/R3/budgets bypassed; takeover/emergency retained',
      })
    }
    const decision = this.safeEvaluate(sessionId, normalizedAction, mapping.targetId, fullAccess)
    const deny = async (code: string, reason: string, decisionRef: string): Promise<never> => {
      try {
        await this.sidecar.call('act.deny', {
          action_id: actionId,
          code,
          reason,
          decision_ref: decisionRef,
        })
      } catch {
        // The local decision is still fail-closed; no action executes.
      }
      throw new GuiError(code, reason)
    }
    if (decision.decision === 'deny') {
      return deny('POLICY_DENIED', `${decision.rule_id}: ${decision.reason}`, decision.rule_id)
    }
    let approvalToken: string | undefined
    if (decision.decision === 'require_approval') {
      try {
        await this.sidecar.call('act.policy', {
          action_id: actionId,
          decision: 'require_approval',
          rule_id: decision.rule_id,
          action_hash: actionHash,
        })
      } catch (error: any) {
        return deny('APPROVAL_REQUIRED', 'sidecar could not persist the approval requirement', decision.rule_id)
      }
      const approval = await this.requestApproval(agent, exec, mapping, actionId, actionHash, decision)
      const dshOutcome = approval.outcome
      const assistance = ['allowed-once', 'rejected'].includes(dshOutcome)
        ? {
            kind: 'HUMAN_APPROVAL',
            source: 'dsh_approval',
            actor: 'simulated_human_or_approval_ui',
            payload: {
              outcome: dshOutcome,
              adapter_ref: approval.approvalRef,
              rule_id: decision.rule_id,
              risk: decision.risk,
              tool_call_id: exec?.callId ?? null,
            },
          }
        : undefined
      if (approval.serviceAvailable || approval.outcome !== 'unavailable') {
        try {
          const recorded = await this.sidecar.call<any>('approval.record', {
            approval_ref: approval.approvalRef,
            episode_id: mapping.episodeId,
            action_id: actionId,
            action_hash: actionHash,
            session_id: sessionId,
            target_id: mapping.targetId,
            tool_call_id: exec?.callId ?? null,
            decision: dshOutcome === 'allowed-once' ? 'allow' : 'deny',
            outcome: dshOutcome,
            allowed_once: dshOutcome === 'allowed-once',
            requested_at: Date.now() / 1000,
            decided_at: Date.now() / 1000,
            expires_at: approval.expiresAt,
            token_hash: dshOutcome === 'allowed-once' ? approval.tokenHash : null,
            payload: { rule_id: decision.rule_id, rule_version: decision.rule_version, risk: decision.risk },
            assistance,
          })
          this.approvals.append({
            ts: new Date().toISOString(),
            kind: 'approval.sidecar_bound',
            approval_ref: approval.approvalRef,
            sidecar_record: recorded,
          })
        } catch (error: any) {
          this.approvals.append({
            ts: new Date().toISOString(),
            kind: 'approval.sidecar_bind_failed',
            approval_ref: approval.approvalRef,
            error: String(error?.message ?? error),
          })
          return deny('APPROVAL_REQUIRED', 'approval could not be bound in the sidecar', approval.approvalRef)
        }
      }
      if (dshOutcome !== 'allowed-once' || approval.token === undefined) {
        await deny('APPROVAL_REQUIRED', `approval outcome: ${dshOutcome}`, approval.approvalRef)
      }
      approvalToken = approval.token
      this.approvals.append({
        ts: new Date().toISOString(),
        kind: 'approval.execute',
        approval_ref: approval.approvalRef,
        action_id: actionId,
        action_hash: actionHash,
      })
    }
    // The post-action observation is the next model-visible bundle. Grant its
    // budget before dispatch so an action's returned view is never unbudgeted.
    await this.grantBundleBudget(agent, 'action-post', this.config.width, this.config.height, exec?.signal)
    const result = await this.sidecar.call<any>('act.execute', {
      action_id: actionId,
      ...(approvalToken === undefined ? {} : { approval_token: approvalToken }),
    })
    if (result?.duplicate === true && result?.observation === undefined) {
      return result
    }
    return this.modelValue(agent, exec, result.observation, {
      action_id: result.action_id,
      action_type: normalizedAction?.type,
      action_hash: actionHash,
      outcome: result.outcome,
      changed: result.changed,
      input: result.input,
    })
  }

  private safeEvaluate(sessionId: string, action: any, targetId?: string, fullAccess = false): SafetyDecision {
    return this.safety.evaluate(sessionId, action, targetId, fullAccess)
  }

  async waitAgent(agent: any, exec: any, args: any): Promise<Record<string, unknown>> {
    const observationId = args?.observation_id
    if (typeof observationId !== 'string' || observationId.length === 0) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'wait requires observation_id')
    }
    const ms = args?.action?.ms
    if (!Number.isInteger(ms) || ms < 0 || ms > 10_000) {
      throw new GuiError('SCHEMA_UNSUPPORTED', 'wait.ms must be an integer from 0 to 10000')
    }
    await this.ensureEpisode(agent, exec?.signal)
    await new Promise<void>((resolve, reject) => {
      if (exec?.signal?.aborted) {
        reject(new GuiError('POLICY_DENIED', 'wait aborted'))
        return
      }
      const timer = setTimeout(() => {
        exec?.signal?.removeEventListener?.('abort', onAbort)
        resolve()
      }, ms)
      const onAbort = (): void => {
        clearTimeout(timer)
        reject(new GuiError('POLICY_DENIED', 'wait aborted'))
      }
      exec?.signal?.addEventListener?.('abort', onAbort, { once: true })
    })
    return this.observeAgent(agent, exec, observationId)
  }

  async finishAgent(agent: any, exec: any, args: any): Promise<Record<string, unknown>> {
    const action = args?.action ?? {}
    const status = action.status ?? 'failure'
    const summary = typeof action.summary === 'string' ? action.summary : ''
    const sessionId = String(agent.session.id)
    const mapping = this.mappings.get(sessionId)
    let closedEpisode: EpisodeInheritance | null = null
    if (mapping !== undefined) {
      const closed = await this.closeEpisodeForSession(sessionId, 'FINISHED_BY_AGENT')
      closedEpisode = {
        episodeId: mapping.episodeId,
        finalAutonomy: String(closed?.final_autonomy ?? 'agent_only'),
        assistanceEvents: Array.isArray(closed?.assistance_events) ? closed.assistance_events : [],
      }
    } else {
      // A second finish, or finish before any observation, must not open a
      // fresh episode merely to close it.
      try {
        closedEpisode = await this.closeActiveEpisodeForSession(sessionId, 'FINISHED_BY_AGENT')
      } catch {
        // Closing is best-effort for a session that already has no active
        // episode; no input is affected.
      }
    }
    this.audit('episode.finish', {
      session_id: sessionId,
      episode_id: mapping?.episodeId ?? null,
      status,
      summary_chars: summary.length,
    })
    exec?.concludeTurn?.()
    const value = {
      finished: true,
      status,
      summary,
      oracle_verified: false,
      episode_id: closedEpisode?.episodeId ?? mapping?.episodeId ?? null,
      final_autonomy: closedEpisode?.finalAutonomy ?? 'agent_only',
      assistance_events: closedEpisode?.assistanceEvents ?? [],
      content: [{ type: 'text', text: JSON.stringify({ finished: true, status, oracle_verified: false, final_autonomy: closedEpisode?.finalAutonomy ?? 'agent_only' }) }],
    }
    return value
  }

  // -- M2 human takeover control plane ---------------------------------
  private liveAgent(sessionId: string): any {
    try {
      return this.ctx?.agents?.get?.(sessionId)
        ?? this.ctx?.get?.('agents')?.get?.(sessionId)
    } catch {
      return undefined
    }
  }

  async requestTakeover(sessionId: string, reason: string): Promise<Record<string, unknown>> {
    const requested = await this.sidecar.call<any>('control.request_takeover', {
      target_id: this.config.targetId,
      session_id: sessionId,
      reason,
    })
    const agent = this.liveAgent(sessionId)
    let cancelled = false
    try {
      const controller = this.ctx?.get?.('sessionController')
      if (controller !== undefined && typeof controller.cancel === 'function') {
        controller.cancel({ sessionId })
        cancelled = true
      } else {
        agent?.cancel?.({ kind: 'user' }, { keepInbox: true })
        cancelled = true
      }
    } catch (error: any) {
      this.audit('takeover.cancel_error', { session_id: sessionId, error: String(error?.message ?? error) })
    }
    // M2 has no generic mid-turn pause. Wait for the cancelled turn/tool to
    // converge, bounded by the control-plane timeout, before AGENT_QUIESCED.
    let converged = false
    if (agent !== undefined && typeof agent.whenIdle === 'function') {
      try {
        await Promise.race([
          Promise.resolve(agent.whenIdle()).then(() => { converged = true }),
          new Promise<void>(resolve => setTimeout(resolve, 5000)),
        ])
      } catch {
        // The sidecar target gate still blocks even if convergence is late.
      }
    }
    const quiesced = await this.sidecar.call<any>('control.quiesced', {
      target_id: this.config.targetId,
      reason,
    })
    this.audit('takeover.requested', {
      session_id: sessionId, reason, cancelled, converged, control_state: quiesced.control_state,
    })
    return { ...requested, quiesced, cancelled, converged }
  }

  async completeTakeover(sessionId: string, reason: string, takeoverRef = 'control_plane'): Promise<Record<string, unknown>> {
    const active = await this.sidecar.call<any>('control.human_active', {
      target_id: this.config.targetId,
      reason,
      takeover_ref: takeoverRef,
    })
    this.audit('takeover.human_active', { session_id: sessionId, reason, takeover_ref: takeoverRef })
    return active
  }

  async resumeAgent(sessionId: string, reason: string): Promise<Record<string, unknown>> {
    const resumed = await this.sidecar.call<any>('control.resume_agent', {
      target_id: this.config.targetId,
      reason,
    })
    this.audit('takeover.agent_resumed', { session_id: sessionId, reason })
    return resumed
  }

  async lastEpisode(sessionId: string): Promise<Record<string, unknown> | null> {
    return this.sidecar.call('episode.last', { session_id: sessionId })
  }

  // -- LLM request audit / prompt inspection ----------------------------
  private isGraphicMetadataText(text: string): boolean {
    return (text.includes('"schema_version":"gui.observation/v0"')
      && text.includes('"producer":"dsh-gui-operator/m1"'))
      || text.includes('"schema_version":"gui.multimodal/v0"')
  }

  inspectRequest(options: any): { blocked: boolean; reason?: string; record: Record<string, unknown> } {
    const sessionId = options?.sessionId === undefined ? undefined : String(options.sessionId)
    const primary = options?.purpose === undefined
    const toolNames = Array.isArray(options?.tools) ? options.tools.map((t: any) => String(t.name)) : []
    const messages: any[] = Array.isArray(options?.messages) ? options.messages : []
    const imageAttachments: any[] = []
    const allTexts: string[] = []
    const runtimeContexts: string[] = []
    const systemTexts: string[] = []
    const toolTexts: string[] = []
    const walkContent = (content: any): void => {
      if (!Array.isArray(content)) return
      for (const block of content) {
        if (block?.type === 'image' && block?.attachment !== undefined) imageAttachments.push(block.attachment)
        if (block?.type === 'text' && typeof block.text === 'string') {
          allTexts.push(block.text)
        }
        if (Array.isArray(block?.content)) walkContent(block.content)
        if (Array.isArray(block?.attachments)) {
          for (const attachment of block.attachments) imageAttachments.push(attachment)
        }
      }
    }
    for (const message of messages) {
      const content = Array.isArray(message?.content) ? message.content : []
      walkContent(content)
      const text = content
        .filter((block: any) => block?.type === 'text' && typeof block.text === 'string')
        .map((block: any) => block.text)
        .join('\n')
      if (message?.role === 'system') systemTexts.push(text)
      if (message?.source?.kind === 'runtime-context') runtimeContexts.push(text)
      if (message?.role === 'tool') toolTexts.push(text)
    }
    const imageBlocks = imageAttachments.length
    const envImages = imageAttachments.filter((attachment: any) =>
      this.environment.has(String(attachment?.attachmentId), attachment?.name === undefined ? undefined : String(attachment.name)),
    )
    let environmentMetadataCount = 0
    let ocrMetadataCount = 0
    for (const text of allTexts) {
      if (!this.isGraphicMetadataText(text)) continue
      environmentMetadataCount += 1
      if (/"environment_slots":\[[^\]]*"ocr"/.test(text)) ocrMetadataCount += 1
    }
    const hasEnvironmentContent = envImages.length > 0 || environmentMetadataCount > 0
    const providerSupported = options?.provider === this.config.exposureProvider
    const combinedRuntime = runtimeContexts.join('\n')
    const forbiddenContext = [
      'Current working directory:',
      'Current DSH file policy:',
      'Current runtime context. This snapshot supersedes earlier runtime-context snapshots.\n\nCurrent working directory:',
    ].some(needle => combinedRuntime.includes(needle) || systemTexts.some(t => t.includes(needle)))
    const placeholder = toolTexts.some(text => text.includes('[image omitted because this model accepts text only') || text.includes('[image unavailable'))
    const record = {
      session_id: sessionId,
      purpose: options?.purpose ?? null,
      provider: options?.provider,
      model: options?.model,
      run_profile_hash: sessionId === undefined ? null : this.runProfileHashForSession(sessionId),
      tool_names: toolNames,
      image_blocks: imageBlocks,
      environment_image_blocks: envImages.length,
      environment_metadata_count: environmentMetadataCount,
      ocr_metadata_count: ocrMetadataCount,
      has_environment_content: hasEnvironmentContent,
      environment_provider_supported: providerSupported,
      runtime_context_present: runtimeContexts.length > 0,
      forbidden_context: forbiddenContext,
      placeholder_image: placeholder,
      system_chars: systemTexts.join('\n').length,
      runtime_context_chars: combinedRuntime.length,
      primary,
    }
    let reason: string | undefined
    if (hasEnvironmentContent && !providerSupported) {
      reason = 'no actual exposure transport tap for the model provider carrying GUI environment content'
    }
    if (this.isGraphicSession(sessionId) && primary) {
      if (toolNames.some((name: string) => !ALLOWED_TOOL_NAMES.includes(name))) {
        reason = 'non-GUI tool schema in graphic request'
      } else if (placeholder) {
        reason = 'image placeholder in graphic request'
      } else if (forbiddenContext) {
        reason = 'non-screen environment context in graphic request'
      }
    }
    return { blocked: reason !== undefined, reason, record }
  }
}
