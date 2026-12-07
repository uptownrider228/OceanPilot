// Six-turn UAT-001 acceptance. No interception, injected answers, or synthetic tool responses.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';

const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright');
const base = process.env.UAT001_URL || process.env.OCEANPILOT_URL || 'http://127.0.0.1:5173';
const output = process.env.UAT001_SCREENSHOTS;
const prompts = [
  'Hi, how are you doing?',
  '你是谁？',
  'ETA 和 ETD 有什么区别？',
  '帮我查一下波士顿门店的集装箱现在在哪里。',
  '这个柜子里面有哪些商品？',
  '好的，谢谢你。',
];
const blocked = new Set(['no_evidence', 'transport_unverified', 'tool_error', 'transport_excluded', 'llm_error']);
const fallback = /I have no verified logistics results?|no verified tracking result was retrieved|我还没有可核实的物流结果|本轮没有取得可核实的运输结果/i;
const summary = { pass: false, turns: [] };
const browser = await chromium.launch({ channel: 'chrome', headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });
await context.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');});
const page = await context.newPage();
const browserErrors = [];
page.on('pageerror', error => browserErrors.push(error.name));
const composer = page.getByRole('textbox', { name: 'Ask OceanPilot' });
const modelPicker = page.getByRole('combobox', { name: 'Chat model' });

async function saveScreenshot(name) {
  if (!output) return;
  await fs.mkdir(output, { recursive: true });
  await page.screenshot({ path: path.join(output, name), animations: 'disabled' });
}

async function send(prompt, index) {
  await composer.fill(prompt);
  const responsePromise = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/chat' &&
    response.request().method() === 'POST' &&
    response.request().postDataJSON()?.message === prompt,
  { timeout: 130_000 });
  const [response] = await Promise.all([
    responsePromise,
    page.getByRole('button', { name: 'Send message' }).click(),
  ]);
  const result = await response.json();
  if (!response.ok()) {
    // Limit diagnostics to the application's public error code and status.
    const code = /^[a-z0-9_]{1,64}$/.test(result?.error?.code || '') ? result.error.code : 'unknown';
    throw new Error(`Turn ${index}: HTTP ${response.status()}, code ${code}`);
  }
  summary.turns.push({
    turn: index,
    model: result.model_id,
    status: result.status,
    llm_requests: result.llm_requests,
    feishu_reads: result.feishu_reads,
    safecube_requests: result.safecube_requests,
    tools: result.tools.map(tool => tool.name),
    blocks: result.blocks.map(block => block.type),
  });
  assert(typeof result.text === 'string' && result.text.trim().length > 0, `Turn ${index}: reply is present`);
  assert(!blocked.has(result.status), `Turn ${index}: unexpectedly blocked`);
  assert.equal(result.model_id, 'qwen3.8-flash', `Turn ${index}: unchanged model`);
  const userMessage = page.getByText(prompt, { exact: true }).and(page.locator('.user-message'));
  const turn = page.getByRole('article').filter({ has: userMessage });
  await turn.locator('.assistant-message .op-response-text').waitFor({ timeout: 15_000 });
  return { result, turn };
}

function assertDirect(result, index) {
  assert.equal(result.feishu_reads, 0, `Turn ${index}: zero Feishu reads`);
  assert.equal(result.safecube_requests, 0, `Turn ${index}: zero Safecube requests`);
  assert.equal(result.tools.length, 0, `Turn ${index}: zero business tools executed`);
  assert(result.blocks.length > 0 && result.blocks.every(block => block.type === 'text'), `Turn ${index}: direct text only`);
  assert(!fallback.test(result.text), `Turn ${index}: no logistics-evidence fallback`);
}

