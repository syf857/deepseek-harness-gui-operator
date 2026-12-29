export class GuiError extends Error {
  readonly code: string
  readonly reason: string
  readonly data: Record<string, unknown>

  constructor(code: string, reason: string, data: Record<string, unknown> = {}) {
    super(`${code}: ${reason}`)
    this.name = 'GuiOperatorError'
    this.code = code
    this.reason = reason
    this.data = data
  }
}
