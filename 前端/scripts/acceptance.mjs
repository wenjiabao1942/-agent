import assert from 'node:assert/strict';
import { chromium } from 'playwright';

// Deterministic UI fixtures only. No DeepSeek request or production database mutation.
const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'msedge', headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const errors = [];
page.on('pageerror', e => errors.push(e.message));
const sid = 'r_' + 'a'.repeat(24), other = 'r_' + 'b'.repeat(24);
const at = '2026-12-03T06:30:59.999999Z';
const roads = [sid, other].map((id, i) => ({ id, name: '联调测试路', direction: i ? '南向测试段' : '北向测试段', section: id.slice(-8), model_state: 'ready', model_quality: 'held_out_evaluated', window_steps: 6, last_seen_at: at }));
roads.forEach((road, i) => { road.geometry = { type: 'LineString', coordinates: [[121.42+i*.02,31.10],[121.43+i*.02,31.11]] }; });
const boot = { agent_ready: true, agent_notice: '离线界面测试', horizons: [0,5,10,15,20,25,30], road_count: 2, observation_count: 24, data_start: at, data_end: at, replay_at: '2026-12-03T06:00:00Z', model_version: 'fixture', coordinate_system: 'unverified' };
function detail(id, mode) {
  const r = roads.find(r => r.id === id);
  const unavailable = mode === 'live';
  return { ...r, mode, reference_at: unavailable ? '2026-12-08T06:30:00Z' : at, observed_at: at, historical_at: at, speed: unavailable ? null : 30, r: unavailable ? null : .6,
    reference_speed: 50, status: unavailable ? 'missing' : 'slow', data_state: unavailable ? 'unreliable' : 'complete',
    forecast_state: unavailable ? 'data_unreliable' : 'available', warnings: unavailable ? ['数据不可靠，暂停判断。'] : [],
    reason_notice: '没有已核实的事件证据。', coordinate_system: 'unverified', geometry: null, tti: null, duration: null,
    history: unavailable ? [] : [{ at: '2026-12-03T06:25:00Z', speed: 28, source_at: '2026-12-03T06:25:08Z' }, { at, speed: 30, source_at: at }],
    forecast: unavailable ? [] : [5,10,15,20,25,30].map((minutes, i) => ({ minutes, speed: 31+i, r: (31+i)/50, status: 'slow', low: null, high: null, target_at: new Date(Date.parse('2026-12-03T06:30:00Z')+minutes*60000).toISOString() })) };
}
let empty = false, expireNext = false, recoveryRequests = 0, holdDetails = false, releaseDetail, requestedReplayAt;
await page.route('https://tiles.openfreemap.org/**', route => route.abort());
await page.route('**/api/**', async route => {
  const url = new URL(route.request().url());
  const reply = (value, status=200) => route.fulfill({ status, contentType:'application/json', body:JSON.stringify(value) });
  if (url.pathname === '/api/bootstrap') return reply(empty ? { ...boot, road_count:0, observation_count:0, replay_at:null, data_start:null, data_end:null } : boot);
  if (url.pathname === '/api/roads') return reply({ items:empty ? [] : roads, total:empty ? 0 : 2 });
  if (url.pathname.startsWith('/api/roads/')) {
    if (url.searchParams.get('mode') === 'replay') requestedReplayAt=url.searchParams.get('at');
    if (holdDetails) await new Promise(resolve => { releaseDetail = resolve; });
    return reply(detail(url.pathname.split('/').at(-1),url.searchParams.get('mode'))).catch(() => {});
  }
  if (url.pathname === '/api/agent/chat') {
    const body = route.request().postDataJSON();
    if (body.text === '追问测试') recoveryRequests++;
    if (expireNext && body.session_id) { expireNext=false; return reply({error:'会话已失效',code:'SESSION_EXPIRED'},400); }
    return reply({ session_id:'B'.repeat(24), text:'依据查询数据返回的离线测试回答。', segment_ids:[body.selected_segment_id || sid],
      evidence_ids:['fixture-evidence'], tool_calls:['traffic_get_segment_context'], cards:[detail(body.selected_segment_id || sid,body.mode)], candidates:[], data_mode:body.mode,reference_at:at,guarded:false });
  }
  if (url.pathname === '/api/backtest/latest') return reply({ metrics:[] });
  return reply({error:'unexpected test route'},404);
});
const check = text => console.log('PASS '+text);
try {
  await page.goto(process.env.APP_URL || 'http://127.0.0.1:5186/',{waitUntil:'domcontentloaded'});
  await page.getByLabel('路见欢迎页').waitFor();
  assert.equal(await page.locator('.connected-roads').count(),0);
  assert.equal(await page.locator('.connected-detail').count(),0);
  assert.ok(await page.getByLabel('向路见提问').isVisible());
  check('welcome shows Lujian branding and composer without a road list');
  await page.getByRole('button',{name:'地图选择联调测试路 · 南向测试段 · 区段 bbbbbbbb',exact:true}).click();
  await page.getByRole('article',{name:'所选道路详情'}).getByText('南向测试段',{exact:true}).waitFor();
  assert.equal(await page.locator('.traffic-road-hit').count(),2);
  check('map road selection loads the exact segment detail');
  await page.getByRole('button',{name:'地图选择联调测试路 · 北向测试段 · 区段 aaaaaaaa',exact:true}).press('Enter');
  await page.getByText('数据不可靠，暂停判断。',{exact:true}).waitFor();
  assert.equal(await page.locator('.connected-forecast-values button').count(),0);
  await page.getByText('数据库有历史记录，但当前实时数据已过期。',{exact:true}).waitFor();
  assert.equal(await page.locator('.connected-plot').count(),0);
  check('live unavailable data does not invent predictions');
  await page.getByRole('button',{name:'查看历史回放',exact:true}).click();
  await page.locator('.connected-forecast-values button').last().waitFor();
  assert.equal(requestedReplayAt,at);
  assert.equal(await page.locator('.connected-forecast-values button').count(),6);
  await page.getByRole('button',{name:'+30分',exact:true}).click();
  assert.ok((await page.locator('.detail-metrics').innerText()).includes('36.0'));
  check('six actual supported horizons update the displayed speed');
  check('stale live view offers historical replay instead of an empty chart');
  holdDetails = true;
  const updating = page.waitForRequest(r => r.url().includes('/api/roads/'+sid));
  await page.getByRole('button',{name:'刷新数据',exact:true}).click(); await updating;
  await page.getByText('正在更新，暂显示上次查询结果…',{exact:true}).waitFor();
  assert.equal(await page.locator('.connected-detail').count(),1);
  holdDetails=false;releaseDetail();
  await page.getByText('正在更新，暂显示上次查询结果…',{exact:true}).waitFor({state:'hidden'});
  check('background refresh retains the detail instead of flashing blank');
  await page.getByLabel('向路见提问').fill('查询测试'); await page.getByRole('button',{name:'发送',exact:true}).click();
  await page.locator('.connected-chat-message.assistant').waitFor();
  assert.ok((await page.locator('.connected-chat-evidence').innerText()).includes('证据'));
  check('chat renders returned answer and trusted source cards');
  expireNext=true;
  await page.getByLabel('向路见提问').fill('追问测试'); await page.getByRole('button',{name:'发送',exact:true}).click();
  await page.getByText('服务中的旧会话已失效，已重新建立对话；此前上下文不再沿用。',{exact:true}).waitFor();
  await page.waitForFunction(() => document.querySelectorAll('.connected-chat-message.assistant').length===1);
  assert.equal(recoveryRequests,2);
  check('expired session is rebuilt exactly once without duplicated questions');
  await page.getByRole('button',{name:'返回欢迎页',exact:true}).click();
  await page.getByLabel('路见欢迎页').waitFor();
  assert.equal(await page.locator('.connected-detail').count(),0);
  await page.getByLabel('向路见提问').fill('首页提问'); await page.getByRole('button',{name:'发送',exact:true}).click();
  await page.locator('.connected-chat-message.assistant').waitFor();
  assert.equal(await page.locator('.connected-detail').count(),0);
  assert.equal(await page.getByLabel('路见欢迎页').count(),0);
  check('home restores welcome; chat alone does not open the road detail');
  await page.setViewportSize({width:390,height:844});
  await page.locator('.mobile-switch').getByRole('button',{name:'查看地图',exact:true}).click();
  assert.equal(await page.locator('.connected-map-wrap').isVisible(),true);
  await page.locator('.mobile-switch').getByRole('button',{name:'道路数据',exact:true}).click();
  assert.ok(await page.locator('.connected-data').isVisible());
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
  check('mobile data/map switch preserves the selected road without horizontal overflow');
  empty=true;await page.reload({waitUntil:'domcontentloaded'});
  await page.getByText('尚未导入观测数据，当前没有可用路况，历史回放暂不可用。',{exact:true}).waitFor();
  assert.equal(await page.locator('option[value="replay"]').isDisabled(),true);
  check('empty database is an explicit state rather than a startup failure');
  assert.deepEqual(errors,[]);
  check('no browser runtime errors; no paid API requests');
} finally { await browser.close(); }
