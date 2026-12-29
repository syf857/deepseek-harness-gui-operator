export function installRouteGuard(ctx, service) {
    return ctx.on('agent/pre-step', async (payload, next) => {
        const agent = payload?.agent;
        if (!service.isGraphicAgent(agent))
            return next();
        const selection = payload?.modelSelection;
        const sessionId = String(agent?.session?.id);
        const grant = service.currentTaskGrant(sessionId);
        if (!service.fullAccessFor(agent) && grant?.step_budget !== undefined && service.modelStepCount(sessionId) >= grant.step_budget) {
            service.audit('step.budget_exceeded', {
                session_id: sessionId,
                task_id: grant.task_id,
                model_steps: service.modelStepCount(sessionId),
                step_budget: grant.step_budget,
            });
            return { kind: 'reject' };
        }
        try {
            await service.resolveRoute(agent, payload?.signal, {
                provider: selection?.provider,
                model: selection?.model,
            });
        }
        catch (error) {
            service.audit('step.blocked', {
                session_id: String(agent?.session?.id),
                reason: String(error?.message ?? error),
                turn: payload?.turn,
                step: payload?.step,
            });
            // No model request may be sent on a text-only route.  Reject the step
            // before assembly/request admission.
            return { kind: 'reject' };
        }
        return next();
    });
}
export function installLlmAudit(ctx, service) {
    return ctx.on('llm/stream', (options, next) => {
        const inspection = service.inspectRequest(options);
        const hasEnvironmentContent = inspection.record.has_environment_content === true;
        if (!service.isGraphicSession(options?.sessionId) && !hasEnvironmentContent)
            return next();
        const graphicSession = service.isGraphicSession(options?.sessionId);
        if (graphicSession && options?.purpose === undefined) {
            const sessionId = String(options.sessionId);
            service.noteModelStep(sessionId);
            service.audit('context.model_step', {
                session_id: sessionId,
                step: service.modelStepCount(sessionId),
                policy: service.contextPolicy(sessionId),
            });
        }
        service.audit('llm.request', inspection.record);
        if (inspection.blocked) {
            // The assembled request is immutable here.  Fail closed at the provider
            // boundary rather than allowing a placeholder image, a non-GUI tool, or
            // a non-screen environment context to leave the host.
            throw new Error(`POLICY_DENIED: ${inspection.reason}`);
        }
        return next();
    });
}
//# sourceMappingURL=exposure-tap.js.map