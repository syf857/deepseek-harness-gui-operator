import { randomUUID } from 'node:crypto'
import { readFileSync, writeFileSync } from 'node:fs'

export const name = 'm1-driver'
export const inject = ['agents', 'sessionController']

function serializeEvent(event) {
  try {
    return JSON.parse(JSON.stringify(event))
  } catch {
    return { type: event?.type, unserializable: true }
  }
}

function finalAssistantText(events) {
  const assistant = events.filter(event => event?.type === 'assistant/message')
  for (let index = assistant.length - 1; index >= 0; index -= 1) {
    const content = assistant[index]?.data?.message?.content
    if (!Array.isArray(content)) continue
    const text = content
      .filter(block => block?.type === 'text' && typeof block.text === 'string')
      .map(block => block.text)
      .join('\n')
    if (text.trim().length > 0) return text
  }
  return ''
}

async function runTrial(ctx, provider, model, prompt, timeoutMs, forcedSessionId) {
  const result = {
    ok: false,
    session_id: null,
    preset: null,
    provider,
    model,
    prompt_chars: prompt.length,
    events: [],
    final_assistant_text: '',
    tool_calls: [],
    error: null,
    timed_out: false,
  }
  let sessionId = null
  try {
    // The real Web session-controller path. No explicit agentPreset: the
    // profile default must resolve to the graphic preset.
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
      try { agent.cancel({ kind: 'user' }) } catch { /* ignore */ }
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
    result.final_assistant_text = finalAssistantText(result.events)
    result.tool_calls = result.events
      .filter(event => event.type === 'tool/call')
      .map(event => ({
        name: event.data?.name ?? null,
        call_id: event.data?.callId ?? null,
        arguments: event.data?.arguments ?? null,
      }))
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
        await service?.closeEpisodeForSession?.(sessionId, 'M1_DRIVER_TRIAL_END')
      }
    } catch {
      // no active episode is the common case after finish
    }
  }
  return result
}

function writeSummary(path, summary) {
  writeFileSync(path, JSON.stringify(summary, null, 2) + '\n')
}

async function run(ctx) {
  const out = process.env.M1_DRIVER_OUT || '/tmp/m1-driver-result.json'
  const provider = process.env.M1_PROVIDER || 'deepseek-official'
  const model = process.env.M1_MODEL || 'deepseek-flash'
  const promptFile = process.env.M1_PROMPT_FILE
  const prompt = promptFile !== undefined
    ? readFileSync(promptFile, 'utf8')
    : (process.env.M1_PROMPT || '')
  const count = Math.max(1, Number(process.env.M1_TRIALS || '1'))
  const forcedSessionId = process.env.M1_SESSION_ID || undefined
  if (forcedSessionId !== undefined && count !== 1) {
    throw new Error('M1_SESSION_ID requires M1_TRIALS=1')
  }
  const timeoutMs = Number(process.env.M1_DRIVER_TIMEOUT_MS || '240000')
  const summary = {
    schema_version: 'gui.m1-driver/v0',
    ok: false,
    provider,
    model,
    preset: null,
    prompt_file: promptFile ?? null,
    prompt,
    trials: [],
    error: null,
  }
  try {
    for (let index = 0; index < count; index += 1) {
      const trial = await runTrial(ctx, provider, model, prompt, timeoutMs, forcedSessionId)
      summary.trials.push(trial)
      writeSummary(out, summary)
    }
    summary.preset = summary.trials.find(trial => trial.preset)?.preset ?? null
    summary.ok = summary.trials.every(trial => trial.ok && trial.error === null)
    writeSummary(out, summary)
    setTimeout(() => process.exit(summary.ok ? 0 : 2), 100)
  } catch (error) {
    summary.error = {
      name: error?.name ?? 'Error',
      message: error?.message ?? String(error),
      stack: typeof error?.stack === 'string' ? error.stack : null,
    }
    writeSummary(out, summary)
    setTimeout(() => process.exit(1), 100)
  }
}

export function apply(ctx) {
  if (process.env.M1_DRIVER_ENABLED !== '1') return
  setTimeout(() => {
    void run(ctx)
  }, Number(process.env.M1_DRIVER_DELAY_MS || '500'))
}
