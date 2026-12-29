import { randomUUID } from 'node:crypto'
import { writeFileSync } from 'node:fs'

export const name = 'm0-driver'
export const inject = ['agents', 'sessionController']

function serializeEvent(event) {
  try {
    return JSON.parse(JSON.stringify(event))
  } catch {
    return { type: event?.type, unserializable: true }
  }
}

function contentText(value) {
  const out = []
  const walk = node => {
    if (Array.isArray(node)) return node.forEach(walk)
    if (node === null || typeof node !== 'object') return
    if (node.type === 'text' && typeof node.text === 'string') out.push(node.text)
    if (Array.isArray(node.content)) walk(node.content)
  }
  walk(value)
  return out.join('\n')
}

async function runTrial(ctx, provider, model, prompt, timeoutMs, forcedSessionId) {
  const result = {
    ok: false,
    session_id: null,
    preset: null,
    provider,
    model,
    events: [],
    error: null,
    timed_out: false,
  }
  let sessionId = null
  try {
    // Use the same remote service the Web client uses.  Do not pass an
    // agentPreset: the profile default must resolve to graphic.
    const created = await ctx.sessionController.create({
      cwd: process.cwd(),
      ...(forcedSessionId === undefined ? {} : { sessionId: forcedSessionId }),
    })
    sessionId = created.sessionId
    result.session_id = sessionId
    result.preset = created.agentPreset ?? null
    await ctx.sessionController.selectModel({ sessionId, provider, model })
    const agent = ctx.agents.get(sessionId)
    if (agent === undefined) throw new Error('session controller did not create a live agent')
    await ctx.sessionController.prompt(
      {
        requestId: randomUUID(),
        sessionId,
        mode: 'queue',
        content: [{ type: 'text', text: prompt }],
        clientTimeZone: 'UTC',
      },
      new AbortController().signal,
    )
    const timeout = setTimeout(() => {
      result.timed_out = true
      try {
        agent.cancel({ kind: 'user' })
      } catch {
        // ignore
      }
    }, timeoutMs)
    await agent.whenIdle()
    clearTimeout(timeout)
    result.status = agent.status
    try {
      result.session_header = JSON.parse(JSON.stringify(agent.session.header))
    } catch {
      result.session_header = null
    }
    result.events = agent.session.snapshotEvents().map(serializeEvent)
    const finish = result.events.find(event => event.type === 'turn/end')?.data?.reason
    result.turn_end = finish ?? null
    result.ok = !result.timed_out && finish?.kind === 'completed'
  } catch (error) {
    result.error = {
      name: error?.name ?? 'Error',
      message: error?.message ?? String(error),
      stack: typeof error?.stack === 'string' ? error.stack : null,
    }
  } finally {
    try {
      if (sessionId !== null) {
        const service = ctx.get('guiOperator')
        await service?.closeEpisodeForSession?.(sessionId, 'M0_DRIVER_TRIAL_END')
      }
    } catch {
      // no active episode is the common case after finish
    }
  }
  return result
}

