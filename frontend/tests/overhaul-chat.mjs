/** Playwright acceptance through the real frontend/HTTP; never uses an existing profile.
 * Set OVERHAUL_BROWSER_URL to an isolated running Vite proxy. A local test app may
 * script provider calls; with a live backend this sends four chat turns to Qwen
 * and uses only the public Safecube Sandbox sample. No external browser traffic.
 */
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const deps = process.env.OCEANPILOT_TEST_RUNTIME ??
  join(process.env.HOME ?? '', '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules')
const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE ?? pathToFileURL(join(deps, 'playwright/index.mjs')).href)
const base = new URL(process.env.OVERHAUL_BROWSER_URL ?? '')
assert.match(base.origin, /^http:\/\/127\.0\.0\.1:\d+$/, 'Use the isolated local frontend.')
const mode = process.env.OVERHAUL_BROWSER_MODE
assert(['mock', 'real'].includes(mode), 'Label upstreams explicitly: OVERHAUL_BROWSER_MODE=mock or real.')
const screenshots = process.env.OVERHAUL_BROWSER_SCREENSHOTS
const results = []
const browser = await chromium.launch({ channel: 'chrome', headless: true })
let page
try {
  const context = await browser.newContext({ baseURL: base.origin, reducedMotion: 'reduce', viewport: {width: 1380, height: 1030} })
  await context.route('**/*', (route) => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort())
  await context.addInitScript(() => localStorage.setItem('oceanpilot.locale', 'en-US'))
  page = await context.newPage()
  page.setDefaultTimeout(20000)
  const pageErrors = []
  page.on('pageerror', (error) => pageErrors.push(error.message))
  async function request(path, options = {}) {
    const response = await context.request.fetch(path, options)
    assert.equal(response.status(), 200, `${path} HTTP ${response.status()}: ${await response.text()}`)
    return response.json()
  }
  assert.equal((await context.request.get('/api/profile')).status(), 204)
  assert.deepEqual((await request('/api/data-sources')).sources, [], 'All imports must be synthetic in a fresh profile.')
  const csv = 'SKU,Product Name,Qty,Unit,Contract No.,Store Name,Container No.\n' +
    '000070,Fixture Shelf,4,CTN,ACTUAL-91,Actual Harbour,ZZZZ0000000\n'
  const draft = await request('/api/data-sources/upload', {
    method: 'POST', headers: {'content-type': 'application/octet-stream', 'x-filename': 'overhaul-fixture.csv'},
    data: Buffer.from(csv),
  })
  const sheet = draft.sheets[0]
  const selection = {draft_id: draft.draft_id, sheet_id: sheet.id, purpose: 'ledger'}
  const preview = await request('/api/data-sources/preview', {method: 'POST', data: selection})
  assert.equal(preview.valid, true)
  await request('/api/data-sources/connect', {method: 'POST', data: selection})
  await page.goto('/')
  await page.getByRole('textbox', {name: 'Ask OceanPilot'}).waitFor()

  async function query(label, prompt) {
    const composer = page.getByRole('textbox', {name: 'Ask OceanPilot'})
    await composer.fill(prompt)
    const wait = page.waitForResponse((resp) => new URL(resp.url()).pathname === '/api/chat' &&
      resp.request().method() === 'POST', {timeout: 140000})
    await page.getByRole('button', {name: 'Send message', exact: true}).click()
    const response = await wait
    assert.equal(response.status(), 200, await response.text())
    const answer = await response.json()
    if (mode === 'real') assert.equal(answer.model_id, 'qwen3.8-flash')
    assert.equal(answer.feishu_reads, 0)
    const turn = page.locator('.turn').filter({has: page.getByText(prompt, {exact: true})})
    await turn.locator('.op-response-text').waitFor()
    const types = answer.blocks.map((block) => block.type)
    results.push({ label, status: answer.status, text: answer.text,
      blocks:types, tools:answer.tools, llm_requests:answer.llm_requests, usage:answer.usage,
      safecube_requests:answer.safecube_requests, elapsed_ms:answer.elapsed_ms })
    return {answer, turn, types}
  }
  async function capture(filename) {
    if (screenshots) {
      await mkdir(screenshots, {recursive: true})
      await page.screenshot({path:join(screenshots, filename), animations:'disabled'})
    }
  }
  const errors = []
  async function scenario(label, fn) {
    try {
      await fn()
    } catch (error) {
      errors.push({label, detail: error.message})
      const result = results.at(-1)
      if (result?.label.includes(label)) result.accepted = false
      await capture(`overhaul-failed-${label}.png`)
    }
  }
  await scenario('count', async () => {
    const result = await query('concise count', 'How many distinct containers are recorded for Actual Harbour? Give a short answer and no table.')
    assert.match(result.answer.text, /\b1\b/)
    assert.deepEqual(result.types, ['text'])
    assert.equal(result.answer.safecube_requests, 0)
    assert.equal(await result.turn.locator('.op-fact-card').count(), 0)
    await capture('overhaul-count.png')
  })

  await scenario('products', async () => {
    const result = await query('selective products', 'Show the product details for ACTUAL-91 in a product table, including SKU, quantity and destination store.')
    assert.deepEqual(result.types, ['text', 'products'])
    assert.equal(result.answer.safecube_requests, 0)
    let table = result.turn.getByRole('table', {name: 'Product details'})
    await table.waitFor()
    assert.match(await table.innerText(), /Fixture Shelf/)
    assert.match(await table.innerText(), /000070/)
    assert.match(await table.innerText(), /ACTUAL-91/)
    assert.match(await table.innerText(), /Actual Harbour/)
    await result.turn.getByText('Show spreadsheet references', {exact:true}).click()
    await result.turn.getByText(/overhaul-fixture\.csv · .* · Row 2/).waitFor()
    await capture('overhaul-product-provenance.png')
  })

  await scenario('map', async () => {
    const result = await query('selective map', 'Show only the associated vessel map for the public Sandbox container ZZZZ0000000; do not show its event timeline or cards.')
    assert.deepEqual(result.types, ['text', 'ais'])
    assert.equal(result.answer.safecube_requests, 1)
    assert.equal(result.answer.blocks[1].provenance.simulated, true)
    await result.turn.locator('.leaflet-container').waitFor()
    assert.equal(await result.turn.getByRole('region', {name:'Transport timeline'}).count(), 0)
    await capture('overhaul-map-only.png')
  })

  await scenario('timeline', async () => {
    const result = await query('selective timeline', 'Show the transport event timeline only for the same Sandbox container, without a map or shipment card.')
    assert.deepEqual(result.types, ['text', 'timeline'])
    assert(result.answer.safecube_requests <= 1)
    assert.equal(result.answer.blocks[1].provenance.simulated, true)
    await result.turn.getByRole('region', {name:'Transport timeline'}).waitFor()
    assert.equal(await result.turn.locator('.leaflet-container').count(), 0)
    await capture('overhaul-timeline-only.png')
  })

  if (errors.length) throw new Error(JSON.stringify(errors, null, 2))
  assert.deepEqual(pageErrors, [])
} catch (error) {
  if (screenshots && page) {
    await mkdir(screenshots, {recursive:true})
    await page.screenshot({path:join(screenshots, 'overhaul-first-failure.png'), animations:'disabled'}).catch(() => {})
  }
  throw error
} finally {
  console.log(JSON.stringify({browser:'Chrome', mode, results}, null, 2))
  await browser.close()
}
