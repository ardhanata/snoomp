// Distances are multiples of 4 px; text is 12, 14, 16, 20, 28 or 44 px. ESLint does not read CSS.
import { readdirSync, readFileSync } from 'node:fs';

const FOLDER = new URL('../frontend/src/styles/', import.meta.url);
/** Violations from before this check. A number may only go down. */
const KNOWN = { 'dashboard.css': 13, 'executive.css': 3 };
const TEXT_SIZES = [12, 14, 16, 20, 28, 44];

let failed = false;
for (const file of readdirSync(FOLDER).filter(f => f.endsWith('.css'))) {
  const css = readFileSync(new URL(file, FOLDER), 'utf8').replace(/\/\*[\s\S]*?\*\//g, c => c.replace(/[^\n]/g, ' '));
  const found = [];
  for (const [index, line] of css.split('\n').entries()) {
    for (const [, name, value] of line.matchAll(/(?<![\w-])(padding[\w-]*|margin[\w-]*|gap|row-gap|column-gap|font-size)\s*:\s*([^;]+)/g)) {
      for (const [, digits] of value.matchAll(/(?<![\w.-])(\d+(?:\.\d+)?)px/g)) {
        const px = Number(digits);
        if (name === 'font-size' ? !TEXT_SIZES.includes(px) : px > 2 && px % 4) found.push(`${file}:${index + 1}  ${name}: ${value.trim()}`);
      }
    }
  }
  const known = KNOWN[file] ?? 0;
  if (found.length === known) continue;
  failed = true;
  console.error(found.length > known
    ? `${file}: ${found.length} sizes are not on the scale, ${known} are known. Distances are multiples of 4 px; text is ${TEXT_SIZES.join(', ')} px.\n  ${found.join('\n  ')}`
    : `${file}: only ${found.length} left. Set KNOWN to ${found.length} in ui-tests/css-scale.js.`);
}
process.exitCode = failed ? 1 : 0;
