// Real local browser smoke: explicit demo isolation and real selected model, no new data providers.
import assert from 'node:assert/strict';
const {chromium}=await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base=process.env.PHASE07B_URL || 'http://127.0.0.1:5182';
const browser=await chromium.launch({channel:'chrome',headless:true});
const context=await browser.newContext({baseURL:base});
await context.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');});
const page=await context.newPage();
const report={pass:false,demo_scoped:false,model_switch:null};
try {
  await page.goto(base);
  await page.getByRole('heading',{name:/How can I help with/}).waitFor();
  await context.request.get('/api/profile');
  const api='/api/data-sources';
  const upload=await context.request.post(api+'/upload',{data:Buffer.from('Container Number,ETA\nTGHU7523456,2027-01-12T10:15:00+08:00\n'),
    headers:{'X-Filename':'fixture-tracker.csv','Content-Type':'application/octet-stream'}});
  assert.equal(upload.status(),200);
  const draft=await upload.json();
  const connected=await context.request.post(api+'/connect',{data:{draft_id:draft.draft_id,sheet_id:draft.sheets[0].id,purpose:'tracker'}});
  assert.equal(connected.status(),200);
  const getNumbers=async()=>(await (await context.request.get('/api/workspace/shipments')).json()).shipments.map(row=>row.container_number);
  assert.deepEqual(await getNumbers(),['TGHU7523456']);
  await page.getByRole('navigation',{name:'Workspaces'}).getByRole('button',{name:'Data Sources'}).click();
  await page.getByRole('button',{name:'Enable demo',exact:true}).click();
  await page.getByRole('button',{name:'Disable demo',exact:true}).waitFor();
  const demo=(await (await context.request.get(api)).json());
  assert(demo.demo_enabled && demo.sources.some(s=>s.kind==='csv' && s.active===false));
  assert((await getNumbers()).every(number=>number.startsWith('ZZZZ')));
  await page.getByRole('button',{name:'Disable demo',exact:true}).click();
  await page.getByRole('button',{name:'Enable demo',exact:true}).waitFor();
  assert.deepEqual(await getNumbers(),['TGHU7523456']);
  report.demo_scoped=true;
  await page.getByRole('button',{name:'New Chat',exact:true}).click();
  const picker=page.getByRole('combobox',{name:'Chat model'});
  assert.equal(await picker.inputValue(),'qwen3.8-flash');
  await picker.selectOption('qwen-flash');
  await page.getByRole('textbox',{name:'Ask OceanPilot'}).fill('Hello OceanPilot! Please greet me in one sentence.');
  const [answer]=await Promise.all([
    page.waitForResponse(response=>new URL(response.url()).pathname==='/api/chat' && response.request().method()==='POST',
      {timeout:125000}),
    page.getByRole('button',{name:'Send message'}).click(),
  ]);
  const data=await answer.json();
  assert.equal(answer.status(),200,data.error?.code ?? 'switch successful');
  assert.equal(data.model_id,'qwen-flash');
  assert.equal(data.status,'ok');
  assert.equal(data.feishu_reads+data.safecube_requests,0);
  await page.getByText(data.text,{exact:true}).waitFor();
  report.model_switch=data.model_id;
  report.pass=true;
} catch (error) {
  console.error(error instanceof Error ? error.message : 'Browser verification failed.');
  process.exitCode=1;
} finally {
  console.log(JSON.stringify(report,null,2));
  await browser.close();
}
