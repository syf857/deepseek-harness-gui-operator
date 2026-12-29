import { createHash, randomUUID } from 'node:crypto';
/**
 * Provider/transport tap for the M1 actual-exposure proof.
 *
 * It wraps the process fetch used by the DeepSeek adapter, records an exposure
 * intent before the POST, removes provider-inserted normalized-copy paths from
 * image handles, records provider HTTP acceptance, and records uploaded image
 * bytes (Files API) or inline image bytes. It does not modify the model's
 * semantic request content.
 */
const HANDLE_RE = /Image (?:"((?:[^"\\]|\\.)*)" \((sha256:[a-f0-9]{64})\)|(sha256:[a-f0-9]{64})); request preview (\d+)x(\d+)px\./g;
const NORMALIZED_PATH_RE = / Normalized copy \(read-only; may be resized or re-encoded\): "(?:[^"\\]|\\.)*" \([^)]*\)\. Source dimensions, format, and byte size may differ\. Copy to a writable path ending in \.[A-Za-z0-9]+ before editing\./g;
const SHA_RE = /sha256:[a-f0-9]{64}/g;
function sha256(data) {
    return 'sha256:' + createHash('sha256').update(data).digest('hex');
}
function asBuffer(value) {
    if (typeof value === 'string')
        return Buffer.from(value, 'base64');
    if (value instanceof Uint8Array)
        return Buffer.from(value);
    return undefined;
}
function imageDimensions(bytes, mediaType) {
    const b = Buffer.from(bytes);
    if (b.length >= 24 && b[0] === 0x89 && b.toString('ascii', 1, 4) === 'PNG') {
        return { width: b.readUInt32BE(16), height: b.readUInt32BE(20) };
    }
    if (b.length >= 10 && b.toString('ascii', 0, 3) === 'GIF') {
        return { width: b.readUInt16LE(6), height: b.readUInt16LE(8) };
    }
    if (b.length >= 4 && b[0] === 0xff && b[1] === 0xd8) {
        let offset = 2;
        while (offset + 9 < b.length) {
            if (b[offset] !== 0xff) {
                offset += 1;
                continue;
            }
            const marker = b[offset + 1];
            if (marker === 0xd8 || marker === 0xd9) {
                offset += 2;
                continue;
            }
            if (offset + 4 > b.length)
                break;
            const length = b.readUInt16BE(offset + 2);
            if (marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc) {
                return { width: b.readUInt16BE(offset + 7), height: b.readUInt16BE(offset + 5) };
            }
            offset += 2 + length;
        }
        return null;
    }
    if (b.length >= 30 && b.toString('ascii', 0, 4) === 'RIFF' && b.toString('ascii', 8, 12) === 'WEBP') {
        const kind = b.toString('ascii', 12, 16);
        if (kind === 'VP8X') {
            const width = 1 + (b[24] | (b[25] << 8) | (b[26] << 16));
            const height = 1 + (b[27] | (b[28] << 8) | (b[29] << 16));
            return { width, height };
        }
        if (kind === 'VP8 ' && b.length >= 30) {
            return { width: b.readUInt16LE(26) & 0x3fff, height: b.readUInt16LE(28) & 0x3fff };
        }
        if (kind === 'VP8L' && b.length >= 25) {
            const bits = b.readUInt32LE(21);
            return { width: 1 + (bits & 0x3fff), height: 1 + ((bits >> 14) & 0x3fff) };
        }
    }
    void mediaType;
    return null;
}
function parseHandles(text) {
    const result = [];
    HANDLE_RE.lastIndex = 0;
    let match;
    while ((match = HANDLE_RE.exec(text)) !== null) {
        let name;
        if (match[1] !== undefined) {
            try {
                name = JSON.parse(`"${match[1]}"`);
            }
            catch {
                name = match[1];
            }
        }
        const id = match[2] ?? match[3];
        if (id === undefined)
            continue;
        result.push({
            id,
            name,
            previewWidth: Number(match[4]),
            previewHeight: Number(match[5]),
            rawText: match[0],
        });
    }
    return result;
}
function headerValue(init, name) {
    if (init?.headers === undefined)
        return undefined;
    try {
        return new Headers(init.headers).get(name) ?? undefined;
    }
    catch {
        return undefined;
    }
}
function urlInfo(input) {
    try {
        if (typeof input === 'string') {
            const url = new URL(input);
            return { pathname: url.pathname, url: url.toString() };
        }
        if (input instanceof URL)
            return { pathname: input.pathname, url: input.toString() };
        return { pathname: new URL(input.url).pathname, url: input.url };
    }
    catch {
        return null;
    }
}
function isGraphicMetadata(text) {
    return text.includes('"schema_version":"gui.observation/v0"')
        && text.includes('"producer":"dsh-gui-operator/m1"');
}
function metadataSlot(text) {
    if (!isGraphicMetadata(text))
        return null;
    const match = /"environment_slots":\[([^\]]*)\]/.exec(text);
    return { ocr: match !== null && match[1].includes('"ocr"') };
}
function envFallbackName(name) {
    return name !== undefined && (name.startsWith('gui-obs_') || name.startsWith('gui-'));
}
function buildRedactedText(text, service) {
    let changed = 0;
    const envHandles = [];
    const offloaded = [];
    const metadata = metadataSlot(text);
    const metadataOcr = metadata !== null && metadata.ocr ? 1 : 0;
    const metadataCount = metadata === null ? 0 : 1;
    for (const handle of parseHandles(text)) {
        const env = service.environmentAttachment?.(handle.id, handle.name);
        if (env === undefined && !envFallbackName(handle.name))
            continue;
        envHandles.push(handle);
    }
    if (text.includes('image omitted to fit request image limits')) {
        SHA_RE.lastIndex = 0;
        let match;
        const seen = new Set();
        while ((match = SHA_RE.exec(text)) !== null) {
            const id = match[0];
            if (seen.has(id))
                continue;
            const env = service.environmentAttachment?.(id);
            if (env !== undefined) {
                seen.add(id);
                offloaded.push({ id, name: env.name, previewWidth: 0, previewHeight: 0, rawText: match[0] });
            }
        }
    }
    let redacted = text.replace(NORMALIZED_PATH_RE, (match, offset) => {
        changed += 1;
        const prefix = text.slice(0, offset);
        if (prefix.includes('image omitted to fit request image limits'))
            return '';
        return ' It may be resized or re-encoded; source dimensions, format, and byte size may differ.';
    });
    if (changed === 0)
        redacted = text;
    return { text: redacted, changed, envHandles, offloaded, metadataOcr, metadataCount };
}
function scanBody(body, service) {
    const images = [];
    const handles = [];
    const offloaded = [];
    let pathChanges = 0;
    let metadataCount = 0;
    let metadataOcr = 0;
    let messagesWithPath = 0;
    const walk = (value) => {
        if (Array.isArray(value)) {
            let pending = null;
            for (const item of value) {
                if (item !== null && typeof item === 'object' && item.type === 'text' && typeof item.text === 'string') {
                    const redacted = buildRedactedText(item.text, service);
                    if (redacted.changed > 0) {
                        item.text = redacted.text;
                        pathChanges += redacted.changed;
                        messagesWithPath += 1;
                    }
                    for (const handle of redacted.envHandles) {
                        const provenance = service.environmentAttachment?.(handle.id, handle.name);
                        pending = { handle, provenance, handleTextAfter: item.text };
                        handles.push(handle);
                    }
                    offloaded.push(...redacted.offloaded);
                    metadataCount += redacted.metadataCount;
                    metadataOcr += redacted.metadataOcr;
                    continue;
                }
                if (item !== null && typeof item === 'object' && item.type === 'image') {
                    if (pending !== null) {
                        const textSha = sha256(pending.handleTextAfter);
                        images.push({
                            sourceType: String(item.source?.type ?? 'unknown'),
                            source: item.source,
                            handle: pending.handle,
                            provenance: pending.provenance,
                            handleTextAfter: pending.handleTextAfter,
                            handleTextSha: textSha,
                            block: item,
                        });
                        pending = null;
                    }
                    continue;
                }
                if (item !== null && typeof item === 'object')
                    walk(item);
                else if (Array.isArray(item))
                    walk(item);
            }
            return;
        }
        if (value !== null && typeof value === 'object') {
            for (const key of Object.keys(value)) {
                const child = value[key];
                if (typeof child === 'string') {
                    // Only content blocks/strings are expected to carry image handles;
                    // still scan tool-result text for environment metadata markers.
                    const metadata = metadataSlot(child);
                    if (metadata !== null) {
                        metadataCount += 1;
                        if (metadata.ocr)
                            metadataOcr += 1;
                    }
                }
                else if (child !== null && typeof child === 'object') {
                    walk(child);
                }
            }
        }
    };
    walk(body);
    return { handles, images, offloaded, pathChanges, metadataCount, metadataOcr, messagesWithPath };
}
/**
 * Project-level tool-result retention. Older tool results are replaced with a
 * stable marker while the durable DSH session keeps the complete result. The
 * tool_use_id/is_error pair is retained so the provider message remains valid.
 */
