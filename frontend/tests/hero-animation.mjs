// Local browser regression for the New Chat introduction. Model/session endpoints are all mocked.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';

const {chromium}=await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base=new URL(process.env.OCEANPILOT_HERO_URL || 'http://127.0.0.1:5187');
const output=process.env.OCEANPILOT_HERO_OUTPUT;
const browser=await chromium.launch({channel:'chrome',headless:true});
const result={pass:false,checks:[],originalDurationMs:13200,mockChatRequests:0,liveApiRequests:0};
const errors=[];
const defaultModel='qwen3.8-flash';
const alternativeModel='qwen-flash';
const sessionId='df26e591-230c-4ef4-a1af-f3ddbbbb1754';
const stamp='2026-12-02T12:50:00Z';
const question='测试首页动画播放时能否立即发送消息。';
const answer='这是本地浏览器测试用的模拟回复。';
const homeEn=/How can I help with\s*your shipments\?/;
const homeZh=/今天想查什么\s*运输信息？/;
const heroSelector='.welcome-brand .oceanpilot-animation';

let releaseChat;
const releaseReply=new Promise(resolve=>{releaseChat=resolve});

async function testContext(viewport,{mobile=false,reducedMotion='no-preference'}={}) {
  const context=await browser.newContext({viewport,isMobile:mobile,hasTouch:mobile,deviceScaleFactor:1,reducedMotion});
  await context.addInitScript(()=>localStorage.setItem('oceanpilot.locale','en-US'));
  let session;
  await context.route('**/*',async route=>{
    const request=route.request();
    const url=new URL(request.url());
    if(url.origin!==base.origin) {
      errors.push(`Blocked external request: ${url.origin}`);
      return route.abort();
    }
    if(!url.pathname.startsWith('/api/'))return route.continue();
    if(url.pathname==='/api/profile')return route.fulfill({status:204});
    if(url.pathname==='/api/data-sources') return route.fulfill({json:{feishu_enabled:false,sources:[],demo_enabled:false}});
    if(url.pathname==='/api/models')return route.fulfill({json:{default_model_id:defaultModel,
      models:[defaultModel,alternativeModel].map(id=>({id,model:id,provider:'fixture',verified:true}))}});
    if(url.pathname==='/api/sessions'&&request.method()==='GET')return route.fulfill({json:{sessions:session?[session]:[]}});
    if(url.pathname==='/api/sessions'&&request.method()==='POST'){
      assert.deepEqual(request.postDataJSON(),{model_id:alternativeModel,title:question});
      session={id:sessionId,title:question,model_id:alternativeModel,turn_count:0,busy:false,created_at:stamp,updated_at:stamp,turns:[]};
      return route.fulfill({json:session});
    }
    if(url.pathname===`/api/sessions/${sessionId}`)return route.fulfill({json:session});
    if(url.pathname==='/api/chat'&&request.method()==='POST'){
      assert.deepEqual(request.postDataJSON(),{session_id:sessionId,message:question,model_id:alternativeModel});
      result.mockChatRequests++;
      await releaseReply;
      session={...session,turn_count:1,turns:[{prompt:question,response:answer,model_id:alternativeModel,status:'ok',created_at:stamp}]};
      return route.fulfill({json:{session_id:sessionId,model_id:alternativeModel,status:'ok',text:answer,blocks:[],elapsed_ms:1}});
    }
    errors.push(`Unexpected intercepted local API: ${url.pathname}`);
    return route.abort();
  });
  const page=await context.newPage();
  page.on('pageerror',error=>errors.push(error.message));
  return {context,page};
}
async function screenshot(page,name){
  if(!output)return;
  await fs.mkdir(output,{recursive:true});
  // Disabling animations here would fast-forward the actual brand scene.
  await page.screenshot({path:path.join(output,name),animations:'allow'});
}
async function waitForTime(page, ms, max=15_000){
  await page.waitForFunction(({selector,minimum})=>{
    const host=document.querySelector(selector);
    const anim=host?.getAnimations({subtree:true}).find(a=>a.animationName==='opa-convoy');
    return anim?.playState==='running' && typeof anim.currentTime==='number' && anim.currentTime>=minimum;
  },{selector:heroSelector,minimum:ms},{timeout:max});
}
async function start(page,heading=homeEn){
  await page.getByRole('heading',{name:heading}).waitFor();
  await page.locator(heroSelector).waitFor({state:'visible'});
  await waitForTime(page,1,4000);
  const playback=await page.locator(heroSelector).evaluate(host=>{
    const convoy=host.querySelector('.opa__scene--active .opa__convoy');
    const anim=convoy?.getAnimations().find(a=>a.animationName==='opa-convoy');
    const timing=anim?.effect?.getTiming();
    if(anim)window.__heroCurrentAnimation=anim;
    return {
      duration:timing?.duration,
      iterations:timing?.iterations,
      currentTime:anim?.currentTime,
      motion:anim?.playState,
      transform:convoy?getComputedStyle(convoy).transform:null,
    };
  });
  assert.equal(playback.duration,result.originalDurationMs,'preserve the supplied animation duration');
  assert.equal(playback.iterations,1,'motion should not loop');
  assert.equal(playback.motion,'running');
  assert(playback.currentTime<2500,`new intro animation started late (${playback.currentTime}ms)`);
  return playback;
}
async function assertRest(page){
  await page.waitForFunction(selector=>{
    const host=document.querySelector(selector);
    const rest=host?.querySelector('.opa__rest');
    const style=rest&&getComputedStyle(rest);
    return host&&rest&&style&&rest.getBoundingClientRect().width>0&&style.display!=='none'&&
      style.visibility!=='hidden'&&Number(style.opacity)>0&&
      !host.getAnimations({subtree:true}).some(a=>a.playState==='running'||a.playState==='pending');
  },heroSelector,{timeout:17_000});
}
async function assertStaticBrand(page,selector){
  const asset=page.locator(selector);
  await asset.waitFor({state:'visible'});
  assert.equal(await asset.evaluate(e=>new URL(e.currentSrc).pathname),'/oceanpilot.svg');
  assert.equal(await asset.evaluate(e=>e.getAnimations().length),0);
}
async function theme(page){
  const decoration=await page.locator(heroSelector).evaluate(host=>{
    const outer=host.closest('.welcome-brand');
    return [host,outer].map(node=>{
      const css=getComputedStyle(node);
      return {background:css.backgroundColor,shadow:css.boxShadow,
        border:['Top','Right','Bottom','Left'].map(side=>css[`border${side}Width`]),
        controls:node.querySelectorAll('button,video,audio,[controls],input').length};
    });
  });
  for(const css of decoration){
    assert.equal(css.background,'rgba(0, 0, 0, 0)');
    assert.equal(css.shadow,'none');
    assert.deepEqual(css.border,['0px','0px','0px','0px']);
    assert.equal(css.controls,0);
  }
}
try{
  const {context,page}=await testContext({width:1440,height:950});
  await page.goto(base.href);
  const before=await start(page);
  await assertStaticBrand(page,'.brand .pilot-mark');
  await theme(page);
  assert.equal(await page.locator(heroSelector).evaluate(host=>getComputedStyle(host).pointerEvents),'none');
  for(const name of ['Locate a shipment','Look up cargo','Check arrival'])
    await page.getByRole('button',{name:new RegExp(name)}).waitFor();
  const modelMenu=page.getByRole('combobox',{name:'Chat model'});
  await modelMenu.selectOption(alternativeModel);
  assert(await page.locator(heroSelector).evaluate(host=>{
    const convoy=host.querySelector('.opa__scene--active .opa__convoy');
    return convoy?.getAnimations().includes(window.__heroCurrentAnimation);
  }),'changing the model should not recreate or reset playback');
  await waitForTime(page,2630);
  const timeBeforeLanguage=await page.locator(heroSelector).evaluate(host=>
    host.getAnimations({subtree:true}).find(a=>a.animationName==='opa-convoy').currentTime);
  await page.getByRole('button',{name:'Settings',exact:true}).click();
  assert.equal(await page.locator(heroSelector).isVisible(),false);
  await page.getByRole('combobox',{name:'Interface language',exact:true}).selectOption('zh-CN');
  await page.getByRole('heading',{name:'设置',exact:true}).waitFor();
  assert.equal(await page.locator(heroSelector).isVisible(),false);
  await page.getByRole('button',{name:'OceanPilot 首页',exact:true}).click();
  await page.getByRole('heading',{name:homeZh}).waitFor();
  const resumedTime=await page.locator(heroSelector).evaluate(host=>{
    const a=host.getAnimations({subtree:true}).find(a=>a.animationName==='opa-convoy');
    if(!a)return null;
    const delay=a.effect?.getTiming().delay;
    return typeof a.currentTime==='number'?a.currentTime-Math.min(delay??0,0):null;
  });
  assert(resumedTime===null||resumedTime>=timeBeforeLanguage-200,
    `updating language should resume or finish the existing intro rather than replaying it (${resumedTime} vs ${timeBeforeLanguage}ms)`);
  result.checks.push('Changing interface language in Settings and returning through the home brand preserves the intro run rather than starting it over.');

  await page.waitForFunction(({selector,minimum})=>{
    const a=document.querySelector(selector)?.getAnimations({subtree:true}).find(a=>a.animationName==='opa-convoy');
    return a?.playState==='running'&&typeof a.currentTime==='number'&&a.currentTime-Math.min(a.effect?.getTiming().delay??0,0)>=minimum;
  },{selector:heroSelector,minimum:6000},{timeout:10000});
  assert.notEqual(await page.locator(heroSelector).evaluate(host=>getComputedStyle(host.querySelector('.opa__scene--active .opa__convoy')).transform),
    before.transform,'the ship should visibly move along the original trajectory');
  await screenshot(page,'hero-animation-desktop.png');
  await assertRest(page);
  await screenshot(page,'hero-static-desktop.png');
  result.checks.push('Homepage starts once at original 13.2s timing, moves along its source trajectory and stops on the transparent static logo; switching the model preserves the animation instance.');

  await page.getByRole('button',{name:'新对话',exact:true}).click();
  await start(page,homeZh);
  await page.getByRole('combobox',{name:'对话模型'}).selectOption(alternativeModel);
  const composer=page.getByRole('textbox',{name:'向 OceanPilot 提问'});
  await composer.fill(question);
  await Promise.all([page.waitForRequest(request=>new URL(request.url()).pathname==='/api/chat'&&
    request.method()==='POST',{timeout:4000}),page.getByRole('button',{name:'发送消息',exact:true}).click()]);
  await page.locator(heroSelector).waitFor({state:'hidden',timeout:4000});
  await page.locator('.user-message').filter({hasText:question}).waitFor();
  releaseChat();
  await page.getByText(answer,{exact:true}).waitFor();
  await assertStaticBrand(page,'.assistant-label .pilot-mark');
  await page.getByRole('button',{name:'新对话',exact:true}).click();
  await start(page,homeZh);
  result.checks.push('New Chat starts a fresh intro; typing and sending during playback immediately hides it while a mocked chat reply is pending. Sidebar and assistant still use the static SVG.');

  await page.emulateMedia({reducedMotion:'reduce'});
  await assertRest(page);
  result.checks.push('Enabling reduced motion during playback stops immediately on the static mark.');
  await context.close();

  const {context:mobileContext,page:mobile}=await testContext({width:390,height:844},{mobile:true});
  await mobile.goto(base.href);
  await start(mobile);
  const mobileLayout=await mobile.locator(heroSelector).evaluate(host=>({width:host.getBoundingClientRect().width,
    scroll:document.documentElement.scrollWidth,viewport:innerWidth,
    heading:document.querySelector('.welcome h1')?.getBoundingClientRect().top,
    bottom:host.getBoundingClientRect().bottom}));
  assert(mobileLayout.width>90&&mobileLayout.width<=mobileLayout.viewport);
  assert(mobileLayout.scroll<=mobileLayout.viewport+1);
  assert(mobileLayout.heading>=mobileLayout.bottom);
  await mobile.getByRole('textbox',{name:'Ask OceanPilot'}).waitFor();
  await waitForTime(mobile,2400);
  await screenshot(mobile,'hero-animation-mobile.png');
  await mobileContext.close();
  result.checks.push('The original animation fits a 390px mobile viewport with the heading and composer still visible.');

  const {context:reduceContext,page:reduced}=await testContext({width:1440,height:950},{reducedMotion:'reduce'});
  await reduced.goto(base.href);
  await reduced.getByRole('heading',{name:homeEn}).waitFor();
  await assertRest(reduced);
  await reduced.getByRole('button',{name:'New Chat',exact:true}).click();
  await assertRest(reduced);
  await screenshot(reduced,'hero-reduced-motion-desktop.png');
  await reduceContext.close();
  result.checks.push('Reduced motion is respected at first load and after New Chat.');

  assert.equal(result.mockChatRequests,1);
  assert.deepEqual(errors,[]);
  result.pass=true;
}catch(error){
  console.error(error instanceof Error?error.message:error);
  process.exitCode=1;
}finally{
  releaseChat();
  console.log(JSON.stringify(result,null,2));
  await browser.close();
}