try {
  await page.goto(base, { waitUntil: 'domcontentloaded' });
  await page.getByRole('heading', { name: /How can I help with\s*your shipments/ }).waitFor();
  await modelPicker.locator('option[value="qwen3.8-flash"]').waitFor({ state: 'attached' });
  assert.equal(await modelPicker.inputValue(), 'qwen3.8-flash', 'Default model is unchanged');

  let sessionId;
  const groundingIds = new Set();
  for (const [offset, prompt] of prompts.entries()) {
    const index = offset + 1;
    const { result, turn } = await send(prompt, index);
    assert(typeof result.session_id === 'string' && result.session_id, 'Backend returned a session ID');
    if (index === 1) sessionId = result.session_id;
    else assert.equal(result.session_id, sessionId, `Turn ${index}: same conversation`);

    if ([1, 2, 3, 6].includes(index)) assertDirect(result, index);
    if (index === 2) assert(/OceanPilot|海运物流|国际物流|international logistics|ocean freight/i.test(result.text),
      'Turn 2: identifies itself or its product role');
    if (index === 3) {
      assert(/\bETA\b/i.test(result.text) && /\bETD\b/i.test(result.text), 'Turn 3: addresses both terms');
      assert(/到达|到港|抵达|arrival/i.test(result.text) && /离港|离开|离境|出发|启程|departure/i.test(result.text),
        'Turn 3: distinguishes arrivals from departures');
    }
    if (index === 4) {
      assert(result.feishu_reads > 0, 'Turn 4: queried the ledger');
      assert.equal(result.safecube_requests, 1, 'Turn 4: exactly one Sandbox request for one container');
      assert(result.tools.length > 0, 'Turn 4: executed at least one business tool');
      const containers = result.blocks.filter(block => block.type === 'container');
      for (const block of containers) {
        for (const id of [block.requested_number, block.container_number, block.sandbox_query_number]) {
          if (id) groundingIds.add(id);
        }
      }
      assert(groundingIds.size > 0 && containers.some(block => block.provenance?.environment === 'sandbox' && block.provenance?.simulated),
        'Turn 4: container card with Sandbox provenance');
      assert(result.blocks.some(block => block.type === 'timeline' && block.events.length && block.provenance?.simulated),
        'Turn 4: shipment timeline with Sandbox provenance');
      const ais = result.blocks.find(block => block.type === 'ais' && block.ais_position);
      assert(ais?.provenance?.simulated &&
        Number.isFinite(ais.ais_position.latitude) && Number.isFinite(ais.ais_position.longitude) &&
        ais.route_segments.some(segment => segment.path.filter(Boolean).length >= 2),
      'Turn 4: valid simulated AIS coordinates and actual reference route coordinates');
      const map = turn.getByRole('region', { name: 'Interactive vessel and shipment map' }).first();
      await map.waitFor({ timeout: 15_000 });
      await map.locator('.op-map-marker--ais').first().waitFor();
      await map.scrollIntoViewIfNeeded();
      await saveScreenshot('uat001-04-live-map.png');
      assert(await turn.locator('ol[aria-label="Transport events"] > li').count() > 0, 'Turn 4: transport events rendered');
    }
    if (index === 5) {
      assert(result.feishu_reads > 0, 'Turn 5: read real ledger rows');
      assert.equal(result.safecube_requests, 0, 'Turn 5: no additional transport query');
      const rows = result.blocks
        .filter(block => block.type === 'products' && block.provenance?.environment === 'ledger')
        .flatMap(block => block.rows);
      assert(rows.length > 0, 'Turn 5: actual product rows returned');
      assert(rows.every(row => row.store?.includes('波士顿') && groundingIds.has(row.ledger_container_number)),
        'Turn 5: correctly resolves prior container and store');
      const table = turn.getByRole('table', { name: 'Product details', exact: true }).first();
      await table.waitFor({ timeout: 15_000 });
      assert(await table.locator('tbody tr').count() > 0, 'Turn 5: product table rendered');
      await table.scrollIntoViewIfNeeded();
      await saveScreenshot('uat001-05-live-products.png');
    }
    if (index === 6) await saveScreenshot('uat001-06-thanks.png');
  }

  const saved = await context.request.get(new URL('/api/sessions/' + sessionId, base).href);
  assert.equal(saved.status(), 200, 'Final conversation available in session API');
  assert.deepEqual((await saved.json()).turns.map(turn => turn.prompt), prompts, 'All six exact turns persisted in order');
  assert.deepEqual(browserErrors, [], 'No unhandled browser JS errors');
  summary.pass = true;
} catch (error) {
  // Never print raw API response bodies or preexisting sessions.
  console.error(error instanceof Error ? error.message : 'UAT-001 browser failure');
  process.exitCode = 1;
} finally {
  console.log(JSON.stringify(summary, null, 2));
  await browser.close();
}
