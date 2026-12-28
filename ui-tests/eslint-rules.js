/** Rules of the Snoomp interface. Each message says what to use instead. */

const SPACE = /^(padding|margin|gap|rowGap|columnGap)/;
const TEXT_SIZES = new Set([12, 14, 16, 20, 28, 44]);
const COLOUR = /#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b(?!-)|\brgba?\(\s*\d/i;
const EMOJI = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}]/u;
const pixels = text => [...text.matchAll(/(?<![\w.-])(\d+(?:\.\d+)?)px/g)].map(m => Number(m[1]));
const textOf = node => (node.type === 'TemplateElement' ? node.value.raw : typeof node.value === 'string' ? node.value : '');

const everyText = check => context => {
  const visit = node => check(context, node, textOf(node));
  return { Literal: visit, TemplateElement: visit, JSXText: visit };
};
const rule = create => ({ meta: { type: 'problem', schema: [] }, create });

export default {
  rules: {
    'design-scale': rule(context => ({
      Property(node) {
        const name = node.key.name ?? node.key.value;
        if (typeof name !== 'string') return;
        for (const part of node.value.type === 'ConditionalExpression' ? [node.value.consequent, node.value.alternate] : [node.value]) {
          const sizes = typeof part.value === 'number' ? [part.value] : part.type === 'Literal' ? pixels(textOf(part)) : [];
          // 1 and 2 px are lines, not distances
          if (SPACE.test(name) && sizes.some(px => px > 2 && px % 4)) {
            context.report({ node: part, message: 'Distances are multiples of 4 px.' });
          }
          if (name === 'fontSize' && sizes.some(px => !TEXT_SIZES.has(px))) {
            context.report({ node: part, message: 'Text is 12, 14, 16, 20, 28 or 44 px.' });
          }
        }
      },
    })),
    'no-raw-colour': rule(everyText((context, node, text) => {
      if (COLOUR.test(text)) context.report({ node, message: 'Use a colour token: var(--up) or rgba(var(--up-rgb), 0.12).' });
    })),
    'no-emoji': rule(everyText((context, node, text) => {
      if (EMOJI.test(text)) context.report({ node, message: 'No emoji or symbols in the interface: use Icon.' });
    })),
    // The page stays open for days on a wall screen: what is not stopped adds up until the browser crashes.
    'effect-clean-up': rule(context => ({
      "CallExpression[callee.name='useEffect'], CallExpression[callee.property.name='useEffect']"(node) {
        const effect = node.arguments[0];
        if (effect?.body?.type !== 'BlockStatement') return;
        const text = context.sourceCode.getText(effect.body);
        const starts = /\bsetInterval\(|\.addEventListener\(|new (WebSocket|EventSource|\w*Observer)\(/.test(text);
        const stops = effect.body.body.some(s => s.type === 'ReturnStatement' && s.argument);
        if (starts && !stops) context.report({ node, message: 'Return a function that stops this timer or listener.' });
      },
    })),
    'still-charts': rule(context => ({
      'JSXOpeningElement[name.name=/^(Line|Area|Bar|Pie|Scatter|Radar)$/]'(node) {
        const attribute = node.attributes.find(a => a.name?.name === 'isAnimationActive');
        if (attribute?.value?.expression?.value !== false) {
          context.report({ node, message: 'Set isAnimationActive={false}: these pages stay open for days.' });
        }
      },
    })),
  },
};
