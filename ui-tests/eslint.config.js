import hooks from 'eslint-plugin-react-hooks';
import ts from 'typescript-eslint';

// Only what the compiler cannot see: a hook in a condition or callback stops the whole page.
export default [{
  files: ['**/*.{ts,tsx}'],
  linterOptions: { reportUnusedDisableDirectives: false },
  languageOptions: { parser: ts.parser, parserOptions: { ecmaFeatures: { jsx: true } } },
  plugins: { 'react-hooks': hooks },
  rules: { 'react-hooks/rules-of-hooks': 'error' },
}];
