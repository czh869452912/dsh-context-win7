// Host injection for the pinned dsh-context styles. The client bundle stays intact.
(() => {
  'use strict';
  const nativeMix = CSS.supports('color', 'color-mix(in srgb, red, blue)');
  if (nativeMix && CSS.supports('color', 'oklch(55.6% 0 none)')) return;
  const {substitutions, rules, leads} = /*__CONTEXT_PALETTE__*/null;
  const key = Symbol.for('dsh-context.win7.styles');
  window[key]?.dispose();
  const selector = 'style[data-plugin="dsh-context"][data-plugin-css^="dsh-context/"]';
  const owned = new Map();
  // Chromium 108 serializes custom properties as "--name:value". Newer
  // Blink inserts a space after the colon. React writes through CSSOM.
  const sample = document.createElement('i');
  sample.style.setProperty('--lc-ms-c', 'var(--color-blue-500)');
  const colon = sample.getAttribute('style').includes(': ') ? ': ' : ':';
  const expressions = /oklch\([^()]+\)|color-mix\(in srgb, (?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)/g;

  // The upstream familyHue() supplies 360 possible integer hues. Bind the
  // channels with CSS so scrolling or rerendering Fleet never visits the DOM.
  function channels(prefix, rgb) {
    return '{' + rgb.map((n, i) => '--lc-w-' + prefix + i + ':' + n).join(';') + '}';
  }
  function fleetColors() {
    const singles = ['lc-agent-card', 'lc-comms-avatar', 'lc-pulse-task-filter', 'lc-pulse-task-chip',
      'lc-pulse-lane-label', 'lc-pulse-lane-track'];
    const pairs = ['lc-comms-event', 'lc-comms-detail', 'lc-pulse-event'];
    const select = (classes, filter) => classes.map(c => '.' + c + filter).join(',');
    const sheet = [];
    for (const [i, lead] of leads.entries()) {
      const prefix = i ? 'body[data-ds-dark-theme] ' : '';
      for (const part of ['a', 'b']) {
        const classes = part === 'a' ? singles.concat(pairs) : pairs;
        sheet.push(classes.map(c => {
          const channel = pairs.includes(c) ? '--lc-ch-' + part : '';
          return prefix + '.' + c + '[style*="' + channel + colon + 'var(--dsw-alias-state-business-primary"]';
        }).join(',') + channels(part, lead));
      }
    }
    for (let hue = 0; hue < 360; ++hue) {
      const rgb = [0, 8, 4].map(n => {
        const k = (n + hue/30) % 12;
        return +(255 * (.52 - .58*.48 * Math.max(-1, Math.min(k-3, 9-k, 1)))).toFixed(4);
      });
      const hsl = 'hsl(' + hue + ' ';
      for (const part of ['a', 'b']) {
        const single = part === 'a' ? select(singles, '[style*="' + colon + hsl + '"]') + ',' : '';
        sheet.push(single + select(pairs, '[style*="--lc-ch-' + part + colon + hsl + '"]') + channels(part, rgb));
      }
    }
    return sheet.join('');
  }
  let fleet;
  function mount(style) {
    if (!style.matches?.(selector) || !style.isConnected) return;
    const file = style.dataset.pluginCss.slice('dsh-context/'.length);
    const source = style.textContent;
    if (owned.get(style)?.applied === source) return;
    let applied = source.replace(expressions, expr =>
      nativeMix && expr.startsWith('color-mix(') ? expr : substitutions[expr] ?? expr);
    if (file === 'tailwind.css') applied = applied.replace(':root,:host{', ':root{');
    if (applied === source) return;
    if (!nativeMix) {
      applied += rules[file]?.join('').replaceAll(': var(', colon + 'var(') ?? '';
      if (file === 'fleet.css') applied += fleet ??= fleetColors();
    }
    owned.set(style, {source, applied});
    style.textContent = applied;
  }
  function release(style) {
    const row = owned.get(style);
    if (!row) return;
    owned.delete(style);
    if (style.textContent === row.applied) style.textContent = row.source;
  }
  // The bundle appends completed style nodes directly to head on load/HMR.
  // Do not observe document.body, child attributes, or input events.
  const observer = new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.removedNodes) if (!node.isConnected) release(node);
      for (const node of record.addedNodes) mount(node);
    }
  });
  function start() {
    document.head.querySelectorAll(selector).forEach(mount);
    observer.observe(document.head, {childList: true});
  }
  function stop() {
    observer.disconnect();
    for (const style of owned.keys()) release(style);
  }
  function show(event) { if (event.persisted) start(); }
  function dispose() {
    stop();
    window.removeEventListener('pagehide', stop);
    window.removeEventListener('pageshow', show);
    delete window[key];
  }
  window[key] = {dispose};
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', show);
  start();
})();
