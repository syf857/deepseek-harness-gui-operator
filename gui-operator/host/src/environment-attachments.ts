import { appendFileSync, mkdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

export interface EnvironmentAttachment {
  attachment_id: string
  name?: string
  observation_id: string
  episode_id: string
  target_id: string
  raw_frame_id: string
  view_id: string
  view_hash: string
  raw_frame_hash: string
  preview_hash: string
  preview_width: number
  preview_height: number
  preview_bytes: number
  preview_media_type: string
  view_width: number
  view_height: number
  visual_purity: string
  sources: string[]
  ocr_item_count: number
  producer: string
  created_at: string
}

/** Durable map from DSH attachment identities to GUI environment provenance. */
export class EnvironmentAttachmentIndex {
  readonly path: string
  private readonly byKey = new Map<string, EnvironmentAttachment>()
  private readonly byId = new Map<string, EnvironmentAttachment[]>()

  constructor(dataDir: string) {
    this.path = path.join(dataDir, 'environment-attachments.jsonl')
    mkdirSync(path.dirname(this.path), { recursive: true })
    this.load()
  }

  private static exactKey(attachmentId: string, name?: string): string {
    return `${attachmentId}\u0000${name ?? ''}`
  }

  private load(): void {
    try {
      const text = readFileSync(this.path, 'utf8')
      for (const line of text.split('\n')) {
        if (!line.trim()) continue
        try {
          const entry = JSON.parse(line) as EnvironmentAttachment
          if (typeof entry.attachment_id === 'string') this.insert(entry)
        } catch {
          // A partially written final line is ignored; earlier records remain.
        }
      }
    } catch {
      // No environment attachments have been projected yet.
    }
  }

  private insert(entry: EnvironmentAttachment): void {
    this.byKey.set(EnvironmentAttachmentIndex.exactKey(entry.attachment_id, entry.name), entry)
    const list = this.byId.get(entry.attachment_id) ?? []
    list.push(entry)
    this.byId.set(entry.attachment_id, list)
  }

  record(entry: EnvironmentAttachment): void {
    this.insert(entry)
    appendFileSync(this.path, JSON.stringify(entry) + '\n', { mode: 0o600 })
  }

  lookup(attachmentId: string, name?: string): EnvironmentAttachment | undefined {
    const exact = this.byKey.get(EnvironmentAttachmentIndex.exactKey(attachmentId, name))
    if (exact !== undefined) return exact
    const list = this.byId.get(attachmentId)
    return list === undefined ? undefined : list[list.length - 1]
  }

  has(attachmentId: string, name?: string): boolean {
    return this.lookup(attachmentId, name) !== undefined
  }

  all(): EnvironmentAttachment[] {
    return [...this.byKey.values()]
  }
}
