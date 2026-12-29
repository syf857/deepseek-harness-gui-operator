import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveHostConfig } from './config.js';
import { installLlmAudit, installRouteGuard } from './exposure-tap.js';
import { installEventTap } from './event-tap.js';
import { installPromptHygiene } from './prompt-section.js';
import { GuiOperatorService } from './service.js';
import { installGraphicAgent } from './tool-policy.js';
import { installTransportTap } from './transport-tap.js';
export const name = 'gui-operator';
export function apply(ctx, config) {
    const packageRoot = path.resolve(fileURLToPath(new URL('../', import.meta.url)));
    const hostConfig = resolveHostConfig(config, packageRoot);
    const service = new GuiOperatorService(ctx, hostConfig);
    service.assertNoComputerUseProvider();
    const disposers = [];
    disposers.push(ctx.provide('guiOperator', service));
    disposers.push(installTransportTap(service, hostConfig.exposureProvider));
    const activate = async (agent) => {
        if (!service.registerAgent(agent))
            return;
        try {
            service.assertNoComputerUseProvider();
            await service.preflight();
            installGraphicAgent(agent, service);
            await service.closeForkSourceEpisode(agent);
            service.ensurePresetSelection(agent);
            service.audit('agent.policy_installed', {
                session_id: String(agent?.session?.id),
                allowed_tools: service.allowedTools(),
            });
        }
        catch (error) {
            service.audit('agent.policy_install_failed', {
                session_id: String(agent?.session?.id),
                error: String(error?.message ?? error),
            });
            ctx.logger?.warn?.('gui-operator: failed to install graphic policy: ' + String(error?.message ?? error));
            throw error;
        }
    };
    disposers.push(ctx.on('agent/created', async ({ agent }) => {
        await activate(agent);
    }));
    disposers.push(installPromptHygiene(ctx, service));
    disposers.push(installRouteGuard(ctx, service));
    disposers.push(installLlmAudit(ctx, service));
    disposers.push(installEventTap(ctx, service));
    // HMR/reload can encounter already-live agents.  Fresh sessions normally go
    // through agent/created above.
    const liveAgents = (() => {
        try {
            return ctx.get('agents')?.list?.() ?? [];
        }
        catch {
            return [];
        }
    })();
    for (const agent of liveAgents) {
        if (service.currentPreset(agent) === hostConfig.presetId) {
            void activate(agent).catch(() => undefined);
        }
    }
    ctx.effect(() => () => {
        for (const dispose of disposers.reverse()) {
            try {
                dispose();
            }
            catch {
                // Continue closing the remaining contributions.
            }
        }
        void service.dispose();
    }, 'gui-operator');
}
//# sourceMappingURL=index.js.map