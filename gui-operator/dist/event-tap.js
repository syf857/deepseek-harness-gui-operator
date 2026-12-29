/**
 * M3 controlled event tap. It observes DSH session events for provider usage
 * and forwards only typed control/usage facts to the Host ledger and sidecar
 * EventBus. It never derives environment semantics or injects free text.
 */
export function installEventTap(ctx, service) {
    return ctx.on('session/event', (session, event) => {
        const sessionId = session?.id;
        if (sessionId === undefined || !service.isGraphicSession(sessionId))
            return;
        if (event?.type === 'assistant/message') {
            void service.recordUsage(String(sessionId), event).then(() => {
                return service.publishControlEvent(String(sessionId), {
                    kind: 'usage.recorded',
                    source_class: 'CONTROL',
                    priority: 'normal',
                    payload: {
                        has_usage: event?.data?.usage !== undefined,
                        usage: event?.data?.usage ?? null,
                        provider: event?.data?.message?.source?.provider ?? null,
                        model: event?.data?.message?.source?.model ?? null,
                    },
                });
            }).catch(() => undefined);
        }
    });
}
//# sourceMappingURL=event-tap.js.map