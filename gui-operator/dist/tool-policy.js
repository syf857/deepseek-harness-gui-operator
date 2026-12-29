import { GuiError } from './errors.js';
import { GRAPHIC_M5_RULES, GRAPHIC_PERSONA_PREFIX, GRAPHIC_RULES, GRAPHIC_TIPS } from './prompt-section.js';
import { createGuiTools } from './tool-adapter.js';
const GUI_TOOL_NAMES = new Set(['gui_observe', 'gui_act']);
export function installGraphicAgent(agent, service) {
    const agentCtx = agent.ctx;
    if (agentCtx?.tools === undefined || agentCtx?.systemPrompt === undefined) {
        throw new GuiError('POLICY_DENIED', 'graphic agent context lacks tools or systemPrompt service');
    }
    // Register the GUI tools in the agent scope.  These registrations are exempt
    // from this scope's restriction, while inherited global tools are removed.
    for (const definition of createGuiTools(service)) {
        agentCtx.tools.register(definition);
    }
    agentCtx.tools.restrict({ allow: [] });
    agentCtx.tools.guard((execution) => {
        if (!GUI_TOOL_NAMES.has(execution?.name)) {
            return {
                reason: `POLICY_DENIED: tool ${String(execution?.name)} is not available in graphic mode`,
                info: { name: 'GuiOperatorError', code: 'POLICY_DENIED' },
            };
        }
        return undefined;
    });
    // Preserve structured error codes through the host tool pipeline.
    agentCtx.on('tools/post-execute', async (execution, result, next) => {
        if (!GUI_TOOL_NAMES.has(execution?.name) || result?.isError !== true)
            return next();
        const message = String(result?.error?.message ?? '');
        const match = /^([A-Z][A-Z0-9_]+):/.exec(message);
        if (match === null)
            return next();
        return {
            kind: 'block',
            feedback: Array.isArray(result.content) && result.content.length > 0
                ? result.content
                : [{ type: 'text', text: message }],
            info: { name: 'GuiOperatorError', code: match[1] },
        };
    });
    // Shadow the working-directory runtime-context provider in this agent's
    // scope with an empty, non-required control.  refreshContext() otherwise
    // re-adds required global providers even after assembly filtering, which
    // would leak the host working directory into the model request.  The service
    // itself stays mounted so Web/control-plane features that depend on it still
    // work; only the graphic agent's prompt view is suppressed.
    agentCtx.systemPrompt.context({
        name: 'working-directory:current',
        order: 100,
        required: false,
        interpolate: false,
        text: '',
    });
    // The service's persona replaces the deployment persona only for this
    // agent's scope.  The rules section is static and never contains screen facts.
    agentCtx.systemPrompt.section({
        name: 'deployment:persona-prefix',
        order: 0,
        interpolate: false,
        text: GRAPHIC_PERSONA_PREFIX,
    });
    agentCtx.systemPrompt.section({
        name: 'graphic-operator:rules',
        order: 3000,
        interpolate: false,
        text: service.config?.m5Enabled === true ? GRAPHIC_RULES + GRAPHIC_M5_RULES : GRAPHIC_RULES,
    });
    const tipsVersion = String(service.config?.tipsVersion ?? 'v1');
    if (tipsVersion !== 'off' && GRAPHIC_TIPS[tipsVersion] !== undefined && GRAPHIC_TIPS[tipsVersion].length > 0) {
        agentCtx.systemPrompt.section({
            name: 'graphic-operator:tips',
            order: 3001,
            interpolate: false,
            text: GRAPHIC_TIPS[tipsVersion],
        });
    }
}
//# sourceMappingURL=tool-policy.js.map