const assert = require('node:assert/strict');
const path = require('node:path');

// Read host diagnostics, without wrapping DOM/CSS methods or adding observers.
async function diagnostics(page) {
  return page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const current = window[Symbol.for('deepseek-win7.host.color-mix')]?.current;
    const stats = current?.facts;
    return {
      native: CSS.supports('color', 'color-mix(in srgb, red, blue)'),
      adapter: !!window[Symbol.for('dsh-context.win7.styles')],
      styles: document.querySelectorAll('style[data-plugin="dsh-context"]').length,
      oklch: document.querySelector('style[data-plugin-css="dsh-context/tailwind.css"]').textContent.includes('oklch('),
      metrics: stats && Object.fromEntries(['scopeQueries', 'computedReads', 'fullScans', 'styleScans',
        'sheetWalks', 'refreshes', 'expressions', 'dynamicMixes'].map(key => [key, stats[key]])),
      errors: stats?.errors, events: stats?.interactionEvents,
    };
  });
}

async function colors(page) {
  return page.evaluate(() => {
    const context = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
    const pixel = color => {
      context.fillStyle = '#00000000';
      context.fillStyle = color;
      context.clearRect(0,0,1,1);
      context.fillRect(0,0,1,1);
      return Array.from(context.getImageData(0,0,1,1).data);
    };
    const bg = node => pixel(getComputedStyle(node).backgroundColor);
    const flag = document.querySelector('.lc-ms-flag');
    const donut = document.querySelector('.lc-donut-seg');
    return {
      turns: [...document.querySelectorAll('.lc-turn')].slice(0,2).map(bg),
      flag: bg(flag), flagBorder: pixel(getComputedStyle(flag).borderTopColor),
      active: !!flag.closest('.lc-ms-active'),
      stroke: pixel(getComputedStyle(donut).stroke),
      track: pixel(getComputedStyle(document.body).getPropertyValue('--lc-control-track')),
      dark: document.body.hasAttribute('data-ds-dark-theme'),
    };
  });
}

async function checkIdle(page) {
  const start = await diagnostics(page);
  assert.equal(start.styles, 23);
  assert.equal(start.adapter, !start.native);
  assert.equal(start.oklch, start.native);
  for (let i = 0; i < 20; ++i) {
    await page.mouse.move(100 + i*30, 48 + (i%3)*23);
    await page.evaluate(() => new Promise(requestAnimationFrame));
  }
  const end = await diagnostics(page);
  if (!start.native) {
    assert.deepEqual(end.errors, []);
    assert.ok(!end.events.includes('pointerover'));
    for (const key of ['scopeQueries', 'computedReads', 'fullScans', 'styleScans', 'sheetWalks']) {
      assert.equal(end.metrics[key] - start.metrics[key], 0, 'idle pointer ' + key);
    }
  }
  console.log('PALETTE', JSON.stringify({before:start, after:end}));
}

async function checkColors(page, out) {
  await page.mouse.move(5, 5);
  await page.locator('.lc-ms-flag').first().waitFor();
  await page.locator('.lc-donut-seg').first().waitFor();
  const light = await colors(page);
  assert.deepEqual(light.turns.map(row => row[3]), [31, 66]);
  for (const row of light.turns) assert.ok(row.slice(0, 3).every(n => Math.abs(n-115) <= 5));
  assert.equal(light.dark, false);
  assert.equal(light.stroke[3], 255);
  assert.ok(light.flag[3] > 0 && Math.abs(light.flagBorder[3] - (light.active ? 255 : 140)) <= 1);
  await page.emulateMedia({colorScheme:'dark'});
  await page.waitForFunction(() => document.body.hasAttribute('data-ds-dark-theme'));
  await page.screenshot({path:path.join(out,'dark.png'), animations:'disabled'});
  const dark = await colors(page);
  assert.notDeepEqual(dark.track, light.track);
  assert.notDeepEqual(dark.flag, light.flag);
  assert.deepEqual(dark.turns, light.turns);
  console.log('COLORS', JSON.stringify({light, dark}));
  await page.emulateMedia({colorScheme:'light'});
  await page.waitForFunction(() => !document.body.hasAttribute('data-ds-dark-theme'));
  const result = await page.evaluate(async () => {
    const original = ':root,:host{--test-color:oklch(55.6% 0 none)}';
    const make = plugin => {
      const style = document.createElement('style');
      style.dataset.plugin = plugin;
      style.dataset.pluginCss = plugin + '/tailwind.css';
      style.textContent = original;
      document.head.appendChild(style);
      return style;
    };
    const owned = make('dsh-context'), unrelated = make('unrelated');
    await Promise.resolve();
    const changed = owned.textContent.includes('#737373');
    const external = unrelated.textContent === original;
    owned.remove();
    unrelated.remove();
    await Promise.resolve();
    const restored = owned.textContent === original;
    document.head.appendChild(owned);
    await Promise.resolve();
    const remounted = owned.textContent.includes('#737373');
    owned.remove();
    await Promise.resolve();
    return {changed, remounted, external, restored, native: CSS.supports('color', 'oklch(55.6% 0 none)')};
  });
  assert.ok(result.external && result.restored);
  assert.equal(result.changed, !result.native);
  assert.equal(result.remounted, !result.native);
}

async function checkFleetHues(page) {
  // Real Fleet CSS, including both colors on a single channel. A fixed
  // two-agent probe avoids creating a model-backed subagent during smoke.
  const values = await page.evaluate(() => {
    const parent = document.createElement('div');
    parent.hidden = true;
    document.body.appendChild(parent);
    try {
      const avatar = document.createElement('span');
      avatar.className = 'lc-comms-avatar';
      avatar.style.setProperty('--lc-comms-hue', 'hsl(138 58% 52%)');
      parent.appendChild(avatar);
      const task = document.createElement('button');
      task.className = 'lc-pulse-task-filter';
      task.style.setProperty('--lc-task-hue', 'hsl(275 58% 52%)');
      parent.appendChild(task);
      const pair = document.createElement('div');
      pair.className = 'lc-comms-event';
      pair.style.setProperty('--lc-ch-a', 'var(--dsw-alias-state-business-primary, rgb(65, 118, 230))');
      pair.style.setProperty('--lc-ch-b', 'hsl(138 58% 52%)');
      parent.appendChild(pair);
      const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
      function pixel(color) {
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = '#00000000';
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
        return Array.from(ctx.getImageData(0, 0, 1, 1).data);
      }
      return {avatar: pixel(getComputedStyle(avatar).backgroundColor),
        task: pixel(getComputedStyle(task).backgroundColor),
        pair: getComputedStyle(pair).backgroundImage};
    } finally {
      parent.remove();
    }
  });
  console.log('FLEET COLORS', JSON.stringify(values));
  assert.ok(values.avatar[1] > values.avatar[0] && Math.abs(values.avatar[3] - 38) <= 1);
  assert.equal(values.task[3], 255);
  assert.match(values.pair, /linear-gradient/);
}

module.exports = {checkIdle, checkColors, checkFleetHues};
