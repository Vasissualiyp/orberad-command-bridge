// "Ask the assistant" in the command palette and in the menu of an agent.
import { openAsk } from './sheet.js';

export function register(sdk) {
  // register must not wait, so both entries are contributed now and stay hidden
  // until the server has said that there is a program to ask.
  let ready = false;
  sdk.points.contribute('core.commands', {
    id: 'command-bridge.ask',
    label: 'Ask the assistant',
    scope: 'global',
    palette: 'ask',
    args: 'text',
    group: 'plugin',
    when: () => ready,
    run: (ctx, arg) => openAsk(sdk, { text: arg || '' }),
  });
  sdk.points.contribute('core.agent_actions', {
    id: 'command-bridge.ask-agent',
    label: 'Ask about this agent',
    group: 'plugin',
    surfaces: ['menu', 'chat'],
    applies: (card, ctx) => ready && (!ctx || ctx.role !== 'viewer'),
    run: (card) => openAsk(sdk, { agent: card.ref, about: card.name || card.title || card.ref }),
  });
  sdk.api.get('/api/x/command-bridge/status').then(
    (status) => {
      ready = Boolean(status.web && status.ask);
    },
    () => {}, // a viewer, or a server that cannot say: the entries stay hidden
  );
}
