import { appendFileSync, mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
/** Durable map from DSH attachment identities to GUI environment provenance. */
export class EnvironmentAttachmentIndex {
    path;
    byKey = new Map();
    byId = new Map();
    constructor(dataDir) {
        this.path = path.join(dataDir, 'environment-attachments.jsonl');
        mkdirSync(path.dirname(this.path), { recursive: true });
        this.load();
    }
    static exactKey(attachmentId, name) {
        return `${attachmentId}\u0000${name ?? ''}`;
    }
    load() {
        try {
            const text = readFileSync(this.path, 'utf8');
            for (const line of text.split('\n')) {
                if (!line.trim())
                    continue;
                try {
                    const entry = JSON.parse(line);
                    if (typeof entry.attachment_id === 'string')
                        this.insert(entry);
                }
                catch {
                    // A partially written final line is ignored; earlier records remain.
                }
            }
        }
        catch {
            // No environment attachments have been projected yet.
        }
    }
    insert(entry) {
        this.byKey.set(EnvironmentAttachmentIndex.exactKey(entry.attachment_id, entry.name), entry);
        const list = this.byId.get(entry.attachment_id) ?? [];
        list.push(entry);
        this.byId.set(entry.attachment_id, list);
    }
    record(entry) {
        this.insert(entry);
        appendFileSync(this.path, JSON.stringify(entry) + '\n', { mode: 0o600 });
    }
    lookup(attachmentId, name) {
        const exact = this.byKey.get(EnvironmentAttachmentIndex.exactKey(attachmentId, name));
        if (exact !== undefined)
            return exact;
        const list = this.byId.get(attachmentId);
        return list === undefined ? undefined : list[list.length - 1];
    }
    has(attachmentId, name) {
        return this.lookup(attachmentId, name) !== undefined;
    }
    all() {
        return [...this.byKey.values()];
    }
}
//# sourceMappingURL=environment-attachments.js.map