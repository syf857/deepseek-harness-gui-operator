import { appendFileSync, mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
/** Adapter-owned approval binding ledger. */
export class ApprovalLedger {
    path;
    constructor(dataDir) {
        this.path = path.join(dataDir, 'approvals.jsonl');
        mkdirSync(path.dirname(this.path), { recursive: true });
    }
    append(event) {
        appendFileSync(this.path, JSON.stringify(event) + '\n', { mode: 0o600 });
    }
    events() {
        try {
            return readFileSync(this.path, 'utf8')
                .split('\n')
                .filter(line => line.trim().length > 0)
                .map(line => JSON.parse(line));
        }
        catch {
            return [];
        }
    }
}
//# sourceMappingURL=approval-ledger.js.map