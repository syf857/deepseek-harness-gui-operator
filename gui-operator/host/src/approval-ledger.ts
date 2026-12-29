import { appendFileSync, mkdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

/** Adapter-owned approval binding ledger. */
export class ApprovalLedger {
  readonly path: string

  constructor(dataDir: string) {
    this.path = path.join(dataDir, 'approvals.jsonl')
    mkdirSync(path.dirname(this.path), { recursive: true })
  }

  append(event: Record<string, unknown>): void {
    appendFileSync(this.path, JSON.stringify(event) + '\n', { mode: 0o600 })
  }

  events(): Record<string, unknown>[] {
    try {
      return readFileSync(this.path, 'utf8')
        .split('\n')
        .filter(line => line.trim().length > 0)
        .map(line => JSON.parse(line) as Record<string, unknown>)
    } catch {
      return []
    }
  }
}
