import { createHash } from 'node:crypto';
import { GuiError } from './errors.js';
const ENVIRONMENT_ACTIONS = new Set(['move', 'click', 'drag', 'scroll', 'type', 'paste', 'key']);
const ALL_KNOWN = new Set([...ENVIRONMENT_ACTIONS, 'zoom', 'ask_user', 'wait', 'note', 'finish']);
function asInt(value, field, min, max) {
    if (typeof value !== 'number' || !Number.isInteger(value)) {
        throw new GuiError('SCHEMA_UNSUPPORTED', `${field} must be an integer`);
    }
    if (min !== undefined && value < min)
        throw new GuiError('SCHEMA_UNSUPPORTED', `${field} is below minimum`);
    if (max !== undefined && value > max)
        throw new GuiError('SCHEMA_UNSUPPORTED', `${field} is above maximum`);
    return value;
}
function rejectExtra(action, allowed) {
    const allowedSet = new Set(allowed);
    const extra = Object.keys(action).filter(key => !allowedSet.has(key));
    if (extra.length > 0) {
        throw new GuiError('SCHEMA_UNSUPPORTED', 'unexpected action fields', { fields: extra.sort() });
    }
}
function point(value, field) {
    if (value === null || typeof value !== 'object' || Array.isArray(value)) {
        throw new GuiError('SCHEMA_UNSUPPORTED', `${field} must be an object`);
    }
    rejectExtra(value, ['x', 'y']);
    return { x: asInt(value.x, `${field}.x`), y: asInt(value.y, `${field}.y`) };
}
export function normalizeHostAction(action, width, height) {
    if (action === null || typeof action !== 'object' || Array.isArray(action)) {
        throw new GuiError('SCHEMA_UNSUPPORTED', 'action must be an object');
    }
    const kind = action.type;
    if (typeof kind !== 'string')
        throw new GuiError('SCHEMA_UNSUPPORTED', 'action.type must be a string');
    if (!ALL_KNOWN.has(kind))
        throw new GuiError('SCHEMA_UNSUPPORTED', `unknown action type ${JSON.stringify(kind)}`);
    if (!ENVIRONMENT_ACTIONS.has(kind)) {
        throw new GuiError('ACTION_UNAVAILABLE', 'action is not an M2 sidecar environment input', {
            action: kind,
            handled_by: kind === 'zoom' || kind === 'ask_user' || kind === 'wait' || kind === 'note' || kind === 'finish' ? 'host' : 'unknown',
        });
    }
    let normalized;
    if (kind === 'move') {
        rejectExtra(action, ['type', 'x', 'y', 'ref', 'ref_view_id', 'ref_bbox']);
        normalized = { type: 'move', x: asInt(action.x, 'x'), y: asInt(action.y, 'y') };
    }
    else if (kind === 'click') {
        rejectExtra(action, ['type', 'x', 'y', 'button', 'clicks', 'ref', 'ref_view_id', 'ref_bbox']);
        const button = action.button ?? 'left';
        if (!['left', 'middle', 'right'].includes(button))
            throw new GuiError('SCHEMA_UNSUPPORTED', 'button must be left, middle, or right');
        normalized = {
            type: 'click', x: asInt(action.x, 'x'), y: asInt(action.y, 'y'),
            button, clicks: asInt(action.clicks ?? 1, 'clicks', 1, 2),
        };
    }
    else if (kind === 'drag') {
        rejectExtra(action, ['type', 'from', 'to', 'duration_ms', 'steps']);
        normalized = {
            type: 'drag', from: point(action.from, 'from'), to: point(action.to, 'to'),
            duration_ms: asInt(action.duration_ms ?? 500, 'duration_ms', 0, 5000),
            steps: asInt(action.steps ?? 12, 'steps', 1, 100),
        };
    }
    else if (kind === 'scroll') {
        rejectExtra(action, ['type', 'x', 'y', 'dx', 'dy', 'unit']);
        const unit = action.unit ?? 'line';
        if (!['line', 'pixel'].includes(unit))
            throw new GuiError('SCHEMA_UNSUPPORTED', 'scroll.unit must be line or pixel');
        normalized = {
            type: 'scroll', x: asInt(action.x, 'x'), y: asInt(action.y, 'y'),
            dx: asInt(action.dx ?? 0, 'dx', -10000, 10000),
            dy: asInt(action.dy ?? 0, 'dy', -10000, 10000), unit,
        };
    }
    else if (kind === 'type') {
        rejectExtra(action, ['type', 'text', 'interval_ms']);
        if (typeof action.text !== 'string' || action.text.length === 0)
            throw new GuiError('SCHEMA_UNSUPPORTED', 'text must be a non-empty string');
        if (action.text.length > 500)
            throw new GuiError('SCHEMA_UNSUPPORTED', 'M2 type is limited to 500 characters');
        if ([...action.text].some((character) => character.codePointAt(0) >= 127)) {
            throw new GuiError('ACTION_UNAVAILABLE', 'M2 type accepts ASCII only; use paste for CJK/Unicode text');
        }
        normalized = { type: 'type', text: action.text, interval_ms: asInt(action.interval_ms ?? 40, 'interval_ms', 0, 1000) };
    }
    else if (kind === 'paste') {
        rejectExtra(action, ['type', 'text']);
        if (typeof action.text !== 'string' || action.text.length === 0)
            throw new GuiError('SCHEMA_UNSUPPORTED', 'text must be a non-empty string');
        if (action.text.length > 10000)
            throw new GuiError('SCHEMA_UNSUPPORTED', 'M2 paste is limited to 10000 characters');
        normalized = { type: 'paste', text: action.text };
    }
    else if (kind === 'key') {
        rejectExtra(action, ['type', 'mods', 'key']);
        if (typeof action.key !== 'string' || action.key.length === 0)
            throw new GuiError('SCHEMA_UNSUPPORTED', 'key must be a non-empty string');
        const mods = action.mods ?? [];
        if (!Array.isArray(mods) || mods.some((mod) => typeof mod !== 'string')) {
            throw new GuiError('SCHEMA_UNSUPPORTED', 'mods must be a string array');
        }
        const normalizedMods = [...new Set(mods.map((mod) => mod.toLowerCase()))].sort();
        if (normalizedMods.some((mod) => !['ctrl', 'shift', 'alt', 'super'].includes(mod))) {
            throw new GuiError('SCHEMA_UNSUPPORTED', 'unsupported key modifier');
        }
        normalized = { type: 'key', mods: normalizedMods, key: action.key };
    }
    else {
        throw new GuiError('ACTION_UNAVAILABLE', `action ${kind} is unavailable`);
    }
    if ((kind === 'move' || kind === 'click') && 'ref' in action) {
        if (typeof action.ref !== 'string' || action.ref.length === 0)
            throw new GuiError('SCHEMA_UNSUPPORTED', 'ref must be a non-empty string');
        normalized.ref = action.ref;
        if ('ref_view_id' in action) {
            if (typeof action.ref_view_id !== 'string' || action.ref_view_id.length === 0)
                throw new GuiError('SCHEMA_UNSUPPORTED', 'ref_view_id must be a non-empty string');
            normalized.ref_view_id = action.ref_view_id;
        }
        if ('ref_bbox' in action) {
            const bbox = action.ref_bbox;
            if (!Array.isArray(bbox) || bbox.length !== 4 || bbox.some((value) => typeof value !== 'number' || !Number.isInteger(value))) {
                throw new GuiError('SCHEMA_UNSUPPORTED', 'ref_bbox must be four integers');
            }
            normalized.ref_bbox = bbox;
        }
    }
    if (kind === 'move' || kind === 'click' || kind === 'scroll') {
        if (!(normalized.x >= 0 && normalized.x < width && normalized.y >= 0 && normalized.y < height)) {
            throw new GuiError('TRANSFORM_MISMATCH', 'action coordinate is outside screen_px bounds', {
                x: normalized.x, y: normalized.y, width, height,
            });
        }
    }
    if (kind === 'drag') {
        for (const p of [normalized.from, normalized.to]) {
            if (!(p.x >= 0 && p.x < width && p.y >= 0 && p.y < height)) {
                throw new GuiError('TRANSFORM_MISMATCH', 'drag coordinate is outside screen_px bounds', { point: p, width, height });
            }
        }
    }
    return normalized;
}
function asciiJson(value) {
    // Python's json.dumps defaults to ensure_ascii=True; the sidecar hash must
    // remain byte-identical for CJK/Unicode paste actions.
    return JSON.stringify(value).replace(/[\u0080-\uffff]/g, character => '\\u' + character.charCodeAt(0).toString(16).padStart(4, '0'));
}
function stableStringify(value) {
    if (value === null || typeof value !== 'object') {
        return typeof value === 'string' ? asciiJson(value) : JSON.stringify(value);
    }
    if (Array.isArray(value))
        return '[' + value.map(stableStringify).join(',') + ']';
    return '{' + Object.keys(value).sort().map(key => asciiJson(key) + ':' + stableStringify(value[key])).join(',') + '}';
}
export function hostActionHash(action) {
    return 'sha256:' + createHash('sha256').update(stableStringify(action), 'utf8').digest('hex');
}
export function hostChannelsFor(action) {
    const kind = action?.type;
    if (kind === 'move' || kind === 'click' || kind === 'drag' || kind === 'scroll')
        return ['pointer'];
    if (kind === 'type' || kind === 'key')
        return ['keyboard'];
    if (kind === 'paste')
        return ['keyboard', 'clipboard'];
    throw new GuiError('SCHEMA_UNSUPPORTED', `no channel mapping for action ${String(kind)}`);
}
//# sourceMappingURL=action-normalize.js.map