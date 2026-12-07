// Real browser + FastAPI file import acceptance. No request interception or pre-existing business data.
// Start an isolated Phase 07B backend, then run with an installed Playwright & Chrome.
// PHASE07B_TEST_PYTHON should point to a Python with openpyxl. Optional PHASE07B_LIVE_CHAT=1
// exercises real Qwen (no Safecube requests and no Feishu writes are expected).
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';

const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base = process.env.PHASE07B_URL || process.env.OCEANPILOT_URL || 'http://127.0.0.1:5173';
const screenshots = process.env.PHASE07B_SCREENSHOTS;
const testPython = process.env.PHASE07B_TEST_PYTHON || 'python3';
const liveChat = process.env.PHASE07B_LIVE_CHAT === '1';
const report = { pass: false, verification: 'Real browser and real local backend; synthetic spreadsheet fixtures', checks: [], turns: [] };

const ledger = {
  name: 'phase07b-ledger.csv', mimeType: 'text/csv',
  buffer: Buffer.from('\ufeff合同号,SKU,商品名称,数量,单位,实收仓点,集装箱号\r\n'+
    'OCEAN-UAT-901,000042,青绿色货架,5,CTN,北岸仓门店,TGHU7523456\r\n'+
    'OCEAN-UAT-901,000043,小型储物箱,2,PCE,北岸仓门店,TGHU7523456\r\n', 'utf8'),
};
const replacement = {
  ...ledger, name: 'phase07b-replacement.csv',
  buffer: Buffer.from('Contract,SKU,Product name,Qty,Unit,Store,Container ID\n'+
    'OCEAN-UAT-902,000090,蓝色托盘,7,PCE,东岸仓门店,ABCD1234567\n', 'utf8'),
};
const tracker = {
  name: 'phase07b-tracker.xlsx',
  mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  buffer: execFileSync(testPython, ['-c', `
from datetime import datetime
from io import BytesIO
import sys
from openpyxl import Workbook

book = Workbook()
book.active.title = 'Guide'
book.active.append(['Choose the worksheet named Personal Ops'])
sheet = book.create_sheet('Personal Ops')
sheet.append(['Container ID', 'Store', 'Carrier', 'Vessel', 'Voyage', 'POL', 'POD', 'Transport status', 'ETA', 'Updated at'])
sheet.append(['MSCU8307701', '个人一号门店', 'UAT Carrier', 'UAT Vessel', 'UT-771', 'CNSHA', 'USLAX', 'IN_TRANSIT', datetime(2027, 2, 4, 11, 30), datetime(2026, 12, 1, 8, 35)])
sheet.append(['MSCU8307702', '个人二号门店', 'UAT Carrier', None, None, 'CNSHA', 'USLAX', 'BOOKED', None, None])
file = BytesIO()
book.save(file)
sys.stdout.buffer.write(file.getvalue())
`], { maxBuffer: 2 * 1024 * 1024 }),
};

