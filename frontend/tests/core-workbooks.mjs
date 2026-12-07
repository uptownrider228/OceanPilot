/** Real Chrome + isolated FastAPI for the core multi-sheet import workflow.
 *
 * Synthetic workbooks only. No LLM, Feishu or external carrier request is
 * required. The opt-in public test-number lookup uses the app's Sandbox.
 * CORE_BROWSER_URL must be the frontend of an isolated test workspace.
 */
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const deps = process.env.OCEANPILOT_TEST_RUNTIME ??
  join(process.env.HOME ?? '', '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules');
const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE ?? pathToFileURL(join(deps,'playwright/index.mjs')).href);
const { Workbook, SpreadsheetFile } = await import(process.env.OCEANPILOT_ARTIFACT_TOOL ??
  pathToFileURL(join(deps,'@oai/artifact-tool/dist/artifact_tool.mjs')).href);
const base = new URL(process.env.CORE_BROWSER_URL ?? 'http://127.0.0.1:5184');
assert.match(base.origin,/^http:\/\/127\.0\.0\.1:\d+$/,'Use an isolated local frontend.');
const output=process.env.CORE_BROWSER_SCREENSHOTS;
const temp=await mkdtemp(join(tmpdir(),'oceanpilot-core-browser-'));
const checks=[];
const workbookStats={};
const liveTurns=[];
const fixture = {
  instructions: [['Notes for import'], ['This worksheet is not business data.']],
  tracker: [
    ['Container No.','Voyage','Vessel Name','Contract No.','Store ID','Store Name','ETA','Transport status'],
    ['ZZZZ0000000','R-42','Fixture Seabird','CORE-A','019','North Shore','2027-02-08','Booked'],
    ['ZZZZ9000002','R-43','Fixture Starling','CORE-B','020','West Harbour','2027-02-09','Planning'],
  ],
  primary: [
    ['目的门店','数量','SKU','门店号','合同号','柜号','数量单位','产品名称','货架偏好'],
    ['North Shore',4,'000042','019','CORE-A','ZZZZ0000000','CTN','Fixture Shelf','Top'],
    ['East Bay',3,'000044','021','CORE-C','ZZZZ9000003','PCS','Fixture Crate','Bottom'],
  ],
  supplemental: [
    ['Product Name','Store ID','Container No.','Qty','SKU','Unit','Contract No.'],
    ['Fixture Bolts','020','ZZZZ9000002',7,'000061','PCS','CORE-B'],
  ],
};
async function xlsx(name,sheets) {
  const book=Workbook.create();
  for(const [title,rows] of sheets) {
    const sheet=book.worksheets.add(title);
    const width=Math.max(...rows.map(row=>row.length));
    const columns=String.fromCharCode(64+width);
    sheet.getRange(`A1:${columns}${rows.length}`).values=rows.map(row=>[...row,...Array(width-row.length).fill(null)]);
  }
  const file=join(temp,name);
  await (await SpreadsheetFile.exportXlsx(book)).save(file);
  return {name,mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:await readFile(file)};
}
const original=await xlsx('core-inbound-workbook.xlsx',[
  ['Guide',fixture.instructions],['Carrier records',fixture.tracker],
  ['目的门店出运',fixture.primary],['Overflow products',fixture.supplemental],
]);
const revision=await xlsx('core-tracker-update.xlsx',[
  ['Renamed transport', [fixture.tracker[0],['ZZZZ9000008','R-91','Fixture Tern','CORE-Z','017','South Jetty','2027-03-08','Loaded']]],
]);
const invalid=await xlsx('core-invalid-replacement.xlsx',[['Notes only',fixture.instructions]]);
const browser=await chromium.launch({channel:'chrome',headless:true});
try {
  const ctx=await browser.newContext({baseURL:base.origin,viewport:{width:1440,height:1060},acceptDownloads:true});
  await ctx.route('**/*',route=>new URL(route.request().url()).origin===base.origin?route.continue():route.abort());
  await ctx.addInitScript(()=>localStorage.setItem('oceanpilot.locale','en-US'));
  const page=await ctx.newPage();
  page.setDefaultTimeout(16000);
  const errors=[];
  page.on('pageerror',err=>errors.push(err.message));
  const fetch=(endpoint,opts)=>ctx.request.fetch(endpoint,opts);
  const jsonOf=async endpoint=>{
    const response=await fetch(endpoint);
    assert.equal(response.status(),200,endpoint);
    return response.json();
  };
  const state=()=>jsonOf('/api/data-sources');
  const nav=name=>page.getByRole('button',{name,exact:true}).click();
  const card=name=>page.getByRole('article').filter({has:page.getByText(name,{exact:true})});
  async function screenshot(filename) {
    if(output){await mkdir(output,{recursive:true});await page.screenshot({path:join(output,filename),animations:'disabled'});}
  }
  function responseFor(endpoint,method='POST'){
    return page.waitForResponse(res=>new URL(res.url()).pathname===endpoint&&res.request().method()===method);
  }
  async function upload(file,dialog) {
    const waiting=responseFor('/api/data-sources/upload');
    await dialog.getByLabel('Choose spreadsheet file',{exact:true}).setInputFiles(file);
    const response=await waiting;
    assert.equal(response.status(),200);
    return response.json();
  }
  await page.goto('/');
  await nav('Data Sources');
  assert.deepEqual((await state()).sources,[]);
  assert.equal(await page.getByRole('button',{name:'Connect Feishu'}).count(),0);
  const feishu=await fetch('/api/data-sources/feishu/authorize',{method:'POST',data:{purpose:'read'}});
  assert.equal(feishu.status(),404);
  await page.getByRole('button',{name:'Upload Spreadsheet',exact:true}).first().click();
  let dialog=page.getByRole('dialog',{name:'Add Data Source'});
  const discovered=await upload(original,dialog);
  assert.deepEqual(discovered.sheets.map(s=>s.name),['Guide','Carrier records','目的门店出运','Overflow products']);
  assert.equal(discovered.sheets[0].business_suitable,false);
  assert.equal(discovered.sheets[1].row_count,2);
  assert.equal(discovered.sheets[2].suggested_purpose,'ledger');
  assert.equal(discovered.sheets[3].suggested_purpose,'ledger');
  assert(discovered.sheets[2].headers.includes('SKU'));
  for(const title of ['Carrier records','目的门店出运','Overflow products'])await dialog.getByRole('checkbox',{name:title,exact:true}).check();
  assert.equal(await dialog.getByRole('checkbox',{name:'Guide',exact:true}).isChecked(),false);
  const ledgerDiscovery=dialog.locator('.op-source-core-sheet').filter({has:page.getByRole('checkbox',{name:'目的门店出运',exact:true})});
  await ledgerDiscovery.getByText('Headers and sample data',{exact:true}).click();
  await ledgerDiscovery.getByText('000042',{exact:true}).waitFor();
  await screenshot('core-workbook-discovery.png');
  await dialog.getByRole('button',{name:'Review selected worksheets'}).click();
  await dialog.getByRole('button',{name:'目的门店出运',exact:true}).click();
  await dialog.getByRole('table',{name:'Spreadsheet preview',exact:true}).getByText('000042',{exact:true}).waitFor();
  await dialog.getByText('Unmapped columns',{exact:true}).click();
  await dialog.getByRole('checkbox',{name:/货架偏好/}).check();
  const unit=dialog.getByRole('combobox',{name:'Quantity unit',exact:true});
  const quantity=dialog.getByRole('combobox',{name:'Quantity',exact:true});
  const previous=await unit.inputValue();
  await unit.selectOption(await quantity.inputValue());
  let waiting=responseFor('/api/data-sources/preview');
  await dialog.getByRole('button',{name:'Validate mapping',exact:true}).click();
  let response=await waiting;
  assert.equal(response.status(),200);
  assert.equal((await response.json()).valid,false);
  assert(await dialog.getByRole('button',{name:'Import 3 worksheets'}).isDisabled());
  assert.deepEqual((await state()).sources,[]);
  await unit.selectOption(previous);
  waiting=responseFor('/api/data-sources/preview');
  await dialog.getByRole('button',{name:'Validate mapping',exact:true}).click();
  response=await waiting;
  assert.equal(response.status(),200);
  assert.equal((await response.json()).valid,true);
  await dialog.evaluate(node=>{node.scrollTop=0;});
  await screenshot('core-field-mapping.png');
  waiting=responseFor('/api/data-sources/connect-batch');
  await dialog.getByRole('button',{name:'Import 3 worksheets'}).click();
  response=await waiting;
  assert.equal(response.status(),200,await response.text());
  const committed=await response.json();
  assert.equal(committed.sources.length,3);
  assert.equal(new Set(committed.sources.map(x=>x.workbook_id)).size,1);
  await dialog.waitFor({state:'hidden'});
  for(const sheet of ['Carrier records','目的门店出运','Overflow products'])await card(sheet).waitFor();
  const listing=await state();
  assert.equal(listing.sources.length,3);
  assert.equal(listing.sources.filter(x=>x.purpose==='ledger').length,2);
  const ledgerDoc=listing.sources.find(s=>s.sheet_name==='目的门店出运');
  assert(ledgerDoc.fields.some(f=>f.key==='custom_8'&&f.original_header==='货架偏好'&&f.status==='available'));
  const initialTracker=listing.sources.find(s=>s.purpose==='tracker');
  assert.equal(initialTracker.stats.tracker_row_count,2);
  const files=await ctx.request.get(`/api/data-sources/${initialTracker.id}/download?original=true`);
  assert.equal(files.status(),200);
  assert.deepEqual(await files.body(),original.buffer);
  await card('目的门店出运').getByText(/mapped fields/).click();
  await card('目的门店出运').getByText(/货架偏好/).waitFor();
  await screenshot('core-sources-imported.png');
  checks.push('Real upload discovery, source fields, selectable business sheets, one atomic commit for two grains and three sheets, custom fields, untouched original');
  workbookStats.initial=listing.sources.map(s=>[s.sheet_name,s.purpose,s.stats.tracker_row_count??s.stats.ledger_row_count]);
  await nav('Shipments');
  await page.getByRole('button',{name:'ZZZZ0000000',exact:true}).waitFor();
  const shipments=await jsonOf('/api/workspace/shipments');
  assert.equal(shipments.shipments.length,3);
  assert.equal(new Set(shipments.shipments.map(x=>x.container_number)).size,3);
  if(process.env.CORE_BROWSER_CHAT==='1') {
    await nav('New Chat');
    for(const prompt of ['How many destination stores are there across these imported sheets?','How many containers do I have in the current workspace?']) {
      const box=page.getByRole('textbox',{name:'Ask OceanPilot'});
      await box.fill(prompt);
      const requested=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/chat'&&r.request().method()==='POST',{timeout:130000});
      await page.getByRole('button',{name:'Send message',exact:true}).click();
      const chat=await requested;
      assert.equal(chat.status(),200,await chat.text());
      const answer=await chat.json();
      assert.equal(answer.model_id,'qwen3.8-flash');
      assert.equal(answer.safecube_requests,0);
      assert.equal(answer.feishu_reads,0);
      assert(answer.tools.some(tool=>tool.name==='aggregate_records'&&tool.status==='ok'));
      assert.match(answer.text,/\b3\b/);
      liveTurns.push({prompt,model:answer.model_id,status:answer.status,text:answer.text,
        llm_requests:answer.llm_requests,safecube_requests:answer.safecube_requests,
        tools:answer.tools.map(({name,status})=>({name,status})),usage:answer.usage});
      await page.waitForFunction(text=>[...document.querySelectorAll('.turn')].some(turn=>
        turn.querySelector('.user-message')?.textContent===text&&turn.querySelector('.op-response-text')),prompt);
    }
    checks.push('Real configured Qwen3.8 Flash chose aggregate_records from the browser for cross-sheet store and container counts');
    await screenshot('core-browser-query.png');
  }
  if(process.env.CORE_BROWSER_SANDBOX==='1') {
    await nav('Vessels');
    await page.getByRole('textbox',{name:'Sandbox container number',exact:true}).fill('ZZZZ0000000');
    waiting=responseFor('/api/workspace/tracking');
    await page.getByRole('button',{name:'Locate vessel',exact:true}).click();
    response=await waiting;
    assert.equal(response.status(),200);
    const tracked=await response.json();
    assert.equal(tracked.safecube_requests,1);
    assert(tracked.blocks.some(block=>block.type==='ais'&&block.provenance.simulated));
    await page.locator('.leaflet-container').waitFor();
    await screenshot('core-sandbox-tracking.png');
    checks.push('Real Safecube Sandbox response and rendered vessel map for a public test number');
  }
  await nav('Data Sources');
  await card('Carrier records').getByRole('button',{name:'Replace',exact:true}).click();
  dialog=page.getByRole('dialog',{name:'Replace data source'});
  await upload(invalid,dialog);
  await dialog.getByRole('button',{name:'Preview worksheet',exact:true}).click();
  const errorNotice=dialog.getByRole('alert');
  await errorNotice.waitFor();
  assert(await dialog.getByRole('button',{name:'Confirm replacement',exact:true}).isDisabled());
  assert((await state()).sources.some(s=>s.id===initialTracker.id));
  await dialog.getByRole('button',{name:'Choose another file',exact:true}).click();
  await upload(revision,dialog);
  waiting=responseFor('/api/data-sources/preview');
  await dialog.getByRole('button',{name:'Preview worksheet',exact:true}).click();
  response=await waiting;
  assert.equal(response.status(),200);
  assert.equal((await response.json()).mapping_reused,true);
  await dialog.getByText(/Previous mapping reused/).waitFor();
  waiting=responseFor('/api/data-sources/connect-batch');
  await dialog.getByRole('button',{name:'Confirm replacement',exact:true}).click();
  response=await waiting;
  assert.equal(response.status(),200,await response.text());
  const after=await response.json();
  assert.equal(after.generation,committed.generation+1);
  await dialog.waitFor({state:'hidden'});
  assert(!(await state()).sources.some(s=>s.id===initialTracker.id));
  assert((await state()).sources.some(s=>s.id===ledgerDoc.id));
  assert.equal((await fetch(`/api/data-sources/${initialTracker.id}/download`)).status(),404);
  await card('Renamed transport').getByRole('button',{name:'Edit',exact:true}).click();
  dialog=page.getByRole('dialog',{name:'Edit spreadsheet'});
  await dialog.getByRole('combobox',{name:'Field',exact:true}).selectOption('eta');
  await dialog.getByLabel('New value',{exact:true}).fill('2027-03-14');
  await dialog.getByRole('button',{name:'Save new version',exact:true}).click();
  await dialog.waitFor({state:'hidden'});
  const nextTracker=after.sources[0];
  const modified=(await (await fetch(`/api/data-sources/${nextTracker.id}/download?format=csv`)).body()).toString('utf8');
  assert(modified.includes('2027-03-14'));
  const stillOriginal=await fetch(`/api/data-sources/${nextTracker.id}/download?original=true`);
  assert.deepEqual(await stillOriginal.body(),revision.buffer);
  const other=await browser.newContext({baseURL:base.origin});
  try {
    const isolated=await other.request.get('/api/data-sources');
    assert.deepEqual((await isolated.json()).sources,[]);
    assert.equal((await other.request.get(`/api/data-sources/${nextTracker.id}/download`)).status(),404);
  } finally {await other.close();}
  await card('Renamed transport').getByRole('button',{name:'Remove',exact:true}).click();
  dialog=page.getByRole('dialog',{name:'Remove this data source?'});
  await dialog.getByRole('button',{name:'Remove',exact:true}).click();
  await dialog.waitFor({state:'hidden'});
  assert.equal((await state()).sources.length,2);
  await page.getByRole('button',{name:'Upload Spreadsheet',exact:true}).first().click();
  dialog=page.getByRole('dialog',{name:'Add Data Source'});
  const csv={name:'core-single-tracker.csv',mimeType:'text/csv',buffer:Buffer.from('\ufeff柜号,目的门店,门店编号,运输状态\nZZZZ9000009,Fixture CSV,007,Booked\n')};
  const flat=await upload(csv,dialog);
  assert.equal(flat.sheets.length,1);
  assert.equal(flat.sheets[0].suggested_purpose,'tracker');
  await dialog.getByRole('button',{name:'Preview worksheet',exact:true}).click();
  await dialog.getByRole('table',{name:'Spreadsheet preview',exact:true}).getByText('007',{exact:true}).waitFor();
  waiting=responseFor('/api/data-sources/connect-batch');
  await dialog.getByRole('button',{name:'Import selected worksheet',exact:true}).click();
  response=await waiting;
  assert.equal(response.status(),200);
  await dialog.waitFor({state:'hidden'});
  assert.equal((await state()).sources.length,3);
  checks.push('Single-sheet CSV accepted alongside unrelated workbook sheets; Store ID leading zeros retained');
  assert.deepEqual(errors,[]);
  checks.push('Invalid replacement preserves old version, identical headers reuse mapping, successful replacement preserves sibling sheets, separate editable export, visitor isolation and removal');
  console.log(JSON.stringify({passed:true,checks,workbookStats,liveTurns},null,2));
  await ctx.close();
} finally {
  await browser.close();
  await rm(temp,{recursive:true,force:true});
}
