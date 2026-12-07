// Real two-language navigation + optional live direct chat and Sandbox regression.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
const {chromium}=await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base=process.env.OCEANPILOT_I18N_URL || 'http://127.0.0.1:5173';
const out=process.env.OCEANPILOT_I18N_OUTPUT;
const live=process.env.OCEANPILOT_I18N_LIVE==='1';
const browser=await chromium.launch({channel:'chrome',headless:true});
const context=await browser.newContext({baseURL:base, viewport:{width:1440,height:950}});
const page=await context.newPage();
const report={pass:false,checks:[],live:[]};
const errors=[];
page.on('pageerror',e=>errors.push(e.name));
const words={
 'zh-CN': {home:/今天想查什么\s*运输信息？/, nav:'工作区导航', settings:'设置', chat:'新对话', sidebar:'打开侧边栏', lang:'界面语言',
   pages:['运输管理','船舶追踪','船期监控','数据源'], input:'向 OceanPilot 提问', send:'发送消息', model:'对话模型', add:'添加数据源', upload:'上传表格'},
 'en-US': {home:/How can I help with\s*your shipments\?/, nav:'Workspaces', settings:'Settings', chat:'New Chat', sidebar:'Open sidebar',lang:'Interface language',
   pages:['Shipments','Vessels','Monitoring','Data Sources'],input:'Ask OceanPilot',send:'Send message',model:'Chat model',add:'Add Data Source', upload:'Upload Spreadsheet'},
};

async function capture(target,name) {
 if (out){await fs.mkdir(out,{recursive:true});await target.screenshot({path:path.join(out,name),animations:'disabled'});}
}
async function heading(target,name) { await target.getByRole('heading',{name,exact:typeof name==='string'}).first().waitFor(); }
async function clickNav(target,locale,name) {
 await target.getByRole('navigation',{name:words[locale].nav,exact:true}).getByRole('button',{name,exact:true}).click();
}
async function settings(target,locale){
 await target.getByRole('button',{name:words[locale].settings,exact:true}).click();
 await heading(target,words[locale].settings);
}
async function changeLanguage(from,to) {
 await settings(page,from);
 await page.getByRole('combobox',{name:words[from].lang,exact:true}).selectOption(to);
 await heading(page,words[to].settings);
 assert.equal(await page.getByRole('combobox',{name:words[to].lang,exact:true}).inputValue(),to);
 await page.waitForFunction(locale=>document.documentElement.lang===locale,to);
 assert.equal(await page.evaluate(()=>localStorage.getItem('oceanpilot.locale')),to);
}
async function layout(target,label) {
 assert(await target.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),label+' overflows viewport');
}
async function pages(target,locale) {
 const i=words[locale];
 for (const name of i.pages) { await clickNav(target,locale,name); await heading(target,name); await layout(target,name); }
 const capabilities=await (await target.request.get('/api/data-sources')).json();
 await target.getByRole('button',{name:capabilities.feishu_enabled===true?i.add:i.upload,exact:true}).first().click();
 const dialog=target.getByRole('dialog').first();
 await dialog.waitFor();
 assert.equal(await dialog.getByRole('heading',{name:i.add,exact:true}).count(),1);
 await target.keyboard.press('Escape');
 await dialog.waitFor({state:'hidden'});
}
async function send(target,locale,prompt) {
 const i=words[locale];
 const composer=target.getByRole('textbox',{name:i.input,exact:true});
 await composer.fill(prompt);
 const [response]=await Promise.all([
   target.waitForResponse(r=>new URL(r.url()).pathname==='/api/chat' &&
     r.request().method()==='POST' && r.request().postDataJSON()?.message===prompt,{timeout:125000}),
   target.getByRole('button',{name:i.send,exact:true}).click(),
 ]);
 const data=await response.json();
 assert.equal(response.status(),200,data?.error?.code || 'chat response');
 assert.equal(data.status,'ok');
 assert.equal(data.feishu_reads,0);
 assert.equal(data.model_id,'qwen3.8-flash');
 const messages=target.locator('.turn').filter({has:target.getByText(prompt,{exact:true}).and(target.locator('.user-message'))});
 await messages.locator('.op-response-text').waitFor({timeout:15000});
 return {data,messages};
}

