export class GuiError extends Error {
    code;
    reason;
    data;
    constructor(code, reason, data = {}) {
        super(`${code}: ${reason}`);
        this.name = 'GuiOperatorError';
        this.code = code;
        this.reason = reason;
        this.data = data;
    }
}
//# sourceMappingURL=errors.js.map