async function runForkTest(ctx, provider, model) {
  const out = process.env.M0_DRIVER_OUT || '/tmp/m0-driver-fork.json'
  const summary = {
    ok: false,
    provider,
    model,
    source_session_id: null,
    source_episode_before_fork: null,
    source_episode_after_fork: null,
    child_session_id: null,
    child_preset: null,
    child_is_seeded: null,
    child_parent_session: null,
    child_episode: null,
    source_tools: [],
    child_seed_event_types: [],
    child_seed_has_m5_tool_result: false,
    child_seed_image_blocks: 0,
    child_seed_m5_text_blocks: 0,
    error: null,
  }
  try {
    const created = await ctx.sessionController.create({ cwd: process.cwd() })
    summary.source_session_id = created.sessionId
    summary.source_preset = created.agentPreset ?? null
    await ctx.sessionController.selectModel({ sessionId: created.sessionId, provider, model })
    const source = ctx.agents.get(created.sessionId)
    if (source === undefined) throw new Error('fork source agent was not created')
    await ctx.sessionController.prompt(
      {
        requestId: randomUUID(),
        sessionId: created.sessionId,
        mode: 'queue',
        content: [{
          type: 'text',
          text: process.env.M0_FORK_PROMPT
            || 'Call gui_observe once. Then reply with only the word observed. Do not call gui_act, note, wait, or finish.',
        }],
        clientTimeZone: 'UTC',
      },
      new AbortController().signal,
    )
    const timeout = setTimeout(() => {
      try { source.cancel({ kind: 'user' }) } catch { /* ignore */ }
    }, Number(process.env.M0_DRIVER_TIMEOUT_MS || '120000'))
    await source.whenIdle()
    clearTimeout(timeout)
    summary.source_tools = source.session.snapshotEvents()
      .filter(event => event.type === 'tool/call')
      .map(event => event.data.name)
    const guiOperator = ctx.get('guiOperator')
    if (guiOperator === undefined) throw new Error('guiOperator service is unavailable')
    summary.source_episode_before_fork = await guiOperator.sidecar.call('episode.resolve', {
      session_id: created.sessionId,
    })
    const fork = await ctx.sessionController.fork({ sessionId: created.sessionId })
    summary.child_session_id = fork.sessionId
    const child = ctx.agents.get(fork.sessionId)
    if (child === undefined) throw new Error('fork child agent was not created')
    summary.child_preset = child.session.header.agentPreset ?? null
    summary.child_is_seeded = child.session.header.isSeeded
    summary.child_parent_session = child.session.header.parentSession ?? null
    const childEvents = child.session.snapshotEvents().map(serializeEvent)
    summary.child_seed_event_types = childEvents.map(event => event?.type ?? 'unknown')
    for (const event of childEvents) {
      if (event?.type !== 'tool/result') continue
      const blocks = Array.isArray(event?.data?.message?.content) ? event.data.message.content : []
      const text = contentText(blocks)
      const m5Text = text.includes('"schema_version":"gui.multimodal/v0"')
      if (m5Text || blocks.some(block => block?.type === 'image')) {
        summary.child_seed_has_m5_tool_result = summary.child_seed_has_m5_tool_result || m5Text
        summary.child_seed_image_blocks += blocks.filter(block => block?.type === 'image').length
        summary.child_seed_m5_text_blocks += m5Text ? 1 : 0
      }
    }
    summary.source_episode_after_fork = await guiOperator.sidecar.call('episode.resolve', {
      session_id: created.sessionId,
    })
    summary.child_episode = await guiOperator.sidecar.call('episode.resolve', {
      session_id: fork.sessionId,
    })
    summary.ok = (
      summary.source_preset === 'graphic'
      && summary.source_episode_before_fork !== null
      && summary.source_episode_after_fork === null
      && summary.child_preset === 'graphic'
      && summary.child_is_seeded === true
      && summary.child_episode === null
      && summary.source_tools.includes('gui_observe')
      && !summary.source_tools.includes('gui_act')
      && (process.env.M0_FORK_M5 !== '1' || (summary.child_seed_has_m5_tool_result && summary.child_seed_image_blocks > 0))
    )
    writeFileSync(out, JSON.stringify(summary, null, 2))
    setTimeout(() => process.exit(summary.ok ? 0 : 2), 100)
  } catch (error) {
    summary.error = {
      name: error?.name ?? 'Error',
      message: error?.message ?? String(error),
      stack: typeof error?.stack === 'string' ? error.stack : null,
    }
    writeFileSync(out, JSON.stringify(summary, null, 2))
    setTimeout(() => process.exit(1), 100)
  }
}

async function run(ctx) {
  const out = process.env.M0_DRIVER_OUT || '/tmp/m0-driver-result.json'
  const provider = process.env.M0_PROVIDER || 'deepseek-official'
  const model = process.env.M0_MODEL || 'deepseek-flash'
  const prompt = process.env.M0_PROMPT || ''
  const count = Math.max(1, Number(process.env.M0_TRIALS || '1'))
  const forcedSessionId = process.env.M0_SESSION_ID || undefined
  if (forcedSessionId !== undefined && count !== 1) {
    throw new Error('M0_SESSION_ID requires M0_TRIALS=1')
  }
  const timeoutMs = Number(process.env.M0_DRIVER_TIMEOUT_MS || '180000')
  const summary = {
    ok: false,
    provider,
    model,
    prompt,
    preset: null,
    trials: [],
    error: null,
  }
  try {
    summary.trials = []
    for (let index = 0; index < count; index += 1) {
      const trial = await runTrial(
        ctx, provider, model, prompt, timeoutMs, forcedSessionId,
      )
      summary.trials.push(trial)
    }
    summary.preset = summary.trials.find(trial => trial.preset)?.preset ?? null
    summary.ok = summary.trials.every(trial => trial.ok && trial.error === null)
    writeFileSync(out, JSON.stringify(summary, null, 2))
    setTimeout(() => process.exit(summary.ok ? 0 : 2), 100)
  } catch (error) {
    summary.error = {
      name: error?.name ?? 'Error',
      message: error?.message ?? String(error),
      stack: typeof error?.stack === 'string' ? error.stack : null,
    }
    writeFileSync(out, JSON.stringify(summary, null, 2))
    setTimeout(() => process.exit(1), 100)
  }
}

export function apply(ctx) {
  if (process.env.M0_DRIVER_ENABLED !== '1') return
  setTimeout(() => {
    if (process.env.M0_FORK_TEST === '1') {
      void runForkTest(
        ctx,
        process.env.M0_PROVIDER || 'deepseek-official',
        process.env.M0_MODEL || 'deepseek-flash',
      )
    } else {
      void run(ctx)
    }
  }, Number(process.env.M0_DRIVER_DELAY_MS || '500'))
}
