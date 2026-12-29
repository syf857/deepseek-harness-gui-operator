import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import readline from 'node:readline';
import { GuiError } from './errors.js';
export class SidecarClient {
    config;
    token;
    child = null;
    reader = null;
    pending = new Map();
    nextId = 1;
    closed = false;
    stderrTail = [];
    constructor(config) {
        this.config = config;
        this.token = randomBytes(32).toString('hex');
    }
    get running() {
        return this.child !== null && this.child.exitCode === null;
    }
    childEnv() {
        // The sidecar needs display/locale/runtime basics only.  Do not pass DSH
        // provider secrets or unrelated host credentials into the input sidecar.
        const env = { PYTHONUNBUFFERED: '1' };
        for (const name of ['PATH', 'HOME', 'USER', 'LANG', 'LC_ALL', 'LC_CTYPE', 'XAUTHORITY', 'TMPDIR', 'TZ', 'SYSTEMROOT']) {
            const value = process.env[name];
            if (value !== undefined)
                env[name] = value;
        }
        return {
            ...env,
            GUI_OPERATOR_TOKEN: this.token,
            GUI_OPERATOR_TARGET_ID: this.config.targetId,
            GUI_OPERATOR_DISPLAY: this.config.display,
            GUI_OPERATOR_WIDTH: String(this.config.width),
            GUI_OPERATOR_HEIGHT: String(this.config.height),
            GUI_OPERATOR_DATA_DIR: this.config.dataDir,
            GUI_OPERATOR_LEASE_TTL_S: String(this.config.leaseTtlS),
            GUI_OPERATOR_OBSERVATION_TTL_S: String(this.config.observationTtlS),
            GUI_OPERATOR_CONTROLLER_HEARTBEAT_TTL_S: String(this.config.controllerHeartbeatTtlS),
            GUI_OPERATOR_CLICK_PRE_MS: String(this.config.clickPreMs),
            GUI_OPERATOR_CLICK_POST_MS: String(this.config.clickPostMs),
            GUI_OPERATOR_PERCEPTION_PROFILE: this.config.perceptionProfile,
            ...(process.env.GUI_OPERATOR_SCAFFOLD_GRID_STEP === undefined ? {} : { GUI_OPERATOR_SCAFFOLD_GRID_STEP: process.env.GUI_OPERATOR_SCAFFOLD_GRID_STEP }),
            ...(process.env.GUI_OPERATOR_SCAFFOLD_LABELS === undefined ? {} : { GUI_OPERATOR_SCAFFOLD_LABELS: process.env.GUI_OPERATOR_SCAFFOLD_LABELS }),
            ...(process.env.GUI_OPERATOR_SCAFFOLD_PREV_ACTION === undefined ? {} : { GUI_OPERATOR_SCAFFOLD_PREV_ACTION: process.env.GUI_OPERATOR_SCAFFOLD_PREV_ACTION }),
            ...(process.env.GUI_OPERATOR_SCAFFOLD_SOM_BOXES === undefined ? {} : { GUI_OPERATOR_SCAFFOLD_SOM_BOXES: process.env.GUI_OPERATOR_SCAFFOLD_SOM_BOXES }),
            ...(process.env.GUI_OPERATOR_FRAMEHUB_DUPLICATE === undefined ? {} : { GUI_OPERATOR_FRAMEHUB_DUPLICATE: process.env.GUI_OPERATOR_FRAMEHUB_DUPLICATE }),
            ...(process.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR === undefined ? {} : { GUI_OPERATOR_HUMAN_INPUT_MONITOR: process.env.GUI_OPERATOR_HUMAN_INPUT_MONITOR }),
            GUI_OPERATOR_OCR_MAX_ITEMS: String(this.config.ocrMaxItems),
            GUI_OPERATOR_OCR_MIN_CONFIDENCE: String(this.config.ocrMinConfidence),
            GUI_OPERATOR_STABLE_FRAMES: String(this.config.stableFrames),
            GUI_OPERATOR_STABLE_TIMEOUT_MS: String(this.config.stableTimeoutMs),
            GUI_OPERATOR_STABLE_DIFF_THRESHOLD: String(this.config.stableDiffThreshold),
            GUI_OPERATOR_REQUIRE_STABLE_BEFORE_INPUT: this.config.requireStableBeforeInput ? '1' : '0',
            GUI_OPERATOR_AUDIO_ENABLED: this.config.audioEnabled ? '1' : '0',
            GUI_OPERATOR_MICROPHONE_ENABLED: this.config.microphoneEnabled ? '1' : '0',
            ...(this.config.audioFixture === null ? {} : { GUI_OPERATOR_AUDIO_FIXTURE: this.config.audioFixture }),
            ...(this.config.asrFixture === null ? {} : { GUI_OPERATOR_ASR_FIXTURE: this.config.asrFixture }),
            ...(process.env.GUI_OPERATOR_AUDIO_INPUT === undefined ? {} : { GUI_OPERATOR_AUDIO_INPUT: process.env.GUI_OPERATOR_AUDIO_INPUT }),
            ...(process.env.GUI_OPERATOR_AUDIO_CAPTURE_SECONDS === undefined ? {} : { GUI_OPERATOR_AUDIO_CAPTURE_SECONDS: process.env.GUI_OPERATOR_AUDIO_CAPTURE_SECONDS }),
            ...(process.env.GUI_OPERATOR_AUDIO_DEVICE === undefined ? {} : { GUI_OPERATOR_AUDIO_DEVICE: process.env.GUI_OPERATOR_AUDIO_DEVICE }),
            ...(process.env.GUI_OPERATOR_ASR_ENGINE === undefined ? {} : { GUI_OPERATOR_ASR_ENGINE: process.env.GUI_OPERATOR_ASR_ENGINE }),
            ...(process.env.GUI_OPERATOR_ASR_MODEL === undefined ? {} : { GUI_OPERATOR_ASR_MODEL: process.env.GUI_OPERATOR_ASR_MODEL }),
            ...(process.env.GUI_OPERATOR_ASR_DEVICE === undefined ? {} : { GUI_OPERATOR_ASR_DEVICE: process.env.GUI_OPERATOR_ASR_DEVICE }),
            ...(process.env.GUI_OPERATOR_ASR_COMPUTE_TYPE === undefined ? {} : { GUI_OPERATOR_ASR_COMPUTE_TYPE: process.env.GUI_OPERATOR_ASR_COMPUTE_TYPE }),
            ...(process.env.GUI_OPERATOR_ASR_LOW_CONFIDENCE === undefined ? {} : { GUI_OPERATOR_ASR_LOW_CONFIDENCE: process.env.GUI_OPERATOR_ASR_LOW_CONFIDENCE }),
            ...(process.env.SSL_CERT_FILE === undefined ? {} : { SSL_CERT_FILE: process.env.SSL_CERT_FILE }),
            GUI_OPERATOR_VIDEO_ENABLED: this.config.videoEnabled ? '1' : '0',
            GUI_OPERATOR_VIDEO_MAX_FRAMES: String(this.config.videoMaxFrames),
            GUI_OPERATOR_VIDEO_INTERVAL_MS: String(this.config.videoIntervalMs),
        };
    }
    start() {
        if (this.running || this.closed)
            return;
        if (!this.config.display) {
            throw new GuiError('POLICY_DENIED', 'GUI_OPERATOR_DISPLAY or DISPLAY is required');
        }
        const child = spawn(this.config.sidecarCommand, this.config.sidecarArgs, {
            cwd: this.config.sidecarCwd,
            env: this.childEnv(),
            stdio: ['pipe', 'pipe', 'pipe'],
            shell: false,
        });
        this.child = child;
        this.stderrTail.length = 0;
        this.reader = readline.createInterface({ input: child.stdout });
        this.reader.on('line', line => this.onLine(line));
        child.stderr.on('data', chunk => {
            const text = String(chunk);
            for (const line of text.split(/\r?\n/)) {
                if (!line)
                    continue;
                this.stderrTail.push(line);
                if (this.stderrTail.length > 30)
                    this.stderrTail.shift();
            }
        });
        child.on('error', error => this.onExit(-1, error.message));
        child.on('exit', (code, signal) => this.onExit(code ?? -1, `exit code ${code ?? -1} signal ${signal ?? 'none'}`));
    }
    onExit(code, reason) {
        this.child = null;
        this.reader?.close();
        this.reader = null;
        const pending = [...this.pending.values()];
        this.pending.clear();
        for (const entry of pending) {
            clearTimeout(entry.timer);
            const code = entry.method.startsWith('act.') ? 'OUTCOME_UNKNOWN' : 'SENSOR_UNAVAILABLE';
            entry.reject(new GuiError(code, `sidecar exited: ${reason} (code=${code})${this.stderrTail.length > 0 ? ': ' + this.stderrTail.slice(-3).join(' | ') : ''}`, {
                tail: this.stderrTail.slice(-10),
            }));
        }
    }
    onLine(line) {
        let message;
        try {
            message = JSON.parse(line);
        }
        catch {
            this.stderrTail.push(`invalid sidecar response line: ${line.slice(0, 200)}`);
            if (this.stderrTail.length > 30)
                this.stderrTail.shift();
            return;
        }
        if (typeof message.id !== 'number')
            return;
        const pending = this.pending.get(message.id);
        if (pending === undefined)
            return;
        this.pending.delete(message.id);
        clearTimeout(pending.timer);
        if (message.error !== undefined) {
            const data = message.error.data ?? {};
            pending.reject(new GuiError(data.code ?? 'OUTCOME_UNKNOWN', data.reason ?? message.error.message, { retryable: data.retryable ?? false, ...(data.details ?? {}) }));
            return;
        }
        pending.resolve(message.result);
    }
    call(method, params = {}) {
        if (this.closed) {
            return Promise.reject(new GuiError('OUTCOME_UNKNOWN', 'sidecar client is disposed'));
        }
        this.start();
        const child = this.child;
        if (child === null) {
            return Promise.reject(new GuiError('OUTCOME_UNKNOWN', 'sidecar failed to start'));
        }
        const id = this.nextId++;
        return new Promise((resolve, reject) => {
            const timeout = setTimeout(() => {
                if (!this.pending.has(id))
                    return;
                this.pending.delete(id);
                const code = method.startsWith('act.') ? 'OUTCOME_UNKNOWN' : 'SENSOR_UNAVAILABLE';
                reject(new GuiError(code, `sidecar request timed out: ${method}`, { method }));
            }, this.config.sidecarRequestTimeoutMs);
            this.pending.set(id, {
                method,
                resolve: value => resolve(value),
                reject,
                timer: timeout,
            });
            const envelope = JSON.stringify({
                jsonrpc: '2.0',
                protocol: 'gui.rpc/v0',
                id,
                method,
                params,
                auth: this.token,
            });
            child.stdin.write(envelope + '\n', error => {
                if (error === null || error === undefined)
                    return;
                const pending = this.pending.get(id);
                if (pending !== undefined) {
                    this.pending.delete(id);
                    clearTimeout(pending.timer);
                    pending.reject(new GuiError('OUTCOME_UNKNOWN', `cannot write sidecar request: ${error.message}`));
                }
            });
        });
    }
    async close() {
        if (this.closed)
            return;
        this.closed = true;
        const child = this.child;
        if (child === null || child.exitCode !== null) {
            this.child = null;
            return;
        }
        await new Promise(resolve => {
            let settled = false;
            const done = () => {
                if (settled)
                    return;
                settled = true;
                resolve();
            };
            child.once('exit', done);
            try {
                child.stdin.end();
                child.kill('SIGTERM');
            }
            catch {
                done();
            }
            setTimeout(() => {
                try {
                    if (child.exitCode === null)
                        child.kill('SIGKILL');
                }
                catch {
                    // ignore
                }
                done();
            }, 2000).unref();
        });
        this.onExit(child.exitCode ?? -1, 'closed');
    }
}
//# sourceMappingURL=sidecar-client.js.map