const browser = await chromium.launch({ channel: 'chrome', headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
await context.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');});
const page = await context.newPage();
const errors = [];
page.on('pageerror', error => errors.push(error.name));
let secondContext;
let chatSessionId;
const nav = (name) => page.getByRole('navigation', { name: 'Workspaces' }).getByRole('button', { name, exact: true }).click();
const card = (name) => page.getByRole('article', { name, exact: true });
const ok = (name) => report.checks.push(name);
const json = (method, target, data, ctx = context) => ctx.request.fetch(new URL(target, base).href, { method, data });
const downloadBytes = async (control) => {
  const [download] = await Promise.all([page.waitForEvent('download'), control.click()]);
  return readFile(await download.path());
};
async function screenshot(name) {
  if (!screenshots) return;
  await mkdir(screenshots, { recursive: true });
  await page.screenshot({ path: path.join(screenshots, name), animations: 'disabled' });
}
async function state(ctx = context) {
  const response = await json('GET', '/api/data-sources', undefined, ctx);
  assert.equal(response.status(), 200, 'Read profile-local data source state');
  return response.json();
}
async function ready(dialog, name) {
  const button = dialog.getByRole('button', { name, exact: true });
  await button.waitFor();
  return button;
}
async function upload(dialog, fixture, drag = false) {
  const post = page.waitForResponse(response => new URL(response.url()).pathname === '/api/data-sources/upload' && response.request().method() === 'POST');
  if (drag) {
    const transfer = await page.evaluateHandle(({ bytes, name, mimeType }) => {
      const data = new DataTransfer();
      data.items.add(new File([Uint8Array.from(bytes)], name, {type:mimeType}));
      return data;
    }, { bytes: [...fixture.buffer], name: fixture.name, mimeType: fixture.mimeType });
    try {
      await dialog.locator('.op-source07b-drop').dispatchEvent('drop', { dataTransfer: transfer });
    } finally {
      await transfer.dispose();
    }
  } else {
    await dialog.getByLabel('Choose spreadsheet file', { exact: true }).setInputFiles(fixture);
  }
  const response = await post;
  assert.equal(response.status(), 200, 'Uploaded real file bytes');
  return response.json();
}
async function clickAndMeasure(button, operation) {
  const [response] = await Promise.all([
    page.waitForResponse(result => new URL(result.url()).pathname === '/api/data-sources/' + operation && result.request().method() === 'POST'),
    button.click(),
  ]);
  assert.equal(response.status(), 200, operation + ' succeeded');
  return response.json();
}
async function send(prompt, test, expectedModel='qwen3.8-flash') {
  const composer = page.getByRole('textbox', {name:'Ask OceanPilot'});
  await composer.fill(prompt);
  const [response] = await Promise.all([
    page.waitForResponse(item => new URL(item.url()).pathname === '/api/chat' && item.request().method() === 'POST' &&
      item.request().postDataJSON()?.message === prompt, {timeout:125000}),
    page.getByRole('button',{name:'Send message'}).click(),
  ]);
  const result = await response.json();
  if (!response.ok()) throw new Error(test + ': HTTP ' + response.status() + ', ' + (result.error?.code ?? 'unknown'));
  report.turns.push({ test, status:result.status, feishu:result.feishu_reads, safecube:result.safecube_requests,
                      blocks:result.blocks?.map(block => block.type) });
  assert.equal(result.model_id, expectedModel);
  await page.getByText(prompt, {exact:true}).and(page.locator('.user-message')).waitFor();
  await page.getByRole('article').filter({has:page.getByText(prompt,{exact:true}).and(page.locator('.user-message'))})
    .locator('.op-response-text').waitFor({timeout:15_000});
  return result;
}

try {
  await page.goto(base, { waitUntil:'domcontentloaded' });
  await page.getByRole('heading',{name:/How can I help with\s*your shipments/}).waitFor();
  const firstState = await state();
  assert.deepEqual(firstState.sources, []);
  assert.equal(firstState.demo_enabled, false);
  for (const endpoint of ['/api/workspace/shipments','/api/workspace/monitoring']) {
    const response = await json('GET', endpoint);
    assert.equal(response.status(), 200);
    const body = await response.json();
    assert.equal(body.status, 'not_connected');
    assert.deepEqual(body.shipments ?? body.targets, []);
  }
  if (liveChat) {
    const greeting = await send('Hi OceanPilot! How are you today?', 'unconnected-direct');
    assert.equal(greeting.status, 'ok'); assert.equal(greeting.feishu_reads,0); assert.equal(greeting.safecube_requests,0);
    assert(greeting.blocks.every(block => block.type === 'text'));
    chatSessionId = greeting.session_id;
    const missing = await send('帮我列出北岸仓门店的台账商品，保留 SKU。', 'unconnected-ledger');
    assert.equal(missing.feishu_reads, 0); assert.equal(missing.safecube_requests, 0);
    assert.match(missing.text, /Data Sources|数据源|连接|connect/i);
    if (process.env.PHASE07B_TRACKING === '1') {
      const tracked = await send('请查官方 Sandbox 测试柜 ZZZZ0000000 的运输时间轴、关联船舶位置和 ETA。', 'sandbox-without-internal-source');
      assert.equal(tracked.feishu_reads, 0);
      assert.equal(tracked.safecube_requests, 1);
      assert(tracked.blocks.some(block => block.type === 'timeline' && block.provenance.simulated && block.events.length));
      assert(tracked.blocks.some(block => block.type === 'ais' && block.provenance.simulated && block.ais_position));
      assert(tracked.blocks.some(block => block.type === 'container' && block.eta?.time));
      await page.getByRole('region',{name:'Interactive vessel and shipment map'}).first().waitFor({timeout:15_000});
      await page.getByRole('region',{name:'Interactive vessel and shipment map'}).first().locator('.op-map-marker--ais').waitFor();
      await screenshot('phase07b-sandbox-map.png');
    }

  }
  ok('Fresh profile: no automatic data sources, no Sandbox demo, no Shipments or Monitoring rows');

  await nav('Data Sources');
  const ledgerCard = card('Shipment Ledger');
  const trackerCard = card('Container Tracker');
  await ledgerCard.getByText('Not connected', { exact:true }).waitFor();
  await trackerCard.getByText('Not connected', { exact:true }).waitFor();
  await screenshot('phase07b-onboarding.png');
  await ledgerCard.getByRole('button', { name:'Upload Spreadsheet', exact:true }).click();
  let dialog = page.getByRole('dialog', { name:'Add Data Source' });
  const csvDraft = await upload(dialog, ledger);
  assert.equal(csvDraft.kind,'csv');
  let preview = await clickAndMeasure(await ready(dialog, 'Preview worksheet'), 'preview');
  assert.equal(preview.valid, false);
  assert(preview.issues.some(issue => issue.code === 'missing_field' && issue.field === 'store'));
  assert.equal(await dialog.getByRole('button', { name:'Connect source',exact:true }).isDisabled(), true);
  await dialog.getByRole('combobox', {name:/Destination store/}).selectOption('5');
  preview = await clickAndMeasure(await ready(dialog, 'Validate mapping'), 'preview');
  assert.equal(preview.valid, true);
  assert.equal(preview.stats.unique_sku_count, 2);
  assert.equal(preview.stats.unique_container_count, 1);
  await dialog.getByRole('table', {name:'Spreadsheet preview',exact:true}).getByRole('cell',{name:'000042',exact:true}).waitFor();
  await screenshot('phase07b-csv-preview.png');
  const csvSource = await clickAndMeasure(await ready(dialog, 'Connect source'), 'connect');
  assert.equal(csvSource.kind, 'csv');
  await ledgerCard.getByText(ledger.name, { exact:true }).waitFor();
  assert.deepEqual((await (await json('GET','/api/workspace/shipments')).json()).shipments, []);
  ok('CSV file picker: preview showed leading zeros, unmapped required store blocked commit, explicit mapping validated, actual duplicate stats; ledger never became personal tracker');

  if (liveChat) {
    await page.getByRole('button',{name:'New Chat',exact:true}).click();
    const cases = [
      ['store','请仅查内部台账：列出北岸仓门店的商品和 SKU。'],
      ['contract','请查合同号 OCEAN-UAT-901 的商品明细。'],
      ['sku','请只查内部台账的 SKU 000042，保留前导零。'],
      ['container','请仅从公司台账查柜号 TGHU7523456 所对应的商品，不查询运输状态。'],
    ];
    for (const [dimension, prompt] of cases) {
      const response = await send(prompt, 'csv-ledger-' + dimension);
      assert(response.blocks.some(block => block.type==='products' && block.rows.some(row => row.sku==='000042')),
        dimension + ' retrieves actual CSV SKU with leading zeros');
      assert.equal(response.feishu_reads,0);
      assert.equal(response.safecube_requests,0);
      chatSessionId = response.session_id;
    }
    ok('Actual Qwen chat read the selected CSV by store, contract, SKU and container only');
    if (process.env.PHASE07B_AGENT_EDIT === '1') {
      const edit = await send('请更新出口台账中 SKU 000042 的数量为 21。只改这一条。', 'local-agent-edit');
      assert.equal(edit.status, 'ok');
      assert.match(edit.text, /v2/);
      const newRows = await send('请只查内部台账的 SKU 000042 的当前数量。', 'local-agent-edit-verification');
      assert(newRows.blocks.some(block => block.type==='products' && block.rows.some(row=>row.sku==='000042' && row.quantity===21)));
    }

    await nav('Data Sources');
  }

  await trackerCard.getByRole('button',{name:'Upload Spreadsheet',exact:true}).click();
  dialog = page.getByRole('dialog',{name:'Add Data Source'});
  const xlsxDraft = await upload(dialog, tracker, true);
  assert.equal(xlsxDraft.sheets.length, 2);
  await dialog.getByRole('combobox',{name:'Worksheet',exact:true}).selectOption({ label:'Personal Ops' });
  preview = await clickAndMeasure(await ready(dialog,'Preview worksheet'),'preview');
  assert.equal(preview.valid,true);
  assert.equal(preview.sheet_name, 'Personal Ops');
  assert.equal(preview.stats.unique_container_count,2);
  assert.equal(preview.sample[0][8], '2027-02-04T11:30:00');
  const trackerSource = await clickAndMeasure(await ready(dialog,'Connect source'),'connect');
  assert.equal(trackerSource.kind,'xlsx');
  await trackerCard.getByText('Personal Ops',{exact:true}).waitFor();
  await screenshot('phase07b-data-sources.png');
  ok('XLSX drag upload: selected second worksheet, normalized formatted Excel dates, connected independently from CSV');

  await nav('Shipments');
  await page.getByRole('button',{name:'MSCU8307701',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'TGHU7523456',exact:true}).count(),0);
  await nav('Vessels');
  const scope = page.getByRole('combobox',{name:'Vessel lookup scope',exact:true});
  if (await scope.count()) await scope.selectOption('personal');
  const personalFinder = page.getByRole('combobox',{name:'Personal container for vessel lookup',exact:true});
  await personalFinder.locator('option[value="MSCU8307701"]').waitFor({state:'attached'});
  assert.equal(await personalFinder.locator('option[value="TGHU7523456"]').count(),0);
  await nav('Monitoring');
  await page.getByRole('button',{name:'MSCU8307701',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'TGHU7523456',exact:true}).count(),0);
  ok('Shipments, Vessels and Monitoring are scoped to the selected personal tracker only');

  await nav('Data Sources');
  await trackerCard.getByRole('button',{name:'Edit',exact:true}).click();
  dialog = page.getByRole('dialog',{name:'Edit spreadsheet'});
  await dialog.getByRole('combobox',{name:'Field',exact:true}).selectOption('eta');
  await dialog.getByLabel('New value',{exact:true}).fill('2027/02/09 14:00:00+08:00');
  await dialog.getByRole('button',{name:'Save new version',exact:true}).click();
  await page.getByText('A new version was saved.',{exact:false}).waitFor();
  const csvData = (await downloadBytes(trackerCard.getByRole('link',{name:'CSV',exact:true}))).toString('utf8');
  assert(csvData.includes('2027-02-09T14:00:00+08:00'));
  await trackerCard.getByRole('button',{name:'Filtered export',exact:true}).click();
  dialog = page.getByRole('dialog',{name:'Export selected rows'});
  await dialog.getByLabel('Spreadsheet rows (header is row 1)',{exact:true}).fill('2');
  const filtered = await downloadBytes(dialog.getByRole('button',{name:'Download selected rows',exact:true}));
  const filteredBody = filtered.subarray(0,2).toString() === 'PK'
    ? execFileSync(testPython, ['-c', "from io import BytesIO; import sys; from openpyxl import load_workbook; f=load_workbook(BytesIO(sys.stdin.buffer.read()),read_only=True); print(list(f.active.values)); f.close()"], {input:filtered}).toString('utf8')
    : filtered.toString('utf8');
  assert(filteredBody.includes('MSCU8307701'));
  assert(!filteredBody.includes('MSCU8307702'));
  const originalBytes = await downloadBytes(trackerCard.getByRole('link',{name:'Original',exact:true}));
  assert.deepEqual(originalBytes, tracker.buffer, 'Unchanged original retained exactly');
  ok('Local edit saves a separate version; downloaded CSV has edited ETA, filtered export includes only chosen row, original XLSX bytes remain intact');

  secondContext = await browser.newContext();
  await secondContext.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');});
  const secondPage = await secondContext.newPage();
  await secondPage.goto(base);
  assert.deepEqual((await state(secondContext)).sources, []);
  const otherDownload = await json('GET', '/api/data-sources/' + trackerSource.id + '/download?original=true',undefined,secondContext);
  assert.equal(otherDownload.status(),404);
  const otherDraft = await json('POST','/api/data-sources/preview',
    {draft_id:xlsxDraft.draft_id,sheet_id:xlsxDraft.sheets[1].id,purpose:'tracker'},secondContext);
  assert.equal(otherDraft.status(),404);
  if (chatSessionId) {
    const otherChat = await json('GET','/api/sessions/'+chatSessionId,undefined,secondContext);
    assert.equal(otherChat.status(),404);
  }
  ok('Second browser profile sees no files or business data and cannot download another profile’s original' +
    (chatSessionId?' or open its conversation':''));

  await ledgerCard.getByRole('button',{name:'Replace',exact:true}).click();
  dialog = page.getByRole('dialog',{name:'Replace data source'});
  await dialog.getByRole('button',{name:/Upload Spreadsheet/}).click();
  await upload(dialog,replacement);
  preview = await clickAndMeasure(await ready(dialog,'Preview worksheet'),'preview');
  assert.equal(preview.valid,true); assert.equal(preview.stats.ledger_row_count,1);
  const next = await clickAndMeasure(await ready(dialog,'Confirm replacement'),'connect');
  assert.notEqual(next.id,csvSource.id);
  assert.equal((await json('GET','/api/data-sources/'+csvSource.id+'/download')).status(),404);
  await ledgerCard.getByText(replacement.name,{exact:true}).waitFor();
  if (liveChat) {
    await page.getByRole('button',{name:'New Chat',exact:true}).click();
    const newQuery = await send('请从内部台账列出东岸仓门店的物料和 SKU。','replacement-ledger');
    assert(newQuery.blocks.some(block=>block.type==='products'&&block.rows.some(row=>row.sku==='000090')));
    assert(!newQuery.text.includes('000042'));
    await nav('Data Sources');
  }
  await trackerCard.getByRole('button',{name:'Disconnect',exact:true}).click();
  dialog = page.getByRole('dialog',{name:'Disconnect this data source?'});
  await dialog.getByRole('button',{name:'Disconnect',exact:true}).click();
  await trackerCard.getByText('Not connected',{exact:true}).waitFor();
  const finalInventory = await (await json('GET','/api/workspace/shipments')).json();
  assert.deepEqual(finalInventory.shipments,[]);
  assert.equal(finalInventory.status,'not_connected');
  assert.equal((await state()).sources.length,1);
  ok('Replacing ledger removes old file access, tracker disconnect leaves no previous rows, no shared-ledger fallback');
  assert.deepEqual(errors,[]);
  report.pass = true;
} catch (error) {
  console.error(error instanceof Error ? error.message : 'Phase 07B acceptance failure');
  process.exitCode = 1;
} finally {
  await secondContext?.close();
  await browser.close();
  console.log(JSON.stringify(report,null,2));
}
