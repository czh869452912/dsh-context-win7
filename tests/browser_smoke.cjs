const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {checkIdle, checkColors, checkFleetHues} = require('./browser_palette.cjs');
const [out, dependency, executablePath] = process.argv.slice(2);
const {chromium, request} = require(dependency);
const config = JSON.parse(fs.readFileSync(path.join(out, 'ready.json'), 'utf8'));
(async () => {
  const browser = await chromium.launch({executablePath});
  const page = await browser.newPage({viewport: {width: 1366, height: 900}, colorScheme: 'light'});
  console.log('BROWSER', browser.version());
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
    const reply = (await paid.json()).value;
    if (config.cold) assert.equal(reply.live, false);
    const initial = reply.parts.head;
    const turns = initial.counts.turns;
    assert.ok(Math.abs(initial.costRead.usd - 0.000031 * turns) < 1e-12);
    const recent = await page.request.post(facts, {data:{sessionId:'context-port-a', parts:['recent'],
      window:{requestsTail:1}}});
    const {parts} = (await recent.json()).value;
    assert.deepEqual(Object.keys(parts), ['recent']);
    assert.equal(parts.recent.requests.length, 1);
    const days = await page.request.post(new URL('overview', base).href, {data:{part:'days'}});
    assert.match((await days.json()).value.today, /^\d{4}-\d{2}-\d{2}$/);
    const preview = await page.request.post(new URL('attachment', base).href,
      {data:{sessionId:'context-port-a', attachmentId:config.attachmentId}});
    assert.match((await preview.json()).value.path, /\.png$/);
    const intro = page.getByRole('button', {name: /^(继续|Continue)$/});
    if (await intro.waitFor().then(() => true, () => false)) {
      await intro.click();
      const done = page.getByRole('button', {name: /^(完成|Done)$/});
      if (await done.count()) await done.click();
    }
    const skip = page.getByRole('button', {name: /^(稍后配置|Maybe later|Later)$/});
    const key = page.getByRole('button', {name: /^(添加 API Key|Add API Key)$/});
    await skip.or(key).first().waitFor();
    if (await skip.isVisible()) await skip.click();
    if (await key.isVisible()) await page.keyboard.press('Escape');
    await key.waitFor({state:'hidden'});
    const entry = page.getByRole('button', {name: /^(Context Insights|上下文洞察)$/});
    await entry.click();
    const sample = page.locator('.lc-ov-session-title').filter({hasText:'Win7 Context Fixture'}).first();
    await sample.waitFor();
    await page.locator('.lc-ov-session').first().waitFor();
    assert.equal(await page.locator('.lc-ov-session').count(), 1, 'do not count the blank startup session');
    const gap = await sample.evaluate(el => {
      const card = el.closest('.lc-ov-session');
      const style = getComputedStyle(card);
      return card.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
        - el.closest('.lc-ov-session-head').getBoundingClientRect().width;
    });
    assert.ok(Math.abs(gap) <= 1, 'session header should fill the card: ' + gap);
    const cacheHit = page.locator('.lc-ov-kpi').filter({hasText: /Cache Hit|缓存命中/})
      .locator('.lc-stat-value');
    await cacheHit.filter({hasText: '23.07%'}).waitFor();
    assert.equal(await cacheHit.innerText(), '23.07%');
    await page.screenshot({path:path.join(out,'overview.png'), animations:'disabled'});
    await sample.click();
    if (turns < 40) {
      await page.getByText('上下文观察 — sample user message', {exact:true}).first().waitFor();
      await page.waitForFunction(() => Array.from(document.images).some(img =>
        img.src.startsWith('blob:') && img.complete && img.naturalWidth === 1));
    } else {
      await page.getByText('Live update ' + turns, {exact:true}).first().waitFor();
    }
    const begin = performance.now();
    await page.getByRole('tab', {name:/^(上下文|Context)$/}).click();
    await page.getByText(/当前上下文|Current Context/).first().waitFor();
    await page.locator('.lc-turn').nth(turns-1).waitFor();
    console.log('TIMELINE', JSON.stringify({turns, cold:config.cold, openMs:performance.now()-begin}));
    await page.locator('.lc-turn').first().scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(out,'context.png'), animations:'disabled'});
    await checkIdle(page);
    if (!config.cold) {
      const pushed = performance.now();
      fs.writeFileSync(path.join(out, 'advance-' + (turns + 1) + '.flag'), '');
      await page.locator('.lc-turn').nth(turns).waitFor();
      await page.getByText('Updated context answer ' + (turns + 1), {exact:true}).filter({visible:true}).first().waitFor();
      console.log('PASS live timeline advanced from', turns, 'to', turns+1, 'without reload in', performance.now()-pushed, 'ms');
      await page.screenshot({path:path.join(out,'live.png'), animations:'disabled'});
    }
    if (turns > 1 || !config.cold) await checkColors(page, out);
    const metric = page.locator('.lc-timeline-metric button').first();
    for (const name of [/输出速度|Tokens per second/, /缓存|Cache hit/, /耗时|Duration/]) {
      await metric.click();
      await page.getByRole('option', {name}).click();
      assert.match(await metric.innerText(), name);
    }
    await page.getByRole('tab', {name:/舰队|Fleet|编队/}).click();
    await page.getByText('多 Agent 编队', {exact:true}).waitFor();
    await checkFleetHues(page);
    await page.screenshot({path:path.join(out,'fleet.png'), animations:'disabled'});
    await page.getByRole('tab', {name:/^(对话|Chat)$/}).click();
    const editor = page.locator('[contenteditable="true"][role="textbox"]');
    await editor.fill('/context');
    await editor.press('Enter');
    await page.locator('.lc-modal-backdrop').waitFor();
    const modal = page.locator('.lc-modal-backdrop');
    await modal.locator('.lc-br-cat').first().waitFor();
    await page.screenshot({path:path.join(out,'command.png'), animations:'disabled'});
    const user = modal.locator('.lc-br-cat-row').filter({hasText:/用户消息|User messages/i});
    await user.click();
    if (turns >= 40) await modal.locator('.lc-br-cat input').first().fill('sample user message');
    await modal.locator('.lc-br-elem-row').filter({hasText:'sample user message'}).click();
    const thumb = modal.locator('.lc-att-thumb img');
    await thumb.waitFor();
    assert.equal(await thumb.evaluate(async image => {
      await image.decode();
      return image.naturalWidth;
    }), 1);
    await page.screenshot({path:path.join(out,'thumbnail.png'), animations:'disabled'});
    await user.click();
    await modal.locator('.lc-br-map-btn').click();
    const block = modal.locator('.lc-map-block').first();
    await block.waitFor();
    const mapColor = await block.evaluate(node => getComputedStyle(node).backgroundColor);
    assert.ok(!['transparent', 'rgba(0, 0, 0, 0)'].includes(mapColor), mapColor);
    await page.screenshot({path:path.join(out,'treemap.png'), animations:'disabled'});
    await page.keyboard.press('Escape');
    await page.locator('.lc-modal-backdrop').waitFor({state:'hidden'});
    assert.equal(errors.length, 0, errors.join('\n'));
    assert.equal(warnings.length, 0, warnings.join('\n'));
    console.log('PASS original Chinese overview, session navigation, Context, Fleet and slash-command modal');
  } catch (error) {
    await page.screenshot({path: path.join(out, 'browser-failure.png')});
    console.log((await page.locator('body').innerText()).slice(0, 3500));
    throw error;
  } finally {
    console.log(JSON.stringify({errors, warnings}));
    await browser.close();
  }
})().catch(error => {console.error(error.message); process.exitCode = 1;});
