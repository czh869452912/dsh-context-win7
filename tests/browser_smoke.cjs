const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const [out, dependency, executablePath] = process.argv.slice(2);
const {chromium, request} = require(dependency);
const config = JSON.parse(fs.readFileSync(path.join(out, 'ready.json'), 'utf8'));
(async () => {
  const browser = await chromium.launch({executablePath});
  const page = await browser.newPage({viewport: {width: 1366, height: 900}});
  page.setDefaultTimeout(10000);
  const errors = [];
  const warnings = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); if (m.type() === 'warning') warnings.push(m.text()); });
  try {
    await page.goto(config.url);
    assert.equal(await page.title(), 'DeepSeek Harness');
    const base = new URL('/api/dsh-context/', config.url);
    const facts = new URL('facts', base).href;
    const anonymous = await request.newContext();
    try {
      const denied = await anonymous.post(facts, {data:{sessionId:'context-port-a'}});
      assert.equal(denied.status(), 401);
    } finally {
      await anonymous.dispose();
    }
    const paid = await page.request.post(facts, {data:{sessionId:'context-port-a', parts:['head']}});
    assert.equal((await paid.json()).value.parts.head.costRead.usd, 0.000031);
    const recent = await page.request.post(facts, {data:{sessionId:'context-port-a', parts:['recent']}});
    const {parts} = (await recent.json()).value;
    assert.deepEqual(Object.keys(parts), ['recent']);
    assert.equal(parts.recent.requests.length, 1);
    const days = await page.request.post(new URL('overview', base).href, {data:{part:'days'}});
    assert.match((await days.json()).value.today, /^\d{4}-\d{2}-\d{2}$/);
    const preview = await page.request.post(new URL('attachment', base).href,
      {data:{sessionId:'context-port-a', attachmentId:config.attachmentId}});
    assert.match((await preview.json()).value.path, /\.png$/);
    const intro = page.getByRole('button', {name: /^(继续|Continue)$/});
    if (await intro.waitFor({timeout: 3000}).then(() => true, () => false)) {
      await intro.click();
      const done = page.getByRole('button', {name: /^(完成|Done)$/});
      if (await done.count()) await done.click();
    }
    const skip = page.getByRole('button', {name: /^(稍后配置|Maybe later|Later)$/});
    if (await skip.waitFor({timeout: 4200}).then(() => true, () => false)) await skip.click();
    if (await page.getByRole('button', {name: '添加 API Key'}).isVisible()) await page.keyboard.press('Escape');
    const entry = page.getByRole('button', {name: /^(Context Insights|上下文洞察)$/});
    await entry.click();
    const sample = page.getByText('Win7 Context Fixture', {exact: true}).first();
    await sample.waitFor();
    await page.evaluate(() => {
      const turns = document.createElement('div');
      turns.id = 'test-turn-colors';
      turns.className = 'lc-turns';
      for (const alpha of [12, 26]) {
        const turn = document.createElement('span');
        turn.style.background = `var(--lc-turn-fill-${alpha})`;
        turns.append(turn);
      }
      document.body.append(turns);
    });
    async function turnColors(expected) {
      await page.waitForFunction(expected => {
        const canvas = document.createElement('canvas');
        const ctx = canvas.getContext('2d', {willReadFrequently:true});
        return [...document.querySelector('#test-turn-colors').children].every((turn, index) => {
          ctx.fillStyle = '#fff';
          ctx.fillRect(0, 0, 1, 1);
          ctx.fillStyle = getComputedStyle(turn).backgroundColor;
          ctx.fillRect(0, 0, 1, 1);
          const actual = ctx.getImageData(0, 0, 1, 1).data;
          const alpha = [0.12, 0.26][index];
          return expected.every((channel, i) =>
            Math.abs(actual[i] - (channel * alpha + 255 * (1 - alpha))) <= 2);
        });
      }, expected);
    }
    // Exercise the shipped theme before introducing a local override.
    await turnColors([115, 115, 115]);
    await page.locator('#test-turn-colors').evaluate(element => {
      element.style.setProperty('--color-neutral-500', '#646e78');
    });
    await turnColors([100, 110, 120]);
    await page.locator('#test-turn-colors').evaluate(element => {
      element.style.setProperty('--color-neutral-500', '#b4bec8');
    });
    await turnColors([180, 190, 200]);
    await page.locator('#test-turn-colors').evaluate(element => element.remove());
    const cacheHit = page.locator('.lc-ov-kpi').filter({hasText: /Cache Hit|缓存命中/})
      .locator('.lc-stat-value');
    assert.match(await cacheHit.innerText(), /^\d+\.\d%$/);
    await page.screenshot({path:path.join(out,'overview.png')});
    await sample.click();
    await page.getByText('上下文观察 — sample user message', {exact:true}).first().waitFor();
    await page.getByRole('tab', {name:/^(上下文|Context)$/}).click();
    await page.getByText(/当前上下文|Current Context/).first().waitFor();
    await page.getByText('Synthetic context answer', {exact:true}).filter({visible:true}).first().waitFor();
    await page.screenshot({path:path.join(out,'context.png')});
    await page.getByRole('tab', {name:/舰队|Fleet|编队/}).click();
    await page.getByText('多 Agent 编队', {exact:true}).waitFor();
    await page.screenshot({path:path.join(out,'fleet.png')});
    await page.getByRole('tab', {name:/^(对话|Chat)$/}).click();
    const editor = page.locator('[contenteditable="true"][role="textbox"]');
    await editor.fill('/context');
    await editor.press('Enter');
    await page.locator('.lc-modal-backdrop').waitFor();
    await page.screenshot({path:path.join(out,'command.png')});
    await page.keyboard.press('Escape');
    await page.locator('.lc-modal-backdrop').waitFor({state:'hidden'});
    assert.equal(errors.length, 0, errors.join('\n'));
    assert.equal(warnings.length, 0, warnings.join('\n'));
    console.log('PASS original Chinese overview, session navigation, Context, Fleet and slash-command modal');
  } catch (error) {
    await page.screenshot({path: path.join(out, 'browser-failure.png')});
    console.log(await page.locator('#test-turn-colors span').evaluateAll(turns => turns.map(turn => {
      const style = getComputedStyle(turn);
      return [style.backgroundColor, style.getPropertyValue('--color-neutral-500'),
        style.getPropertyValue('--lc-turn-fill-12'), style.getPropertyValue('--lc-turn-fill-26')];
    })));
    console.log((await page.locator('body').innerText()).slice(0, 3500));
    throw error;
  } finally {
    console.log(JSON.stringify({errors, warnings}));
    await browser.close();
  }
})().catch(error => {console.error(error.message); process.exitCode = 1;});