function pruneToolResults(body, keep) {
    const blocks = [];
    for (const message of Array.isArray(body?.messages) ? body.messages : []) {
        if (!Array.isArray(message?.content))
            continue;
        for (const block of message.content) {
            if (block !== null && typeof block === 'object' && block.type === 'tool_result') {
                blocks.push({ block, id: String(block.tool_use_id ?? 'unknown') });
            }
        }
    }
    if (blocks.length <= keep)
        return { count: 0, ids: [], markers: [] };
    const prune = blocks.slice(0, blocks.length - keep);
    const markers = [];
    for (const item of prune) {
        const marker = `[M2 project tool_result_window=${keep} pruned tool result; tool_use_id=${item.id}; full result remains in the durable DSH session and evidence ledger; use the context checkpoint and evidence references rather than assuming the omitted content]`;
        item.block.content = [{ type: 'text', text: marker }];
        markers.push(marker);
    }
    return { count: prune.length, ids: prune.map(item => item.id), markers };
}
/**
 * Project-level image window. It applies only to environment images, leaving
 * user-provided task images untouched. The model always receives the two most
 * recent main views; older environment images become explicit text markers.
 */
function applyImageWindow(scan, keep) {
    const env = scan.images.filter((image) => image.provenance !== undefined && image.provenance !== null);
    if (env.length <= keep)
        return { images: scan.images, omitted: [] };
    const omitted = env.slice(0, env.length - keep);
    const omittedBlocks = new Set(omitted.map((image) => image.block));
    for (const image of omitted) {
        if (image.block === undefined || image.block === null)
            continue;
        const provenance = image.provenance;
        image.block.type = 'text';
        image.block.text = `[M2 project history_images=${keep} omitted environment image; attachment=${image.handle.id}; name=${image.handle.name ?? provenance?.name ?? 'unknown'}; this omission is permanent for this request; original evidence remains in the sidecar ledger]`;
        delete image.block.source;
    }
    return { images: scan.images.filter((image) => !omittedBlocks.has(image.block)), omitted };
}
function findGraphicId(sessionId, service) {
    return sessionId !== undefined && service.isGraphicSession?.(sessionId) === true;
}
export function createTransportTap(options) {
    const { baseFetch, service, provider } = options;
    const fileUploads = new Map();
    const wrapped = async (input, init) => {
        const info = urlInfo(input);
        const method = (init?.method ?? (typeof input === 'object' && 'method' in input ? input.method : 'GET')).toUpperCase();
        if (info === null || method !== 'POST')
            return baseFetch(input, init);
        if (info.pathname.endsWith('/files')) {
            let upload = null;
            if (init?.body instanceof FormData) {
                const file = init.body.get('file');
                if (file !== null && typeof file === 'object' && typeof file.arrayBuffer === 'function') {
                    const bytes = Buffer.from(await file.arrayBuffer());
                    const dimensions = imageDimensions(bytes, file.type);
                    upload = {
                        hash: sha256(bytes),
                        bytes: bytes.byteLength,
                        width: dimensions?.width ?? null,
                        height: dimensions?.height ?? null,
                        mediaType: file.type || 'application/octet-stream',
                        filename: file.name,
                    };
                }
            }
            const response = await baseFetch(input, init);
            if (response.ok && upload !== null) {
                try {
                    const json = await response.clone().json();
                    const fileId = typeof json?.id === 'string' ? json.id : undefined;
                    if (fileId !== undefined) {
                        const record = { file_id: fileId, ...upload, provider };
                        fileUploads.set(fileId, record);
                        service.recordExposure?.({
                            schema_version: 'gui.exposure/v0',
                            event_id: randomUUID(),
                            request_id: `file_${fileId}`,
                            kind: 'file_upload',
                            ts: new Date().toISOString(),
                            ...record,
                            provider_bytes: Number.isSafeInteger(json?.bytes) ? json.bytes : upload.bytes,
                        });
                    }
                }
                catch {
                    // The upload itself succeeded; absence of a parsed file id is reported
                    // through the later message-side image verification.
                }
            }
            return response;
        }
        if (!info.pathname.endsWith('/messages'))
            return baseFetch(input, init);
        let originalBodyText;
        if (typeof init?.body === 'string')
            originalBodyText = init.body;
        else if (typeof input === 'object' && 'text' in input && typeof input.text === 'function') {
            try {
                originalBodyText = await input.clone().text();
            }
            catch {
                originalBodyText = undefined;
            }
        }
        if (originalBodyText === undefined)
            return baseFetch(input, init);
        let body;
        try {
            body = JSON.parse(originalBodyText);
        }
        catch {
            return baseFetch(input, init);
        }
        const sessionId = headerValue(init, 'x-deepseek-harness-session-id');
        const compact = headerValue(init, 'x-deepseek-harness-compact') === '1';
        const purpose = compact ? 'compaction' : 'unspecified';
        const graphicSession = findGraphicId(sessionId, service);
        const contextPolicy = graphicSession ? service.contextPolicy?.(sessionId) : undefined;
        let toolPruned = { count: 0, ids: [] };
        if (contextPolicy?.tool_result_window !== undefined) {
            toolPruned = pruneToolResults(body, Number(contextPolicy.tool_result_window));
        }
        let checkpoint = null;
        if (contextPolicy?.checkpoint !== undefined && contextPolicy.checkpoint !== null && !compact) {
            checkpoint = contextPolicy.checkpoint;
            const serialized = JSON.stringify(checkpoint);
            body.system = (typeof body.system === 'string' && body.system.length > 0 ? body.system + '\n\n' : '')
                + '<GUI_CONTEXT_CHECKPOINT source="AGENT_GENERATED">' + serialized + '</GUI_CONTEXT_CHECKPOINT>';
        }
        const scan = scanBody(body, service);
        const window = contextPolicy?.history_images === undefined
            ? { images: scan.images, omitted: [] }
            : applyImageWindow(scan, Number(contextPolicy.history_images));
        scan.images = window.images;
        const projectOmitted = window.omitted;
        const policyEventFields = {
            context_policy: contextPolicy ?? null,
            project_tool_result_pruned_count: toolPruned.count,
            project_tool_result_pruned_ids: toolPruned.ids,
            project_omitted_images: projectOmitted.map((image) => ({
                attachment_id: image.handle.id,
                name: image.handle.name ?? image.provenance?.name ?? null,
                provenance: image.provenance ?? null,
            })),
            project_omitted_image_count: projectOmitted.length,
            context_checkpoint: checkpoint,
            context_checkpoint_sha256: checkpoint === null ? null : sha256(JSON.stringify(checkpoint)),
        };
        const images = scan.images.map((occurrence) => {
            const provenance = occurrence.provenance;
            const upload = occurrence.sourceType === 'file' && typeof occurrence.source?.file_id === 'string'
                ? fileUploads.get(occurrence.source.file_id)
                : undefined;
            let actualHash = null;
            let actualWidth = null;
            let actualHeight = null;
            let actualMediaType = null;
            let inline = false;
            if (occurrence.sourceType === 'base64') {
                const bytes = asBuffer(occurrence.source?.data);
                if (bytes !== undefined) {
                    actualHash = sha256(bytes);
                    const dims = imageDimensions(bytes, occurrence.source?.media_type);
                    actualWidth = dims?.width ?? null;
                    actualHeight = dims?.height ?? null;
                    actualMediaType = occurrence.source?.media_type ?? null;
                    inline = true;
                }
            }
            else if (upload !== undefined) {
                actualHash = upload.hash;
                actualWidth = upload.width;
                actualHeight = upload.height;
                actualMediaType = upload.mediaType;
            }
            const expected = provenance?.preview_hash ?? null;
            const pixelsVerified = actualHash !== null && (expected === null || actualHash === expected);
            return {
                attachment_id: occurrence.handle.id,
                name: occurrence.handle.name ?? provenance?.name ?? null,
                provenance: provenance ?? null,
                source_type: occurrence.sourceType,
                file_id: occurrence.source?.file_id ?? null,
                actual_hash: actualHash,
                actual_width: actualWidth,
                actual_height: actualHeight,
                actual_media_type: actualMediaType,
                expected_preview_hash: expected,
                handle_preview: [occurrence.handle.previewWidth, occurrence.handle.previewHeight],
                handle_text_sha256: occurrence.handleTextSha,
                upload_observed: upload !== undefined,
                inline,
                pixels_verified: pixelsVerified,
                visual_purity: provenance?.visual_purity ?? null,
            };
        });
        const offloaded = scan.offloaded.map((handle) => {
            const provenance = service.environmentAttachment?.(handle.id);
            return {
                attachment_id: handle.id,
                name: handle.name ?? provenance?.name ?? null,
                provenance: provenance ?? null,
            };
        });
        const hasEnvironment = images.length > 0 || offloaded.length > 0 || scan.metadataCount > 0;
        if (!hasEnvironment) {
            if (findGraphicId(sessionId, service)) {
                service.recordExposure?.({
                    schema_version: 'gui.exposure/v0',
                    event_id: randomUUID(),
                    request_id: `excluded_${randomUUID()}`,
                    kind: 'excluded',
                    ts: new Date().toISOString(),
                    session_id: sessionId ?? null,
                    purpose,
                    provider,
                    model: body.model ?? null,
                    has_environment_content: false,
                    reason: 'no_gui_environment_content',
                });
            }
            return baseFetch(input, init);
        }
        const redactedBodyText = JSON.stringify(body);
        const normalizedPathStillPresent = NORMALIZED_PATH_RE.test(redactedBodyText);
        NORMALIZED_PATH_RE.lastIndex = 0;
        const localAttachmentPathAfter = redactedBodyText.includes('/.dsh/attachments/');
        if (normalizedPathStillPresent || localAttachmentPathAfter) {
            service.recordExposure?.({
                schema_version: 'gui.exposure/v0',
                event_id: randomUUID(),
                kind: 'path_redaction_failed',
                ts: new Date().toISOString(),
                session_id: sessionId ?? null,
                purpose,
                provider,
            });
            throw new Error('GUI_OPERATOR: provider image handle path could not be redacted before send');
        }
        const requestId = `exp_${randomUUID()}`;
        const runProfileHash = sessionId !== undefined ? service.runProfileHashForSession?.(sessionId) ?? null : null;
        const eventBase = {
            schema_version: 'gui.exposure/v0',
            event_id: randomUUID(),
            request_id: requestId,
            ts: new Date().toISOString(),
            session_id: sessionId ?? null,
            purpose,
            provider,
            model: body.model ?? null,
            compact,
            run_profile_hash: runProfileHash,
        };
        const preImages = images;
        const allPixelsVerified = preImages.length > 0 && preImages.every((image) => image.pixels_verified);
        const intent = {
            ...eventBase,
            kind: 'intent',
            body_sha256: sha256(redactedBodyText),
            original_body_sha256: sha256(originalBodyText),
            original_body_bytes: originalBodyText.length,
            redacted_body_bytes: redactedBodyText.length,
            tools: Array.isArray(body.tools) ? body.tools.map((tool) => String(tool?.name)) : [],
            visual_images: preImages,
            visual_image_count: preImages.length,
            offloaded_images: offloaded,
            environment_metadata_count: scan.metadataCount,
            ocr_metadata_count: scan.metadataOcr,
            normalized_path_fields_redacted: scan.pathChanges,
            normalized_path_present_after: normalizedPathStillPresent,
            local_attachment_path_present_after: localAttachmentPathAfter,
            all_actual_pixels_verified: allPixelsVerified,
            environment_content: true,
            ...policyEventFields,
        };
        service.recordExposure?.(intent);
        const nextInit = { ...init, body: redactedBodyText };
        let response;
        try {
            response = await baseFetch(input, nextInit);
        }
        catch (error) {
            service.recordExposure?.({
                ...eventBase,
                event_id: randomUUID(),
                kind: 'failed',
                error: String(error?.message ?? error),
                http_status: null,
            });
            throw error;
        }
        if (!response.ok) {
            service.recordExposure?.({
                ...eventBase,
                event_id: randomUUID(),
                kind: 'provider_rejected',
                http_status: response.status,
                http_ok: false,
                visual_images: preImages,
                visual_image_count: preImages.length,
                offloaded_images: offloaded,
                environment_metadata_count: scan.metadataCount,
                ocr_metadata_count: scan.metadataOcr,
                all_actual_pixels_verified: allPixelsVerified,
                ...policyEventFields,
            });
            return response;
        }
        const sent = {
            ...eventBase,
            event_id: randomUUID(),
            kind: 'sent',
            http_status: response.status,
            http_ok: true,
            visual_images: preImages,
            visual_image_count: preImages.length,
            offloaded_images: offloaded,
            environment_metadata_count: scan.metadataCount,
            ocr_metadata_count: scan.metadataOcr,
            all_actual_pixels_verified: allPixelsVerified,
            ...policyEventFields,
        };
        service.recordExposure?.(sent);
        try {
            const clone = response.clone();
            void clone.body?.getReader().read().then(result => {
                if (result.value !== undefined) {
                    service.recordExposure?.({
                        ...eventBase,
                        event_id: randomUUID(),
                        kind: 'ack',
                        http_status: response.status,
                        first_chunk_bytes: result.value.byteLength,
                    });
                }
                void result.done;
                if (!result.done)
                    void clone.body?.cancel().catch(() => undefined);
            }).catch(() => undefined);
        }
        catch {
            // SENT is already durable; ACK is best-effort.
        }
        return response;
    };
    return { fetch: wrapped, fileUploads };
}
const TAP_SYMBOL = Symbol.for('dsh.guiOperator.transportTap.v1');
export function installTransportTap(service, provider) {
    const global = globalThis;
    const existing = global[TAP_SYMBOL];
    if (existing !== undefined) {
        existing.setService(service);
        return () => {
            // Leave the shared wrapper installed for the lifetime of the process;
            // the next service generation will replace the delegate.
        };
    }
    const baseFetch = globalThis.fetch.bind(globalThis);
    const holder = { service };
    const proxy = new Proxy({}, {
        get(_target, property) {
            return (...args) => {
                const target = holder.service;
                const method = target?.[property];
                return typeof method === 'function' ? method.apply(target, args) : undefined;
            };
        },
    });
    const tap = createTransportTap({ baseFetch, service: proxy, provider });
    const wrapper = {
        fetch: tap.fetch,
        baseFetch,
        setService(next) { holder.service = next; },
    };
    global[TAP_SYMBOL] = wrapper;
    globalThis.fetch = tap.fetch;
    return () => {
        if (global[TAP_SYMBOL] !== wrapper)
            return;
        delete global[TAP_SYMBOL];
        if (globalThis.fetch === wrapper.fetch)
            globalThis.fetch = baseFetch;
    };
}
//# sourceMappingURL=transport-tap.js.map