try{
 await page.goto(base);
 await heading(page,words['zh-CN'].home);
 assert.equal(await page.locator('html').getAttribute('lang'),'zh-CN');
 await capture(page,'home-zh-CN.png');
 await pages(page,'zh-CN');
 await settings(page,'zh-CN');
 await capture(page,'settings-zh-CN.png');
 await page.getByRole('button',{name:words['zh-CN'].chat,exact:true}).click();
 const english='Answer in English: What does ETA stand for in shipping?';
 let original;
 if(live){
   const {data}=await send(page,'zh-CN',english);
   assert.match(data.text,/estimated time of arrival/i);
   assert.equal(data.safecube_requests,0);
   report.live.push('English response in Chinese UI, zero logistics requests');
   const sandbox='Please track official Sandbox container ZZZZ0000000, including its ETA, vessel position and transport timeline.';
   const {data:tracked,messages}=await send(page,'zh-CN',sandbox);
   assert.equal(tracked.safecube_requests,1);
   assert(tracked.blocks.some(b=>b.type==='ais'&&b.provenance.simulated&&b.ais_position));
   assert(tracked.blocks.some(b=>b.type==='timeline'&&b.events.length));
   const map=messages.locator('.leaflet-container');
   await map.waitFor(); await map.scrollIntoViewIfNeeded();
   assert.equal(await map.locator('.leaflet-control-zoom-in').count(),1);
   await capture(page,'sandbox-map-zh-CN.png');
   original={id:tracked.session_id,prompt:sandbox,text:tracked.text};
   report.live.push('Actual Safecube Sandbox map, timeline and ETA in Chinese UI');
 }
 await changeLanguage('zh-CN','en-US');
 await capture(page,'settings-en-US.png');
 await pages(page,'en-US');
 if(original){
   await page.getByRole('button',{name:'Recent Chats',exact:true}).click();
   await page.locator(`[data-session-id="${original.id}"] .recent-open`).click();
   await page.getByRole('region',{name:'Interactive vessel and shipment map',exact:true}).waitFor({timeout:15000});
   assert.equal(await page.getByRole('button',{name:'Zoom in',exact:true}).count(),1);
   const detail=await (await context.request.get('/api/sessions/'+original.id)).json();
   assert.equal(detail.turns.find(t=>t.prompt===original.prompt).response,original.text);
   report.live.push('Existing Sandbox map relocalized in English without changing the reply');
 }
 await page.getByRole('button',{name:words['en-US'].chat,exact:true}).click();
 await heading(page,words['en-US'].home);
 await capture(page,'home-en-US.png');
 await page.reload();await heading(page,words['en-US'].home);
 assert.equal(await page.locator('html').getAttribute('lang'),'en-US');
 if(live){
   const {data}=await send(page,'en-US','请用简体中文回答：海运中 ETA 是什么意思？');
   assert.match(data.text,/预计|到达|到港/);
   assert.equal(data.safecube_requests,0);
   report.live.push('Chinese response in English UI, zero logistics requests');
 }
 await changeLanguage('en-US','zh-CN');
 await page.reload();await heading(page,words['zh-CN'].home);
 assert.equal(await page.locator('html').getAttribute('lang'),'zh-CN');
 report.checks.push('Fresh Chinese default, immediate EN/ZH switching, localStorage after reload, all desktop pages');
 // Code-based localized error test; this request is intentionally intercepted, not a backend failure.
 await page.route('**/api/models',route=>route.fulfill({status:503,json:{error:{code:'model_config_unavailable',message:'Do not show raw backend text.'}}}));
 await page.reload();
 await page.getByRole('alert').filter({hasText:'后端模型配置尚未就绪。'}).waitFor();
 await changeLanguage('zh-CN','en-US');
 await page.getByRole('alert').filter({hasText:'Backend model configuration is not ready.'}).waitFor();
 report.checks.push('Existing error immediately relocalized without raw backend message');
 await page.unroute('**/api/models');
 const mobile=await browser.newContext({baseURL:base,viewport:{width:390,height:844},isMobile:true,hasTouch:true});
 const mobilePage=await mobile.newPage();
 mobilePage.on('pageerror',e=>errors.push(e.name));
 await mobilePage.goto(base);
 await heading(mobilePage,words['zh-CN'].home);
 for(const name of words['zh-CN'].pages){
   await mobilePage.getByRole('button',{name:words['zh-CN'].sidebar,exact:true}).click();
   await clickNav(mobilePage,'zh-CN',name); await heading(mobilePage,name); await layout(mobilePage,name);
 }
 await mobilePage.getByRole('button',{name:words['zh-CN'].sidebar,exact:true}).click();
 await settings(mobilePage,'zh-CN');
 await mobilePage.getByRole('combobox',{name:words['zh-CN'].lang}).selectOption('en-US');
 await heading(mobilePage,words['en-US'].settings);
 for(const name of words['en-US'].pages){
   await mobilePage.getByRole('button',{name:words['en-US'].sidebar,exact:true}).click();
   await clickNav(mobilePage,'en-US',name); await heading(mobilePage,name); await layout(mobilePage,name);
 }
 await mobile.close();
 assert.deepEqual(errors,[]);
 report.checks.push('390 px mobile sidebar and all workspaces in both languages, no document overflow or browser errors');
 report.pass=true;
}catch(error){
 console.error(error instanceof Error ? error.message : 'Localization validation failed');
 if(out)await capture(page,'i18n-diagnostic.png');
 process.exitCode=1;
}finally{
 console.log(JSON.stringify(report,null,2));
 await browser.close();
}
