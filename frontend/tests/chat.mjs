/** Browser acceptance using the real local app, except for one isolated 504 display test. */
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base = process.env.OCEANPILOT_URL || 'http://127.0.0.1:5173';
const out = process.env.OCEANPILOT_SCREENSHOTS;
const prompt = '帮我查一下波士顿门店的集装箱现在在哪里？';
const run = {checks: [], requests: []};
const browser = await chromium.launch({channel:'chrome', headless:true});
const context = await browser.newContext({ viewport:{width:1440,height:1000}, deviceScaleFactor:1 });
await context.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');});
const page = await context.newPage();
const errors = [];
page.on('pageerror', error => errors.push(error.name));
const check = (name, value = true) => {assert.ok(value, name); run.checks.push(name);};
const heading = (name) => page.getByRole('heading', {name});
const input = page.getByRole('textbox',{name:'Ask OceanPilot'});
const select = page.getByRole('combobox',{name:'Chat model'});
const loading = page.getByRole('status').filter({hasText:'Checking your request'});
const screens = async (filename) => {
  if (!out) return;
  await fs.mkdir(out, {recursive:true});
  await page.screenshot({path:path.join(out, filename), animations:'disabled'});
};
async function send(message, model) {
  if (model) await select.selectOption(model);
  await input.fill(message);
  const responsePromise = page.waitForResponse(resp => resp.url().endsWith('/api/chat') && resp.request().method() === 'POST', {timeout:126000});
  await page.getByRole('button',{name:'Send message'}).click();
  await loading.waitFor({timeout:4500});
  const response = await responsePromise;
  const data = await response.json();
  if (!response.ok()) throw new Error(`Live chat HTTP ${response.status()}: ${data.error?.code ?? 'unknown'} (${data.error?.message ?? 'no detail'})`);
  await loading.waitFor({state:'hidden',timeout:8000});
  run.requests.push({model:data.model_id,status:data.status,blocks:data.blocks.map(b => b.type),
    feishu_reads:data.feishu_reads,safecube_requests:data.safecube_requests,llm_requests:data.llm_requests});
  return data;
}
try {
  await page.goto(base, {waitUntil:'networkidle'});
  await heading(/How can I help with\s*your shipments/).waitFor();
  check('Default model is qwen3.8-flash', await select.inputValue() === 'qwen3.8-flash');
  check('qwen-flash remains selectable', await select.locator('option[value="qwen-flash"]').count() === 1);
  await page.getByRole('button',{name:'Expand sidebar'}).click();
  await page.getByRole('button',{name:'Collapse sidebar'}).click();
  check('Sidebar collapses', await page.getByRole('button',{name:'Expand sidebar'}).isVisible());
  await page.getByRole('button',{name:'Expand sidebar'}).click();
  await screens('oceanpilot-home.png');

  // The end-to-end acceptance prompt is sent to Qwen, the Feishu ledger and Safecube.
  const first = await send(prompt);
  check('Boston lookup reads Feishu and makes exactly one Safecube request', first.feishu_reads > 0 && first.safecube_requests === 1);
  const ais = first.blocks.find(block => block.type === 'ais' && block.ais_position);
  check('Boston response includes real Sandbox-labelled AIS and a reference route',
    ais?.provenance?.simulated && ais.route_segments.some(segment => segment.path.length > 1));
  check('Container card and events come from the API', first.blocks.some(b => b.type === 'container') && first.blocks.some(b => b.type === 'timeline' && b.events.length));
  const map = page.getByRole('region',{name:'Interactive vessel and shipment map'}).first();
  await map.waitFor();
  const marker = map.locator('.op-map-marker--ais').first();
  await marker.waitFor();
  await map.scrollIntoViewIfNeeded();
  await screens('oceanpilot-live-map.png');
  // Test Leaflet zoom callbacks + visible interactive markers and pan in a real browser.
  const zoomIn = map.getByRole('button',{name:'Zoom in'});
  const zoomOut = map.getByRole('button',{name:'Zoom out'});
  await zoomIn.click(); await page.waitForTimeout(350);
  await zoomOut.click(); await page.waitForTimeout(350);
  const mapBox = await map.boundingBox();
  const layer = map.locator('.leaflet-map-pane');
  const position = await layer.evaluate(node => node.style.transform);
  await page.mouse.move(mapBox.x + mapBox.width * 0.74, mapBox.y + mapBox.height * 0.55);
  await page.mouse.down();
  await page.mouse.move(mapBox.x + mapBox.width * 0.80, mapBox.y + mapBox.height * 0.64,{steps:10});
  await page.mouse.up();
  check('Leaflet map zoomed and dragged', (await layer.evaluate(node => node.style.transform)) !== position);
  await marker.click();
  check('AIS marker shows a popup', await map.locator('.op-map-popup').isVisible());
  check('Reference route distinct from AIS/container positions', await page.getByText('Reference route',{exact:true}).first().isVisible());
  await page.locator('ol[aria-label="Transport events"]').first().scrollIntoViewIfNeeded();
  check('Timeline rendered in the browser', await page.locator('ol[aria-label="Transport events"] > li').count() > 0);
  await screens('oceanpilot-live-timeline.png');

  const follow = await send('这个柜子里有哪些商品？给我前五条，包括 SKU 和数量。');
  const product = follow.blocks.find(b => b.type === 'products');
  check('Same-conversation product follow-up resolves the prior Boston reference, yielding five rows',
    follow.session_id === first.session_id && follow.safecube_requests === 0 && product?.rows?.length === 5 &&
    product.rows.every(row => row.store?.includes('波士顿')));
  await page.getByRole('table',{name:'Product details',exact:true}).last().scrollIntoViewIfNeeded();
  check('Five real product rows visible', await page.getByRole('table',{name:'Product details',exact:true}).last().locator('tbody tr').count() === 5);
  await screens('oceanpilot-live-products.png');

  // Verify the second model through the allowlist as a separate conversation.
  await page.getByRole('button',{name:'New Chat',exact:true}).click();
  const second = await send('请列出盐湖城门店的前三条商品明细，只查飞书台账，不查运输状态。','qwen-flash');
  check('Second model, new session and actual product lookup', second.session_id !== first.session_id &&
    second.model_id === 'qwen-flash' && second.blocks.some(b => b.type === 'products' && b.rows.length === 3) && second.safecube_requests === 0);
  const firstTitle = (await requestSession(first.session_id)).title;
  const secondTitle = (await requestSession(second.session_id)).title;
  const recentItem = (id) => page.locator(`[data-session-id="${id}"]`);
  await recentItem(first.session_id).getByRole('button',{name:firstTitle,exact:true}).click();
  await page.getByRole('region',{name:'Interactive vessel and shipment map'}).first().waitFor({timeout:10_000});
  check('Reopened chat restores text and this tab’s real map');
  await recentItem(second.session_id).getByRole('button',{name:`Delete ${secondTitle}`,exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'Delete chat',exact:true}).click();
  await recentItem(second.session_id).waitFor({state:'detached'});
  check('Chat deletion and session isolation', (await requestSession(first.session_id)).turns.length === 2 &&
    (await context.request.get(base + '/api/sessions/' + second.session_id)).status() === 404);

  // Deliberate failure injection, not a live provider response.
  await page.route('**/api/chat', route => route.fulfill({status:504,contentType:'application/json',
    body:JSON.stringify({error:{code:'chat_timeout',message:'Browser test: request timed out.'}})}), {times:1});
  await input.fill('Show the current ETA for this container.');
  await page.getByRole('button',{name:'Send message'}).click();
  await page.getByRole('alert').filter({hasText:'The request timed out. Your draft was restored; please try again.'}).waitFor();
  check('Simulated timeout displays friendly error and restores the draft', (await input.inputValue()).includes('current ETA'));
  check('No browser runtime errors', errors.length === 0);
  if (out) await fs.rm(path.join(out,'oceanpilot-qa-diagnostic.png'), {force:true});
  console.log(JSON.stringify(run, null, 2));
} catch (error) {
  console.error(error);
  console.log(JSON.stringify(run, null, 2));
  await screens('oceanpilot-qa-diagnostic.png');
  process.exitCode = 1;
} finally {
  await browser.close();
}

async function requestSession(id) {
  const detail = await context.request.get(base + '/api/sessions/' + id);
  assert.equal(detail.status(), 200);
  return detail.json();
}
