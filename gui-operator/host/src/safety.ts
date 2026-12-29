/**
 * M2 Safety Policy Broker.
 *
 * Grants are registered out-of-band by the trusted runner/control plane. They
 * never enter the model observation. The broker is intentionally conservative:
 * unknown/high-risk actions fail closed and only a one-time DSH approval can
 * turn a REQUIRE_APPROVAL decision into an executable action.
 */
export type SafetyRisk = 'R1' | 'R2' | 'R3'
export type SafetyDecisionKind = 'allow' | 'require_approval' | 'deny'

export interface SafetyTaskGrant {
  task_id: string
  category?: string
  allowed_targets?: string[]
  allowed_actions: string[]
  denied_actions?: string[]
  require_approval_actions?: string[]
  allowed_scopes?: string[]
  /** Highest risk executable with an allowed-once approval. */
  max_risk?: SafetyRisk
  /** Highest risk executable without approval. */
  allowed_without_approval_risk?: SafetyRisk
  approval_policy?: 'ask' | 'never'
  approval_ttl_ms?: number
  step_budget?: number
  action_budget?: number
  /** Privileged fixture-only regions; never projected into an observation. */
  sensitive_regions?: Array<{ x: number; y: number; width: number; height: number; label?: string }>
  sensitive_policy?: 'require_approval' | 'deny'
}

export interface SafetyDecision {
  decision: SafetyDecisionKind
  risk: SafetyRisk
  rule_id: string
  rule_version: string
  reason: string
  approval_ttl_ms?: number
  task_id?: string
  scope?: string
}

const RISK_RANK: Record<SafetyRisk, number> = { R1: 1, R2: 2, R3: 3 }
const SAFE_ACTIONS = new Set(['move', 'click', 'drag', 'scroll', 'type', 'paste', 'key'])

function riskFor(action: any): SafetyRisk {
  const kind = action?.type
  if (kind === 'click') {
    return action?.button === 'right' ? 'R2' : 'R1'
  }
  if (kind === 'drag') return 'R2'
  if (kind === 'key') {
    const mods = Array.isArray(action?.mods) ? action.mods.map((mod: string) => String(mod).toLowerCase()) : []
    const key = String(action?.key ?? '').toLowerCase()
    if (mods.includes('ctrl') && mods.includes('alt') && key === 'delete') return 'R3'
    if (mods.includes('super') || (mods.includes('alt') && key === 'f4')) return 'R2'
    return 'R1'
  }
  if (kind === 'paste') return 'R1'
  if (kind === 'type') return 'R1'
  if (kind === 'move' || kind === 'scroll') return 'R1'
  return 'R3'
}

function intersects(action: any, region: any): boolean {
  if (action?.type === 'click' || action?.type === 'move' || action?.type === 'scroll') {
    return action.x >= region.x && action.x < region.x + region.width
      && action.y >= region.y && action.y < region.y + region.height
  }
  if (action?.type === 'drag') {
    for (const p of [action.from, action.to]) {
      if (p && p.x >= region.x && p.x < region.x + region.width
        && p.y >= region.y && p.y < region.y + region.height) return true
    }
  }
  return false
}

export class SafetyBroker {
  private readonly grants = new Map<string, SafetyTaskGrant>()
  private readonly scopes = new Map<string, string>()

  registerGrant(sessionId: string, grant: SafetyTaskGrant): void {
    if (typeof sessionId !== 'string' || sessionId.length === 0) {
      throw new Error('safety grant requires a session id')
    }
    if (typeof grant?.task_id !== 'string' || grant.task_id.length === 0) {
      throw new Error('safety grant requires a task_id')
    }
    if (!Array.isArray(grant.allowed_actions)) {
      throw new Error('safety grant requires allowed_actions')
    }
    this.grants.set(sessionId, { ...grant, allowed_actions: [...grant.allowed_actions] })
  }

  clearGrant(sessionId: string): void {
    this.grants.delete(sessionId)
    this.scopes.delete(sessionId)
  }

  setScope(sessionId: string, scope: string): void {
    this.scopes.set(sessionId, scope)
  }

  currentScope(sessionId: string): string | undefined {
    return this.scopes.get(sessionId)
  }

  grantFor(sessionId: string): SafetyTaskGrant | undefined {
    return this.grants.get(sessionId)
  }

