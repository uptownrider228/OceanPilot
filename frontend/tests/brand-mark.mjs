// UI-only brand regression. All API requests are intercepted to avoid business-data or model access.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';

const {chromium}=await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base=new URL(process.env.OCEANPILOT_BRAND_URL || 'http://127.0.0.1:5186');
const output=process.env.OCEANPILOT_BRAND_OUTPUT;
const browser=await chromium.launch({channel:'chrome',headless:true});
const result={pass:false,checks:[],mockChatRequests:0,liveApiRequests:0};
const errors=[];
const modelId='qwen3.8-flash';
const sessionId='c24534e8-1397-4adb-b3e8-988794a8d572';
const stamp='2026-12-02T11:59:00Z';
const question='Show the new OceanPilot brand mark.';
const answer='The OceanPilot brand mark is ready. This reply is a local UI fixture.';
const assetPath='/oceanpilot.svg';

async function testContext(viewport, mobile=false) {
  const context=await browser.newContext({viewport,isMobile:mobile,hasTouch:mobile,deviceScaleFactor:1,reducedMotion:'reduce'});
  await context.addInitScript(()=>localStorage.setItem('oceanpilot.locale','en-US'));
  let session;
  await context.route('**/*', async route=>{
    const request=route.request();
    const url=new URL(request.url());
    if (url.origin!==base.origin) return route.abort();
    if (!url.pathname.startsWith('/api/')) return route.continue();
    if (url.pathname==='/api/profile') return route.fulfill({status:204});
    if(url.pathname==='/api/data-sources') return route.fulfill({json:{feishu_enabled:false,sources:[],demo_enabled:false}});
    if (url.pathname==='/api/models') return route.fulfill({json:{default_model_id:modelId,models:[{id:modelId,model:modelId,provider:'fixture',verified:true}]}});
    if (url.pathname==='/api/sessions' && request.method()==='GET') return route.fulfill({json:{sessions:session?[session]:[]}});
    if (url.pathname==='/api/sessions' && request.method()==='POST'){
      assert.deepEqual(request.postDataJSON(),{model_id:modelId,title:question});
      session={id:sessionId,title:question,model_id:modelId,turn_count:0,busy:false,created_at:stamp,updated_at:stamp,turns:[]};
      return route.fulfill({json:session});
    }
    if (url.pathname===`/api/sessions/${sessionId}`) return route.fulfill({json:session});
    if (url.pathname==='/api/chat' && request.method()==='POST'){
      assert.deepEqual(request.postDataJSON(),{session_id:sessionId,message:question,model_id:modelId});
      result.mockChatRequests++;
      session={...session,turn_count:1,turns:[{prompt:question,response:answer,model_id:modelId,status:'ok',created_at:stamp}]};
      return route.fulfill({json:{session_id:sessionId,model_id:modelId,status:'ok',text:answer,blocks:[],elapsed_ms:1}});
    }
    errors.push(`Unexpected intercepted API route: ${url.pathname}`);
    return route.abort();
  });
  const page=await context.newPage();
  page.on('pageerror',error=>errors.push(error.message));
  return {context,page};
}
async function screenshot(page,name){
  if (!output) return;
  await fs.mkdir(output,{recursive:true});
  await page.screenshot({path:path.join(output,name),animations:'disabled'});
}
async function testMark(mark,size,pathLabel) {
  await mark.waitFor({state:'visible'});
  const image=mark.locator('xpath=self::img | .//img');
  assert.equal(await image.count(),1,`${pathLabel} needs one shared image`);
  await image.evaluate(img=>img.decode());
  const imageSource=await image.evaluate(img=>new URL(img.currentSrc).pathname);
  assert.equal(imageSource,assetPath,`${pathLabel} must use the same SVG as the favicon`);
  assert.equal(await image.getAttribute('alt'),'');
  const {width,height}=await mark.boundingBox();
  assert.equal(width,size,`${pathLabel} layout width`);
  assert.equal(height,size,`${pathLabel} layout height`);
  const styles=await mark.evaluate(outer=>{
    const img=outer instanceof HTMLImageElement?outer:outer.querySelector('img');
    return [outer,img].filter((item,i,items)=>items.indexOf(item)===i).map(node=>{
      const style=getComputedStyle(node);
      return {background:style.backgroundColor,shadow:style.boxShadow,filter:style.filter,
        border:['Top','Right','Bottom','Left'].map(edge=>style[`border${edge}Width`])};
    });
  });
  for (const item of styles){
    assert.equal(item.background,'rgba(0, 0, 0, 0)',`${pathLabel} background`);
    assert.equal(item.shadow,'none',`${pathLabel} shadow`);
    assert.equal(item.filter,'none',`${pathLabel} filter`);
    assert.deepEqual(item.border,['0px','0px','0px','0px'],`${pathLabel} borders`);
  }
}
const openHome=page=>page.getByRole('heading',{name:/How can I help with\s*your shipments\?/}).waitFor();
const visibleColors = color => color.match(/\d+/g)?.slice(0,3).map(Number) || [];
try {
  const {context,page}=await testContext({width:1440,height:950});
  await page.goto(base.href);
  await openHome(page);
  await page.getByRole('button',{name:'Expand sidebar',exact:true}).click();
  await testMark(page.locator('.brand .pilot-mark'),35,'expanded sidebar');
  const name=page.locator('.brand-name');
  assert.equal((await name.innerText()).replace(/\s/g,''),'OceanPilot');
  const ocean=name.locator('.brand-ocean'), pilot=name.locator('.brand-pilot');
  assert.equal(await ocean.innerText(),'Ocean');
  assert.equal(await pilot.innerText(),'Pilot');
  assert.deepEqual(visibleColors(await ocean.evaluate(el=>getComputedStyle(el).color)),[9,23,23]);
  assert.deepEqual(visibleColors(await pilot.evaluate(el=>getComputedStyle(el).color)),[32,128,141]);
  await page.locator('.welcome-brand .oceanpilot-animation[data-mode=static] .opa__rest').waitFor({state:'visible'});
  assert(!/OceanPilot/.test(await page.locator('.welcome-brand').innerText()),'welcome brand must not repeat the wordmark');
  await screenshot(page,'brand-home-desktop.png');
  result.checks.push('Expanded sidebar renders a split-color wordmark and the welcome motion fallback is a standalone static mark.');

  const icon=page.locator('head link[rel="icon"]');
  assert.equal(await icon.getAttribute('type'),'image/svg+xml');
  assert.equal(new URL(await icon.getAttribute('href'),base).pathname,assetPath);
  const svg=await page.evaluate(async file=>{
    const response=await fetch(file);
    const content=await response.text();
    const xml=new DOMParser().parseFromString(content,'image/svg+xml');
    const root=xml.documentElement;
    const image=new Image();image.src=file;await image.decode();
    const canvas=document.createElement('canvas');canvas.width=160;canvas.height=160;
    const ctx=canvas.getContext('2d',{willReadFrequently:true});
    ctx.drawImage(image,0,0,160,160);
    const {data}=ctx.getImageData(0,0,160,160);
    const alphas=[[0,0],[159,0],[0,159],[159,159]].map(([x,y])=>data[(y*160+x)*4+3]);
    let countInk=0,countTeal=0;
    for(let i=0;i<data.length;i+=4){
      const [r,g,b,a]=data.slice(i,i+4);
      if (a<245) continue;
      if (r===9&&g===23&&b===23) countInk++;
      if (r===32&&g===128&&b===141) countTeal++;
    }
    return {ok:response.ok,kind:root.localName,viewBox:root.getAttribute('viewBox'),
      vectorShapes:root.querySelectorAll('path,ellipse,circle,polygon,polyline,rect,line').length,
      externalContent:root.querySelectorAll('image,script,foreignObject,filter,animate,animateTransform').length,
      alphas,countInk,countTeal};
  },assetPath);
  assert(svg.ok);
  assert.equal(svg.kind,'svg');
  assert(svg.viewBox?.trim().split(/[\s,]+/).slice(2).every(value=>Number(value)>0),'SVG has a valid viewBox');
  assert(svg.vectorShapes>=3,'SVG must use vector geometry');
  assert.equal(svg.externalContent,0,'SVG has no raster embedding, filters, scripts or animation');
  assert.deepEqual(svg.alphas,[0,0,0,0],'SVG corners remain transparent');
  assert(svg.countInk>100&&svg.countTeal>100,'SVG contains visible ink and teal artwork');
  result.checks.push('Favicon references the same usable dual-color vector, with transparent corners and no embedded raster or animation.');

  await page.getByRole('button',{name:'Collapse sidebar',exact:true}).click();
  await testMark(page.locator('.brand .pilot-mark'),35,'collapsed sidebar');
  assert.equal(await name.isVisible(),false);
  await page.getByRole('button',{name:'Expand sidebar',exact:true}).click();
  assert.equal(await name.isVisible(),true);

  await page.getByRole('textbox',{name:'Ask OceanPilot'}).fill(question);
  await page.getByRole('button',{name:'Send message',exact:true}).click();
  await page.getByText(answer,{exact:true}).waitFor();
  await testMark(page.locator('.assistant-label .pilot-mark'),26,'assistant avatar');
  assert.equal(await page.locator('.assistant-label').getByText('OceanPilot',{exact:true}).count(),1);
  await screenshot(page,'brand-chat-fixture.png');
  await context.close();
  result.checks.push('Sidebar collapse restores the original wordmark behavior, and a mock chat reply uses the shared transparent avatar at the original size.');

  const {context:mobileContext,page:mobile}=await testContext({width:390,height:844},true);
  await mobile.goto(base.href);
  await openHome(mobile);
  await mobile.locator('.welcome-brand .oceanpilot-animation[data-mode=static] .opa__rest').waitFor({state:'visible'});
  await mobile.getByRole('button',{name:'Open sidebar',exact:true}).click();
  await testMark(mobile.locator('.brand .pilot-mark'),35,'mobile expanded sidebar');
  assert.equal(await mobile.locator('.brand-name').isVisible(),true);
  assert(await mobile.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1),'mobile UI must not overflow');
  await screenshot(mobile,'brand-sidebar-mobile.png');
  await mobileContext.close();
  result.checks.push('Mobile welcome and static sidebar remain visible without horizontal overflow.');

  assert.equal(result.mockChatRequests,1);
  assert.deepEqual(errors,[]);
  result.pass=true;
} catch(error) {
  console.error(error instanceof Error?error.message:error);
  process.exitCode=1;
} finally {
  console.log(JSON.stringify(result,null,2));
  await browser.close();
}
