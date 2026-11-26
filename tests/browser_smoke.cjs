const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const [out, dependency, executablePath] = process.argv.slice(2);
const {chromium} = require(dependency);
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
    const intro = page.getByRole('button', {name: /^(继续|Continue)$/});
    if (await intro.waitFor({timeout: 3000}).then(() => true, () => false)) {
      await intro.click();
      const done = page.getByRole('button', {name: /^(完成|Done)$/});
      if (await done.count()) await done.click();
    }
    const skip = page.getByRole('button', {name: /^(稍后配置|Maybe later|Later)$/});
    if (await skip.waitFor({timeout: 4200}).then(() => true, () => false)) await skip.click();
    if (await page.getByRole('button', {name: '添加 API Key'}).isVisible()) await page.keyboard.press('Escape');
    const entry = page.getByRole('button', {name: 'Context Insights', exact: true});
    await entry.click();
    const sample = page.getByRole('button', {name: 'Win7 Context Fixture'});
    await sample.waitFor();
    const search = page.getByRole('searchbox');
    await search.fill('no matching fixture');
    await page.getByText('No matching sessions.').waitFor();
    await search.clear();
    await page.screenshot({path: path.join(out, 'overview.png')});
    await sample.click();
    await page.getByText('上下文观察 — sample user message', {exact: true}).waitFor();
    const editor = page.locator('[contenteditable="true"][role="textbox"]');
    await editor.fill('/context');
    await editor.press('Enter');
    const dialog = page.getByRole('dialog', {name: 'Context', exact: true});
    await dialog.getByText('Estimated context composition', {exact: true}).waitFor();
    await page.screenshot({path: path.join(out, 'command.png')});
    await dialog.getByRole('button', {name: 'Close Context'}).click();
    await dialog.waitFor({state: 'hidden'});
    assert.equal((await editor.innerText()).trim(), '');
    await page.keyboard.press('Control+Shift+B');
    await page.getByRole('button', {name: /Inspect the current session context/}).click();
    await page.getByRole('heading', {name: 'Estimated context composition'}).filter({visible: true}).first().waitFor();
    await page.screenshot({path: path.join(out, 'sidebar.png')});
    await page.keyboard.press('Control+Shift+B');
    await page.getByRole('tab', {name: 'Fleet', exact: true}).click();
    await page.getByText('Current Agent', {exact: true}).waitFor();
    await page.getByRole('tab', {name: 'Context', exact: true}).click();
    await page.getByRole('heading', {name: 'Estimated context composition'}).filter({visible: true}).first().waitFor();
    await page.getByText(/#\d+ · user\/message/).filter({visible: true}).first().click();
    await page.getByText('上下文观察 — sample user message', {exact: true}).filter({visible: true}).first().waitFor();
    await page.screenshot({path: path.join(out, 'context.png')});
    await page.setViewportSize({width: 480, height: 860});
    await page.getByRole('tab', {name: 'Context', exact: true}).waitFor();
    await page.getByRole('heading', {name: 'Estimated context composition'}).first().waitFor();
    await page.screenshot({path: path.join(out, 'context-narrow.png')});
    assert.equal(errors.length, 0, errors.join('\n'));
    assert.equal(warnings.length, 0, warnings.join('\n'));
    console.log('PASS overview and filter, session jump, slash modal, right sidebar, Fleet and Context tabs, narrow viewport');
  } catch (error) {
    await page.screenshot({path: path.join(out, 'browser-failure.png')});
    console.log((await page.locator('body').innerText()).slice(0, 3500));
    throw error;
  } finally {
    console.log(JSON.stringify({errors, warnings}));
    await browser.close();
  }
})().catch(error => {console.error(error.message); process.exitCode = 1;});
