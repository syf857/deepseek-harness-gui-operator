import { closeSync, fsyncSync, mkdirSync, openSync, readFileSync, writeSync } from 'node:fs'
import path from 'node:path'

/** Append-only, fsync'd actual-provider exposure records. */
export class ExposureLedger {
  readonly path: string
  private sequence = 0

  constructor(dataDir: string) {
    this.path = path.join(dataDir, 'exposure.jsonl')
    mkdirSync(path.dirname(this.path), { recursive: true })
  }

  append(event: Record<string, unknown>): void {
    const fd = openSync(this.path, 'a', 0o600)
    try {
      writeSync(fd, JSON.stringify(event) + '\n')
      fsyncSync(fd)
    } finally {
      closeSync(fd)
    }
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

  nextRequestId(): string {
    this.sequence += 1
    return `exp_${Date.now().toString(36)}_${this.sequence.toString().padStart(4, '0')}`
  }
}
