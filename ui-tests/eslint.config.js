import hooks from 'eslint-plugin-react-hooks';
import ts from 'typescript-eslint';
import snoomp from './eslint-rules.js';

const CHARTS = ['src/components/MetricsCharts.tsx', 'src/components/DatabaseMetricsChart.tsx'];
const no = (selector, message) => ({ selector, message });

const FETCH = no("CallExpression[callee.name='fetch']", 'Use request() from lib/api.ts.');
const DATES = no(
  "NewExpression[callee.object.name='Intl'][callee.property.name='DateTimeFormat'], CallExpression[callee.property.name=/^toLocale(Date|Time)String$/]",
  'Use utils/time.ts: one format everywhere, and the API sends UTC without a zone in some places.');
const DIALOGS = no("CallExpression[callee.name=/^(alert|confirm|prompt)$/], CallExpression[callee.object.name='window'][callee.property.name=/^(alert|confirm|prompt)$/]",
  'Use confirmAction or onToast.');
const HISTORY = no('CallExpression[callee.property.name=/^(pushState|replaceState)$/]', 'Use setUrlParams from utils/urlState.ts, so that the pages notice the change.');

const syntax = (...rules) => ({ 'no-restricted-syntax': ['error', ...rules] });

// What the compiler cannot see. eslint-suppressions.json holds the violations from before a rule: the
// number for a file may only go down (npm run lint:prune after you correct some).
export default [
  {
    files: ['**/*.{ts,tsx}'],
    linterOptions: { reportUnusedDisableDirectives: false },
    languageOptions: { parser: ts.parser, parserOptions: { ecmaFeatures: { jsx: true } } },
    plugins: { 'react-hooks': hooks, snoomp },
    rules: {
      // A hook in a condition or callback stops the whole page.
      'react-hooks/rules-of-hooks': 'error',
      ...syntax(FETCH, DATES, DIALOGS, HISTORY),
      'no-restricted-imports': ['error', {
        paths: [{ name: 'recharts', message: 'Draw charts in MetricsCharts.tsx or DatabaseMetricsChart.tsx.' }],
        patterns: [{ group: ['**/MetricsCharts', '**/DatabaseMetricsChart'], message: 'Load charts with React.lazy: Recharts stays out of the first load.' }],
      }],
      'snoomp/design-scale': 'error',
      'snoomp/no-emoji': 'error',
      'snoomp/effect-clean-up': 'error',
      'snoomp/still-charts': 'error',
    },
  },
  { files: ['**/components/*.tsx', '**/App.tsx'], rules: { 'snoomp/no-raw-colour': 'error' } },
  { files: CHARTS.map(f => `**/${f}`), rules: { 'no-restricted-imports': 'off' } },
  { files: ['**/lib/api.ts', '**/lib/downloadPdf.ts'], rules: syntax(DATES, DIALOGS, HISTORY) },
  { files: ['**/utils/time.ts'], rules: syntax(FETCH, DIALOGS, HISTORY) },
  { files: ['**/utils/urlState.ts'], rules: syntax(FETCH, DATES, DIALOGS) },
  { files: ['**/ConfirmDialog.tsx'], rules: syntax(FETCH, DATES, HISTORY) },
];
