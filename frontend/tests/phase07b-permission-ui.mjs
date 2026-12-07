// UI acceptance with an isolated mock Feishu state. No request reaches Feishu or a real write handler.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';

const {chromium} = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base = process.env.PHASE07B_URL || 'http://127.0.0.1:5182';
const out = process.env.PHASE07B_OUTPUT;
const namespace = '/api/data-sources';
const locale = process.env.PHASE07B_LOCALE === 'zh-CN' ? 'zh-CN' : 'en-US';
const zh = locale === 'zh-CN';
const copy = {
  nav: zh ? '工作区导航' : 'Workspaces', page: zh ? '数据源' : 'Data Sources',
  tracker: zh ? '集装箱追踪表' : 'Container Tracker', ledger: zh ? '出运台账' : 'Shipment Ledger',
  owner: zh ? '所有者' : 'Owner', collaborator: zh ? '协作者' : 'Collaborator',
  readOnly: zh ? '只读' : 'Read Only', propose: zh ? '发起修改提案' : 'Propose edit',
  entry: zh ? '发起飞书更新提案' : 'Propose Feishu update', container: zh ? '集装箱号' : 'Container number',
  newValue: zh ? '手动输入的新值' : 'Manual replacement value', review: zh ? '查看提案' : 'Review proposal',
  confirm: zh ? '确认飞书更新' : 'Review Feishu update', ownerVerified: zh ? '已核验的所有者' : 'Verified Owner',
  provenance: zh ? '用户手动提供的值（模拟）' : 'Manual value supplied by user (mock)',
  allow: zh ? '单次授权' : 'Allow Once', cancel: zh ? '取消' : 'Cancel',
  cancelled: zh ? '已取消提案。没有执行写入。' : 'Proposal cancelled. No write was performed.',
};
const browser = await chromium.launch({channel:'chrome',headless:true});
const context=await browser.newContext({viewport:{width:1440,height:1000},deviceScaleFactor:1});
await context.addInitScript(value=>{localStorage.setItem('oceanpilot.locale',value);},locale);
const page=await context.newPage();
const errors=[];
page.on('pageerror',e=>errors.push(e.name));
const fixture={
  id:'owner-source-fixture', purpose:'tracker', kind:'feishu', name:'Transit operations (mock document)', sheet_name:'Container schedule',
  status:'connected', owner_role:'owner', access:'read_only', connected_at:'2026-12-02T03:12:00Z',
  last_sync_at:'2026-12-02T03:18:00Z', stats:{container_count:3}, revision:1, active:true,
};
const collaborator={
  ...fixture,id:'collaborator-source-fixture',purpose:'ledger',name:'Team ledger (mock document)',sheet_name:'Dispatch rows',
  owner_role:'collaborator',stats:{item_rows:9,unique_sku_count:6,store_count:2,contract_count:4,container_count:3},
};
const proposal={
  id:'proposal-fixture',document_name:fixture.name,sheet_name:fixture.sheet_name,role:'owner',access:'read_only',
  container_number:'OPCU8123405',field:'eta',old_value:'2026-12-10T08:00:00+08:00',new_value:'2026-12-11T10:30:00+08:00',
  data_source:'Manual value supplied by user (mock)',data_updated_at:'2026-12-02T11:18:00+08:00',
  expires_at:new Date(Date.now()+5*60_000).toISOString(),requires_write_authorization:false,cell:'H7',
};
const result={purpose:'phase07b-mock-permission-ui',mock:true,locale,proposals:0,cancels:0,allows:0,provider_writes:0};
const mockState={feishu_enabled:true,sources:[collaborator,fixture],feishu:{configured:true,authorized:true,write_enabled:true},demo_enabled:false};
const controls=page.getByRole('article',{name:copy.tracker});
const team=page.getByRole('article',{name:copy.ledger});
try {
  await page.route('https://**',route=>route.abort());
  await page.route('**/api/profile',route=>route.fulfill({status:204}));
  await page.route('**/api/models',route=>route.fulfill({json:{default_model_id:'qwen3.8-flash',models:[{id:'qwen3.8-flash',model:'qwen3.8-flash',provider:'mock',verified:true}]}}));
  await page.route('**/api/sessions',route=>route.fulfill({json:{sessions:[]}}));
  await page.route('**/api/data-sources**',async route=>{
    const req=route.request(), endpoint=new URL(req.url()).pathname;
    if (endpoint===namespace && req.method()==='GET'){await route.fulfill({json:mockState});return;}
    if (endpoint===namespace+'/feishu/propose' && req.method()==='POST'){
      assert.deepEqual(req.postDataJSON(),{source_id:fixture.id,container_number:proposal.container_number,field:'eta',value:proposal.new_value});
      result.proposals++;await route.fulfill({json:proposal});return;
    }
    if (endpoint===namespace+'/proposals/'+proposal.id+'/decision'&&req.method()==='POST'){
      assert.deepEqual(req.postDataJSON(),{decision:'cancel'});
      result.cancels++;await route.fulfill({json:{status:'cancelled',detail:'Proposal cancelled. No write was performed.'}});return;
    }
    throw new Error('Unexpected data-source request in mock permission UI acceptance.');
  });
  await page.goto(base,{waitUntil:'domcontentloaded'});
  await page.getByRole('navigation',{name:copy.nav}).getByRole('button',{name:copy.page}).click();
  await controls.getByText(copy.owner,{exact:true}).waitFor();
  assert.equal(await page.locator('html').getAttribute('lang'),locale);
  await team.getByText(copy.collaborator,{exact:true}).waitFor();
  await controls.getByText(copy.readOnly,{exact:true}).waitFor();
  await team.getByText(copy.readOnly,{exact:true}).waitFor();
  assert.equal(await team.getByRole('button',{name:copy.propose}).count(),0);
  if(out){await fs.mkdir(out,{recursive:true});await page.screenshot({path:path.join(out,`phase07b-feishu-roles-mock${zh?'-zh-CN':''}.png`),animations:'disabled'});}
  await controls.getByRole('button',{name:copy.propose}).click();
  const entry=page.getByRole('dialog',{name:copy.entry});
  await entry.getByRole('textbox',{name:copy.container}).fill(proposal.container_number);
  await entry.getByRole('textbox',{name:copy.newValue}).fill(proposal.new_value);
  await entry.getByRole('button',{name:copy.review}).click();
  const confirm=page.getByRole('dialog',{name:copy.confirm});
  await confirm.getByText(copy.ownerVerified,{exact:true}).waitFor();
  for(const value of [proposal.document_name,proposal.sheet_name,proposal.container_number,proposal.old_value,proposal.new_value,copy.provenance]) {
    await confirm.getByText(value,{exact:true}).waitFor();
  }
  await confirm.getByText('ETA · H7',{exact:true}).waitFor();
  assert.equal(result.cancels,0);
  assert.equal(await confirm.getByRole('button',{name:copy.allow,exact:true}).count(),1);
  if(out)await page.screenshot({path:path.join(out,`phase07b-write-confirmation-mock${zh?'-zh-CN':''}.png`),animations:'disabled'});
  await confirm.getByRole('button',{name:copy.cancel,exact:true}).click();
  await page.getByText(copy.cancelled,{exact:true}).waitFor();
  assert.equal(result.proposals,1);
  assert.equal(result.cancels,1);
  assert.equal(result.allows,0);
  assert.deepEqual(errors,[]);
  result.passed=true;
} catch(e) {
  console.error(e instanceof Error?e.message:'Mock permission UI test failed');
  process.exitCode=1;
} finally {
  console.log(JSON.stringify(result,null,2));
  await browser.close();
}