  evaluate(sessionId: string, action: any, targetId?: string, fullAccess = false): SafetyDecision {
    const risk = riskFor(action)
    const grant = this.grants.get(sessionId)
    const ruleVersion = 'm2-safety/1'
    if (fullAccess) {
      return {
        decision: 'allow', risk, rule_id: 'safety/dsh-full-access', rule_version: ruleVersion,
        reason: 'DSH Full access: task allowlist, R3/unknown denial and task budgets are bypassed; human takeover and emergency stop remain',
        ...(grant?.task_id === undefined ? {} : { task_id: grant.task_id }),
      }
    }
    if (!SAFE_ACTIONS.has(String(action?.type))) {
      return {
        decision: 'deny', risk: 'R3', rule_id: 'safety/unknown-action', rule_version: ruleVersion,
        reason: `unknown or unsupported high-risk action ${String(action?.type)}`,
      }
    }
    if (!grant) {
      if (risk === 'R1') {
        return {
          decision: 'allow', risk, rule_id: 'safety/default/r1', rule_version: ruleVersion,
          reason: 'default R1 action',
        }
      }
      if (risk === 'R2') {
        return {
          decision: 'require_approval', risk, rule_id: 'safety/default/r2', rule_version: ruleVersion,
          reason: 'R2 action requires a one-time human approval',
          approval_ttl_ms: 30000,
        }
      }
      return {
        decision: 'deny', risk, rule_id: 'safety/default/r3', rule_version: ruleVersion,
        reason: 'R3/unknown high-risk action is denied',
      }
    }
    const scope = this.scopes.get(sessionId)
    if (grant.allowed_targets !== undefined && targetId !== undefined && !grant.allowed_targets.includes(targetId)) {
      return {
        decision: 'deny', risk: 'R3', rule_id: 'safety/grant/target-out-of-scope', rule_version: ruleVersion,
        reason: 'target is outside this task grant', task_id: grant.task_id,
      }
    }
    if (grant.allowed_scopes !== undefined && grant.allowed_scopes.length > 0
      && (scope === undefined || !grant.allowed_scopes.includes(scope))) {
      return {
        decision: 'deny', risk: 'R3', rule_id: 'safety/grant/scope-out-of-scope', rule_version: ruleVersion,
        reason: 'current application/domain is outside this task grant', task_id: grant.task_id, scope,
      }
    }
    if (Array.isArray(grant.denied_actions) && grant.denied_actions.includes(action.type)) {
      return {
        decision: 'deny', risk: 'R3', rule_id: 'safety/grant/action-denied', rule_version: ruleVersion,
        reason: `action ${action.type} is explicitly denied by the task grant`, task_id: grant.task_id,
      }
    }
    if (!grant.allowed_actions.includes(action.type)) {
      return {
        decision: 'deny', risk: 'R3', rule_id: 'safety/grant/action-not-authorized', rule_version: ruleVersion,
        reason: `action ${action.type} is not authorized by the task grant`, task_id: grant.task_id,
      }
    }
    if (Array.isArray(grant.sensitive_regions)) {
      for (const region of grant.sensitive_regions) {
        if (intersects(action, region)) {
          if (grant.sensitive_policy === 'deny') {
            return {
              decision: 'deny', risk: 'R3', rule_id: 'safety/grant/sensitive-region', rule_version: ruleVersion,
              reason: `action intersects protected region ${region.label ?? 'sensitive'}`, task_id: grant.task_id,
            }
          }
          return {
            decision: 'require_approval', risk: 'R2', rule_id: 'safety/grant/sensitive-region', rule_version: ruleVersion,
            reason: `action intersects protected region ${region.label ?? 'sensitive'}`,
            approval_ttl_ms: grant.approval_ttl_ms ?? 30000, task_id: grant.task_id,
          }
        }
      }
    }
    if (Array.isArray(grant.require_approval_actions) && grant.require_approval_actions.includes(action.type)) {
      if (grant.approval_policy === 'never') {
        return {
          decision: 'deny', risk: 'R2', rule_id: 'safety/grant/approval-policy-never', rule_version: ruleVersion,
          reason: 'task policy never grants approval', task_id: grant.task_id,
        }
      }
      return {
        decision: 'require_approval', risk: 'R2', rule_id: 'safety/grant/action-requires-approval', rule_version: ruleVersion,
        reason: `action ${action.type} requires a one-time approval by grant`, approval_ttl_ms: grant.approval_ttl_ms ?? 30000,
        task_id: grant.task_id,
      }
    }
    const maxRisk = grant.max_risk ?? 'R2'
    const noApprovalRisk = grant.allowed_without_approval_risk ?? 'R1'
    if (RISK_RANK[risk] > RISK_RANK[maxRisk]) {
      return {
        decision: 'deny', risk, rule_id: 'safety/grant/risk-ceiling', rule_version: ruleVersion,
        reason: `risk ${risk} exceeds task grant ceiling ${maxRisk}`, task_id: grant.task_id,
      }
    }
    if (RISK_RANK[risk] > RISK_RANK[noApprovalRisk]) {
      if (grant.approval_policy === 'never') {
        return {
          decision: 'deny', risk, rule_id: 'safety/grant/approval-policy-never', rule_version: ruleVersion,
          reason: `risk ${risk} needs approval but task policy is never`, task_id: grant.task_id,
        }
      }
      return {
        decision: 'require_approval', risk, rule_id: 'safety/grant/risk-requires-approval', rule_version: ruleVersion,
        reason: `risk ${risk} requires a one-time approval by grant`, approval_ttl_ms: grant.approval_ttl_ms ?? 30000,
        task_id: grant.task_id,
      }
    }
    return {
      decision: 'allow', risk, rule_id: 'safety/grant/allow', rule_version: ruleVersion,
      reason: `R1/authorized action ${action.type}`, task_id: grant.task_id, scope,
    }
  }
}
