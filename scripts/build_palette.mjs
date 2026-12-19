/** Compile the pinned client's CSS, never execute either frontend bundle.
 * Regenerate with node scripts/build_palette.mjs <harness checkout> [--check].
 */
import {createHash} from 'node:crypto';
import {readFile, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {runInNewContext} from 'node:vm';

const root = fileURLToPath(new URL('../', import.meta.url));
const [, , host, mode] = process.argv;
if (!host || (mode && mode !== '--check')) throw Error('Expected a Harness checkout and optional --check');
const read = (dir, path) => readFile(resolve(dir, path), 'utf8');
const hash = text => createHash('sha256').update(text).digest('hex');
const manifest = JSON.parse(await read(root, 'package.json'));
const inputs = JSON.parse(await read(host, 'scripts/frontend-inputs.json'));
const receipt = manifest.dsh.webArtifacts;
const client = await read(root, 'client/client.js');
const themePath = 'packages/client/ui-theme/lib/client.js';
const theme = await read(host, themePath);
const compat = resolve(host, 'dsh/host/browser_compat');
const math = (await read(compat, 'color-math.js')).replaceAll('\r\n', '\n');
if (inputs.target_upstream !== receipt.targetUpstream ||
    hash(client) !== receipt.files['client/client.js'] ||
    hash(theme) !== inputs.client_files.find(file => file.path === themePath)?.sha256 ||
    hash(math) !== JSON.parse(await read(compat, 'palette.json')).math) {
  throw Error('Check the client and Host input receipts before regenerating');
}
const {mix} = runInNewContext(math + '\n;({mix})');
const sheets = new Map();
for (const [, name, css] of client.matchAll(/dsh-context\/([\w-]+\.css)\x60;[^'"]*?\.textContent=\x60([^\x60]+)\x60/g)) {
  if (sheets.has(name)) throw Error('Duplicate stylesheet ' + name);
  sheets.set(name, css);
}
if (sheets.size !== 23) throw Error('Review upstream stylesheets: ' + sheets.size);

// OKLCH -> linear sRGB -> clipped 8-bit sRGB. All inputs have opaque alpha.
function srgb(light, chroma, hue) {
  const rad = (Number(hue) || 0) * Math.PI / 180;
  const a = chroma * Math.cos(rad), b = chroma * Math.sin(rad);
  const l = (light + 0.3963377774*a + 0.2158037573*b)**3;
  const m = (light - 0.1055613458*a - 0.0638541728*b)**3;
  const s = (light - 0.0894841775*a - 1.2914855480*b)**3;
  const linear = [4.0767416621*l - 3.3077115913*m + 0.2309699292*s,
    -1.2684380046*l + 2.6097574011*m - 0.3413193965*s,
    -0.0041960863*l - 0.7034186147*m + 1.7076147010*s];
  return '#' + linear.map(x => {
    const value = x <= 0.0031308 ? 12.92*x : 1.055*x**(1/2.4)-0.055;
    return Math.max(0, Math.min(255, Math.round(255*value))).toString(16).padStart(2, '0');
  }).join('');
}

const light = {}, dark = {}, substitutions = {};
const declarations = text => text.matchAll(/(?:^|;)\s*(--[\w-]+)\s*:\s*([^;]+)/g);
for (const [, night, block] of theme.matchAll(/\bbody(\[data-ds-dark-theme\])?\{([^{}]*)\}/g)) {
  for (const [, key, value] of declarations(block)) (night ? dark : light)[key] = value.trim();
}
for (const [, name, raw, l, c, h] of sheets.get('tailwind.css').matchAll(
  /(--color-[\w-]+):(oklch\(([\d.]+)% ([\d.]+) ([\d.]+|none)\))/g)) {
  light[name] = substitutions[raw] = srgb(Number(l)/100, Number(c), h);
}
if (Object.keys(substitutions).length !== 12) throw Error('Review Tailwind colors');

// Keep rules local to their original stylesheets. Resolve CSS aliases at the
// selector defining them so children and pseudo-classes inherit the right mix.
const aliases = new Map();
function alias(key, selector, value) {
  if (!aliases.has(key)) aliases.set(key, []);
  aliases.get(key).push([selector, value]);
}
for (const css of sheets.values()) {
  for (const [, selector, block] of css.matchAll(/([^{}]+)\{([^{}]+)\}/g)) {
    for (const [, key, value] of declarations(block)) {
      if (['--lc-kind-fg', '--lc-attn-tone', '--lc-kind'].includes(key)) alias(key, selector, value);
      if (['--lc-pulse-violet', '--lc-pulse-cyan', '--lc-recom-accent', '--lc-fleet-tile-bg'].includes(key)) light[key] = value;
      if (key === '--lc-control-track') (selector === 'body' ? dark : light)[key] = value;
    }
  }
}
const cats = ['indigo', 'amber', 'green', 'purple', 'orange', 'blue', 'teal'];
function inline(key, colors, roles = []) {
  const tokens = [...colors.map(c => '--color-' + c + (c === 'slate' ? '-400' : '-500')),
    ...roles.map(c => '--dsw-alias-' + c)];
  for (const token of tokens) alias(key, '[style*="' + key + ': var(' + token + ')"]', 'var(' + token + ')');
}
inline('--lc-cat-hue', cats);
inline('--lc-map-c', cats);
inline('--lc-sys-accent', ['violet', 'blue', 'teal', 'amber', 'pink', 'slate'], ['border-l3']);
inline('--lc-ms-c', ['violet', 'orange', 'purple', 'blue', 'teal', 'indigo', 'pink'],
  ['state-error-primary', 'state-success-primary', 'label-secondary', 'state-warn-primary']);

const themes = [light, {...light, ...dark}];
const round = n => String(+n.toFixed(5));
const rgb = color => color.slice(0, 3).map(n => round(255*n));
function colorText(color) {
  return 'rgba(' + [...rgb(color), round(color[3])].join(',') + ')';
}

// Agent and channel hues are integer hsl(H 58% 52%) or the theme's lead
// color. Compile premultiplied sRGB coefficients; CSS supplies the three
// foreground channels without a per-element observer.
const huePattern = /var\(--lc-(member-hue|comms-hue|task-hue|lane-hue|ch-a|ch-b)\b/;
function hueMix(expr, variables) {
  const match = expr.match(/^color-mix\(in srgb, var\(--lc-([\w-]+)(?:,var\((--[\w-]+)\))?\) (\d+)%, (.+)\)$/);
  if (!match) throw Error(expr);
  const [, key, , percent, other] = match;
  const background = mix(other, variables);
  const p = Number(percent)/100, q = (1-p)*background[3], a = p+q;
  const prefix = '--lc-w-' + (key === 'ch-b' ? 'b' : 'a');
  const components = rgb(background).map((n, i) => {
    const channel = 'var(' + prefix + i + ')';
    return q ? 'calc(' + channel + '*' + round(p/a) + ' + ' + round(n*q/a) + ')' : channel;
  });
  return 'rgba(' + components.join(',') + ',' + round(a) + ')';
}

const sheetsOut = {};
const seen = new Map();
const mixPattern = /color-mix\(in srgb, (?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)/g;
for (const [filename, css] of sheets) {
  const expressions = new Set(css.match(mixPattern));
  if (!expressions.size) continue;
  const rules = new Map();
  function define(selector, name, value) {
    if (!rules.has(selector)) rules.set(selector, new Map());
    rules.get(selector).set(name, value);
  }
  function variants(selector, name, [day, night]) {
    define(selector, name, day);
    if (day !== night) define('body[data-ds-dark-theme]' + (selector === 'body' ? '' : ' ' + selector), name, night);
  }
  // Chromium 108 gives buttons align-items:flex-start. The overview uses a
  // column flex button whose rows should span the card, as in current Blink.
  if (filename === 'overview.css') define('.lc-ov-session', 'align-items', 'stretch');
  for (const expr of expressions) {
    if (!seen.has(expr)) seen.set(expr, '--lc-w' + seen.size);
    const name = seen.get(expr);
    const key = [...aliases.keys()].find(k => expr.includes('var(' + k + ')') || expr.includes('var(' + k + ','));
    if (expr.includes('currentColor')) {
      if (filename !== 'recom.css' || !/\.lc-recom-brand\{[^}]*color:var\(--dsw-alias-label-primary\)/.test(css)) {
        throw Error('Unknown currentColor inheritance: ' + filename);
      }
      substitutions[expr] = 'var(' + name + ')';
      variants('body', name, themes.map(values => colorText(mix(expr.replace('currentColor',
        'var(--dsw-alias-label-primary)'), values))));
    } else if (huePattern.test(expr)) {
      substitutions[expr] = 'var(' + name + ')';
      const key = expr.match(huePattern)[1];
      const selector = '[style*="--lc-' + key + ':"]';
      variants(selector, name, themes.map(values => hueMix(expr, values)));
      if (expr.includes(',var(')) {
        const fallback = expr.match(/,var\((--[\w-]+)\)/)[1];
        variants('body', name, themes.map(values => colorText(mix(expr, {...values, ['--lc-' + key]: values[fallback]}))));
      }
    } else if (key === '--lc-map-c' && expr.includes('--lc-map-a')) {
      substitutions[expr] = 'rgba(var(' + name + '),var(--lc-map-a,20%))';
      for (const [selector, value] of aliases.get(key)) define(selector, name, rgb(mix(value, light)).join(','));
    } else if (key) {
      substitutions[expr] = 'var(' + name + (key === '--lc-cat-hue' ? ',transparent' : '') + ')';
      for (const [selector, value] of aliases.get(key)) {
        variants(selector, name, themes.map(values => colorText(mix(expr, {...values, [key]: value}))));
      }
    } else {
      const [day, night] = themes.map(values => colorText(mix(expr, values)));
      substitutions[expr] = day === night ? day : 'var(' + name + ')';
      if (day !== night) variants('body', name, [day, night]);
    }
  }
  if (rules.size) sheetsOut[filename] = [...rules].map(([selector, block]) =>
    selector + '{' + [...block].map(([name, value]) => name + ':' + value).join(';') + '}');
}
if (seen.size !== 160) throw Error('Review the new CSS expressions: ' + seen.size);
const leads = themes.map(values => rgb(mix('var(--dsw-alias-state-business-primary)', values)));
const palette = {upstream: inputs.target_upstream, client: hash(client), theme: hash(theme), math: hash(math),
  substitutions, rules: sheetsOut, leads};
const output = JSON.stringify(palette, null, 2) + '\n';
const path = 'python/context_win7/palette.json';
const digests = {[path]: hash(output)};
for (const file of ['python/context_win7/browser.js', 'python/context_win7/image_ref.js']) {
  digests[file] = hash((await read(root, file)).replaceAll('\r\n', '\n'));
}
if (mode === '--check') {
  if ((await read(root, path)).replaceAll('\r\n', '\n') !== output) throw Error('Stale palette');
  for (const [file, digest] of Object.entries(digests)) {
    if (receipt.files[file] !== digest) throw Error('Stale Web receipt for ' + file);
  }
} else {
  await writeFile(resolve(root, path), output);
  const source = await read(root, 'package.json');
  const next = {...receipt.files, ...digests};
  const formatted = JSON.stringify(next, null, 2).replaceAll('\n', '\n      ');
  await writeFile(resolve(root, 'package.json'), source.replace(/"files": \{[^{}]+\}/, '"files": ' + formatted));
}
console.log(JSON.stringify({styles: sheets.size, mixes: seen.size, bytes: output.length, sha256: hash(output)}));
