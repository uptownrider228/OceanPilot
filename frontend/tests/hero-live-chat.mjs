// Optional real check: only a neutral greeting; no transport or enterprise data.
import assert from 'node:assert/strict';
const {chromium} = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base=process.env.OCEANPILOT_HERO_URL || 'http://127.0.0.1:5187';
const browser=await chromium.launch({channel:'chrome',headless:true});
const report={pass:false,model:null,feishuReads:null,safecubeRequests:null};
try{
 const page=await browser.newPage({reducedMotion:'no-preference'});
 const requestText='Hi OceanPilot! Please say hello in English.';
 await page.goto(base);
 await page.locator('.welcome-brand [data-mode=once]').waitFor();
 const model=page.getByRole('combobox',{name:'对话模型',exact:true});
 await model.locator('option[value="qwen3.8-flash"]').waitFor({state:'attached'});
 const composer=page.getByRole('textbox',{name:'向 OceanPilot 提问',exact:true});
 await composer.fill(requestText);
 const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/chat'&&
   r.request().method()==='POST'&&r.request().postDataJSON()?.message===requestText,{timeout:125000});
 await page.getByRole('button',{name:'发送消息',exact:true}).click();
 await page.locator('.welcome-brand .oceanpilot-animation').waitFor({state:'hidden'});
 const arrived=await response;
 const data=await arrived.json();
 assert.equal(arrived.status(),200,data.error?.code??'chat response');
 assert.equal(data.status,'ok');
 assert.equal(data.model_id,'qwen3.8-flash');
 assert.equal(data.feishu_reads,0);
 assert.equal(data.safecube_requests,0);
 assert.match(data.text,/\b(?:hello|hi|greetings)\b/i);
 await page.locator('.assistant-message .op-response-text').waitFor();
 assert.match(await page.locator('.assistant-label img').getAttribute('src'),/oceanpilot\.svg$/);
 Object.assign(report,{pass:true,model:data.model_id,feishuReads:data.feishu_reads,safecubeRequests:data.safecube_requests});
}catch(error){
 console.error(error instanceof Error?error.message:'Live greeting validation failed');
 process.exitCode=1;
}finally{
 console.log(JSON.stringify(report,null,2));
 await browser.close();
}
