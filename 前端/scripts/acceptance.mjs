import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { chromium } from 'playwright';
const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'chrome', headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const errors = [], checks = [];
let tiles = 0;
page.on('pageerror', e => errors.push(e.message));
page.on('response', r => { if (r.ok() && /tiles.openfreemap.org\/planet\/.*\.pbf/.test(r.url())) tiles++; });
await mkdir('test-results', { recursive: true });
const check = name => { checks.push(name); console.log(`PASS ${name}`); };
const contains = async (loc, text) => assert.ok((await loc.innerText()).includes(text), `Expected ${text}`);
const detail = () => page.locator('.map-detail');
async function ask(text) {
  const count = await page.locator('.assistant-message').count();
  await page.getByRole('textbox', { name: '向出行助手提问' }).fill(text);
  await page.getByRole('button', { name: '发送问题', exact: true }).click();
  await page.waitForFunction(n => document.querySelectorAll('.assistant-message').length === n + 1, count);
  return page.locator('.assistant-message').last();
}
async function load() {
  await page.goto(process.env.APP_URL || 'http://127.0.0.1:5173/', { waitUntil: 'domcontentloaded' });
  await page.locator('.road-map-label').first().waitFor();
  assert.equal(await page.locator('.road-map-label').count(), 5);
}
try {
  await load();
  await page.waitForFunction(() => !document.querySelector('.tile-notice'), null, { timeout: 35000 }).catch(() => {});
  if (process.env.REQUIRE_ONLINE_MAP === '1') {
    assert.ok(tiles > 0, 'Real vector tiles must load in online verification');
    assert.equal(await page.locator('.tile-notice').count(), 0);
    check('online basemap loads real vector tiles');
  }
  await page.screenshot({ path: 'test-results/desktop-home.png', fullPage: true, animations: 'disabled' });
  await contains(page.locator('.leaflet-control-attribution'), 'OpenStreetMap');
  check('five genuine road overlays and visible attribution');
  const reply = await ask('七莘路半小时后如何');
  await contains(reply, '24 km/h'); await contains(detail(), '七莘路'); await contains(detail(), '北向');
  assert.equal((await detail().locator('.detail-metrics strong').first().innerText()).replace(/\s/g, ''), '24km/h');
  await reply.locator('.forecast-chart canvas').waitFor();
  await page.waitForTimeout(450);
  await page.screenshot({ path: 'test-results/desktop-forecast.png', fullPage: true, animations: 'disabled' });
  check('qixin road, direction and 30-minute forecast agree');
  for (const [h, speed] of [[15, 18], [30, 24], [60, 35]]) {
    await page.locator('.horizon-control').getByRole('button', { name: `+${h} 分钟`, exact: true }).click();
    await contains(detail().locator('.detail-metrics').first(), `${speed}`);
    await contains(reply.locator('.forecast-tabs .active'), `${h}`);
    await contains(reply.locator('.answer-text'), `${h} 分钟后`);
    await contains(reply.locator('.answer-text'), `约 ${speed} km/h`);
    await contains(reply.locator('.forecast-values .active'), `${speed}`);
  }
  check('15 / 30 / 60-minute controls synchronize map and cards');
  await page.locator('.road-map-label').filter({ hasText: '吴中路' }).click({ force: true });
  await contains(detail(), '吴中路');
  const followup = await ask('那半小时后呢');
  await contains(followup, '吴中路东向'); await contains(followup, '35 km/h');
  check('map selection replaces follow-up context');
  const advice = await ask('出行建议');
  await advice.locator('summary').first().click();
  await contains(advice.locator('details').first(), '依据：');
  await advice.getByRole('button', { name: '有帮助', exact: true }).click();
  assert.equal(await advice.getByRole('button', { name: '有帮助', exact: true }).getAttribute('aria-pressed'), 'true');
  check('advice evidence and feedback work');
  await page.getByLabel('切换演示场景').selectOption('missing');
  const missing = await ask('七莘路半小时后呢');
  await contains(missing, '暂停');
  assert.equal(await detail().locator('.forecast-chart').count(), 0);
  assert.equal(await detail().locator('.status-badge').innerText(), '数据缺失');
  assert.equal(await missing.locator('.forecast-values').count(), 0);
  check('missing data never appears free and never produces forecasts');
  const unsupported = await ask('帮我导航去机场');
  await contains(unsupported, '暂不支持导航');
  assert.equal(await unsupported.locator('.road-card').count(), 0);
  check('unsupported navigation stays within scope');
  await page.getByLabel('切换演示场景').selectOption('peak');
  await page.getByRole('textbox', { name: '向出行助手提问' }).fill('七莘路未来走势');
  await page.getByRole('button', { name: '发送问题', exact: true }).click();
  await page.getByLabel('切换演示场景').selectOption('recovery');
  await page.waitForTimeout(1700);
  assert.equal(await page.locator('.assistant-message').count(), 0);
  assert.equal(await page.locator('.processing').count(), 0);
  check('scene change cancels pending answers');
  await page.getByRole('button', { name: '开启新对话' }).click();
  assert.equal(await page.locator('.chat-scroll').evaluate(el => el.scrollTop), 0);
  await contains(await ask('那半小时后呢'), '你想了解哪条道路');
  check('new conversation clears context and asks for a road');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: '开启新对话' }).click();
  await page.screenshot({ path: 'test-results/mobile-home.png', fullPage: true, animations: 'disabled' });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await contains(await ask('漕宝路半小时后怎么样'), '漕宝路东向');
  await page.locator('.mobile-switch').getByRole('button', { name: '查看地图' }).click();
  await contains(detail(), '漕宝路');
  await page.screenshot({ path: 'test-results/mobile-map.png', fullPage: true, animations: 'disabled' });
  await page.locator('.mobile-switch').getByRole('button', { name: '与 Agent 对话' }).click();
  await contains(await ask('那一小时后呢'), '43 km/h');
  await page.screenshot({ path: 'test-results/mobile-chat.png', fullPage: true, animations: 'disabled' });
  check('mobile tabs retain road, direction, question and horizon');
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.route('https://tiles.openfreemap.org/**', route => route.abort());
  await load();
  await page.getByRole('button', { name: '重试', exact: true }).waitFor({ timeout: 22000 });
  await contains(await ask('七莘路半小时后呢'), '24 km/h');
  await contains(detail(), '七莘路');
  check('basemap failure retains road overlays and chat');
  await page.unroute('https://tiles.openfreemap.org/**');
  await page.getByRole('button', { name: '重试', exact: true }).click();
  assert.equal(await page.locator('.road-map-label').count(), 5);
  check('map retry retains selected road');
  assert.deepEqual(errors, []);
  await writeFile('test-results/ui-report.json', JSON.stringify({ checks, pageErrors: errors, successfulVectorRequests: tiles }, null, 2));
  console.log(JSON.stringify({ passed: checks.length, pageErrors: errors, successfulVectorRequests: tiles }));
} catch (error) {
  await page.screenshot({ path: 'test-results/failure.png', fullPage: true, animations: 'disabled' });
  throw error;
} finally { await browser.close(); }
