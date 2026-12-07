/** Browser acceptance for OceanPilot outcome-driven querying.
 * Run against an isolated FastAPI and built Vite preview; never use the open app.
 * No upload from disk: both business sources are synthetic CSVs kept in memory.
 * Per-turn evidence is checked against the isolated Sandbox history when available.
 */
import assert from 'node:assert/strict'
import {mkdir, readFile, readdir, writeFile} from 'node:fs/promises'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'

const deps = process.env.OCEANPILOT_TEST_RUNTIME ??
  join(process.env.HOME ?? '', '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules')
const {chromium} = await import(process.env.PLAYWRIGHT_PACKAGE ?? pathToFileURL(join(deps, 'playwright/index.mjs')).href)
const base = new URL(process.env.OUTCOME_BROWSER_URL ?? '')
assert.match(base.origin, /^http:\/\/127\.0\.0\.1:\d+$/, 'Use an isolated local Vite URL.')
const mode = process.env.OUTCOME_BROWSER_MODE
assert(['mock', 'real'].includes(mode), 'Explicitly label the upstreams real or mock.')
const screenshots = process.env.OUTCOME_BROWSER_SCREENSHOTS
const isolatedState = process.env.OUTCOME_BROWSER_STATE
const selected = new Set((process.env.OUTCOME_BROWSER_SCENARIOS ?? 'eta,knowledge,mixed,products,visual').split(','))
const STORE = '北湾演示门店'
const BOX = 'ZZZZ0000000'
const DECOY_BOX = 'ZZZZ1000001'
const STALE_ETA = '2034-04-05'
const EXTERNAL_NAMES = /^(?:get_eta|track_container|track_associated_vessel|check_schedule_changes|track_workspace_containers|track_.*shipments|.*transport.*|.*safecube.*)$/
const LOCAL_QUERY_NAMES = /^(?:inspect_data_sources|query_records|search_records|aggregate_records|query_by_.*|lookup_.*|track_.*shipments|track_workspace_containers)$/
const cleanSecrets = str => str.replace(/\b(?:sk-[\w.-]{8,}|Bearer\s+[\w.-]{8,})/gi, '[redacted]')
const results = []
const errors = []
const browser = await chromium.launch({channel: 'chrome', headless: true})
let page
let previousHistoryCount = 0

function matchesDate(text, iso) {
  const [year, month, day] = iso.slice(0, 10).split('-').map(Number)
  const yyyy = String(year), mm = String(month).padStart(2, '0'), dd = String(day).padStart(2, '0')
  const named = new Intl.DateTimeFormat('en-US', {month:'long', timeZone:'UTC'})
    .format(new Date(Date.UTC(year, month - 1, day)))
  return text.includes(`${yyyy}-${mm}-${dd}`) || text.includes(`${yyyy}/${mm}/${dd}`) ||
    new RegExp(`${yyyy}\\s*年\\s*0?${month}\\s*月\\s*0?${day}\\s*(?:日|号)`).test(text) ||
    new RegExp(`${named.slice(0, 3)}[A-Za-z]*\\.?\\s+${day}(?:st|nd|rd|th)?[,]?\\s+${year}|\\b${day}\\s+${named.slice(0, 3)}[A-Za-z]*[,]?\\s+${year}`, 'i').test(text)
}

async function sampleActualEta(screenshotName, row, answer, turn) {
  const renderedFacts = answer.blocks.filter(b => b.type !== 'text')
  const mentioned = [answer.text, ...renderedFacts.map(b => [b.requested_number, b.container_number].filter(Boolean).join(' '))].join(' ')
  assert(mentioned.includes(BOX), 'Should resolve the target store to its actual imported public Sandbox number.')
  assert(!mentioned.includes(DECOY_BOX), 'Must not report another store’s number.')
  assert.equal(answer.safecube_requests, 1, 'One fresh Sandbox request for the matched box.')
  assert(answer.tools.some(x => EXTERNAL_NAMES.test(x.name) && x.status === 'ok'), 'Expect a successful transport tool.')
  assert.match(answer.text + await turn.innerText(), /sandbox|沙盒|模拟/i)
  assert(!answer.text.includes(STALE_ETA) || /台账|ledger|saved|recorded/i.test(answer.text),
    'The imported stale estimate may be mentioned only as separately labeled ledger data.')
  if (!isolatedState) return
  const profiles = (await readdir(isolatedState, {withFileTypes: true})).filter(item => item.isDirectory())
  assert.equal(profiles.length, 1, 'Inspect only one newly created isolated profile.')
  const folder = join(isolatedState, profiles[0].name)
  const names = (await readdir(folder)).filter(name => /^eta-[\w-]+\.json$/.test(name))
  const persisted = (await Promise.all(names.map(async name =>
    JSON.parse(await readFile(join(folder, name), 'utf8')).observations))).flat()
  const snapshots = persisted.filter(x => x.query_number === BOX && x.simulated === true &&
    x.data_status === 'ok' && typeof x.eta?.time === 'string')
  row.sandbox_eta_observations = snapshots.length
  assert(snapshots.length > previousHistoryCount, 'Check fresh upstream result in isolated ETA history, not static or old text.')
  previousHistoryCount = snapshots.length
  const observation = snapshots.sort((a,b) => a.queried_at.localeCompare(b.queried_at)).at(-1)
  row.sandbox_eta = observation.eta.time
  assert(!persisted.some(x => x.query_number === DECOY_BOX), 'The decoy was never queried.')
  assert(answer.blocks.some(block => block.type === 'container' && block.eta?.time === observation.eta.time) ||
    matchesDate(answer.text, observation.eta.time), `Visible ETA should match latest Sandbox observation (${observation.eta.time}).`)
  if (screenshots) await page.screenshot({path: join(screenshots, screenshotName), animations: 'disabled'})
}

try {
  if (screenshots) await mkdir(screenshots, {recursive: true})
  const context = await browser.newContext({baseURL: base.origin, reducedMotion: 'reduce',
    viewport: {width: 1440, height: 1060}})
  await context.route('**/*', route => new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort())
  await context.addInitScript(() => localStorage.setItem('oceanpilot.locale', 'zh-CN'))
  page = await context.newPage()
  page.setDefaultTimeout(20000)
  const pageErrors = []
  page.on('pageerror', error => pageErrors.push(cleanSecrets(error.message)))
  const req = async (path, opts) => {
    const reply = await context.request.fetch(path, opts)
    assert.equal(reply.status(), 200, `${path} HTTP ${reply.status()}: ${cleanSecrets((await reply.text()).slice(0, 2000))}`)
    return reply.json()
  }
  assert.equal((await context.request.get('/api/profile')).status(), 204)
  assert.deepEqual((await req('/api/data-sources')).sources, [], 'Start with a truly empty isolated workspace.')

  async function addCsv(file, purpose, rows) {
    const draft = await req('/api/data-sources/upload', {method:'POST', headers:{
      'content-type': 'application/octet-stream', 'x-filename': file,
    }, data: Buffer.from(rows.join('\n') + '\n', 'utf8')})
    const selectedSheet = {draft_id:draft.draft_id, sheet_id:draft.sheets[0].id, purpose}
    assert.equal((await req('/api/data-sources/preview', {method:'POST', data:selectedSheet})).valid, true)
    await req('/api/data-sources/connect', {method:'POST', data:selectedSheet})
  }

  // Stress the source-row/entity distinction without changing the other acceptance fixtures.
  await addCsv('outcome-ledger-synthetic.csv', 'ledger', selected.has('container-grain') ? [
    'SKU,Product Name,Qty,Store Name,Container No.,POL,POD',
    ...Array.from({length:170}, (_,i) => [String(i).padStart(5,'0'), 'Synthetic cargo', 1,
      i % 2 ? STORE : '南湾演示门店', i % 2 ? BOX : DECOY_BOX, 'Shanghai', i % 2 ? 'Boston' : 'Seattle'].join(',')),
  ] : [
    'SKU,Product Name,Qty,Unit,Contract No.,Store Name,Container No.',
    `000821,Fixture storage bin,6,CTN,OUTCOME-821,${STORE},${BOX}`,
    `000822,Fixture display tray,2,PCS,OUTCOME-821,${STORE},${BOX}`,
    `000994,Decoy storage bin,9,CTN,OTHER-994,南湾演示门店,${DECOY_BOX}`,
  ])
  await addCsv('outcome-tracker-synthetic.csv', 'tracker', [
    'Container No.,Voyage,Vessel Name,Contract No.,Store Name,ETA,Transport status',
    `${BOX},NOT-LIVE-821,Fixture Amber,OUTCOME-821,${STORE},${STALE_ETA},Planning`,
    `${DECOY_BOX},NOT-LIVE-994,Fixture Opal,OTHER-994,南湾演示门店,2034-04-15,Planning`,
  ])
  assert.deepEqual((await req('/api/data-sources')).sources.map(source => source.purpose).sort(), ['ledger','tracker'])
  await page.goto('/')
  await page.getByRole('textbox', {name:'向 OceanPilot 提问'}).waitFor()

  async function scenario(label, prompt, verify) {
    if (!selected.has(label)) return
    const row = {label, prompt}
    results.push(row)
    try {
      await page.getByRole('textbox', {name:'向 OceanPilot 提问'}).fill(prompt)
      const next = page.waitForResponse(res => new URL(res.url()).pathname === '/api/chat' &&
        res.request().method() === 'POST', {timeout: 130000})
      await page.getByRole('button', {name:/^发送消息/}).click()
      const response = await next
      row.http_status = response.status()
      const answer = await response.json()
      Object.assign(row, {status:answer.status, code:answer.error?.code, text:cleanSecrets(answer.text ?? ''),
        blocks:answer.blocks?.map(x => x.type), tools:answer.tools, llm_requests:answer.llm_requests,
        safecube_requests:answer.safecube_requests, feishu_reads:answer.feishu_reads,
        usage:answer.usage, elapsed_ms:answer.elapsed_ms})
      assert.equal(response.status(), 200, answer.error?.message)
      if (mode === 'real') assert.equal(answer.model_id, 'qwen3.8-flash')
      assert.equal(answer.feishu_reads, 0)
      assert(!answer.proposal && !answer.tools.some(tool => /^edit_|mutat|write/i.test(tool.name)),
        'Read-only prompts must not create any proposal or invoke a write path.')
      const turn = page.locator('.turn').filter({has:page.getByText(prompt, {exact:true})})
      await turn.locator('.op-response-text').waitFor()
      await verify(row, answer, turn)
      row.outcome_verified = true
      assert.equal(answer.status, 'ok', 'The content checks passed, but the Agent did not consider the outcome complete.')
      row.accepted = true
    } catch (error) {
      row.accepted = false
      row.error = cleanSecrets(String(error.message))
      errors.push({label, error:row.error})
      if (screenshots) await page.screenshot({path: join(screenshots, `outcome-failed-${label}.png`),
        animations:'disabled'}).catch(() => {})
    }
  }

  await scenario('container-grain', '请给我现在所有集装箱的现状，包括起始港、目的港。', async (_row, answer, turn) => {
    const block = answer.blocks.find(b => b.type === 'records' && b.grain === 'container')
    assert(block, 'Expect a verified container-level table, not just model prose')
    assert.equal(block.matched_rows, 2)
    for (const key of ['container_number','port_of_loading','port_of_discharge','transport_status','eta_latest','data_updated_at'])
      assert(block.columns.includes(key), key)
    assert(!/170|172/.test(answer.text), 'Do not present source line counts as container statistics')
    assert(!answer.blocks.some(b => b.type === 'products' || (b.type === 'records' && b.grain !== 'container')))
    const table = turn.getByRole('table', {name:'集装箱概览 · 台账'})
    assert.equal(await table.locator('tbody tr').count(), 2)
    for (const [box, port] of [[BOX,'Boston'],[DECOY_BOX,'Seattle']])
      assert((await table.getByRole('row').filter({hasText:box}).innerText()).includes(port))
    if (screenshots) await table.screenshot({path:join(screenshots,'container-grain.png')})
  })

  // Opt-in style acceptance: same visitor, unequal counts, synthetic data only.
  await scenario('directory', '请告知北湾演示门店和南湾演示门店的柜子记录。', async (row, answer, turn) => {
    const table = turn.getByRole('table')
    await table.waitFor()
    assert.equal(await table.getByRole('columnheader').count(), 2)
    assert.equal(await table.locator('tbody tr').count(), 2)
    for (const [store, box] of [[STORE, BOX], ['南湾演示门店', DECOY_BOX]]) {
      assert((await table.getByRole('row').filter({hasText: store}).innerText()).includes(box))
    }
    assert(!/Fixture|SKU|OUTCOME-|NOT-LIVE|container_number|disputed_container_count/i.test(await turn.innerText()))
    assert.equal(answer.safecube_requests, 0)
  })
  for (const [label, prompt, store, n] of [
    ['count', '请告知北湾演示门店有多少个不同的SKU。', STORE, 2],
    ['other', '很好，那另一个门店多少个SKU？', '南湾演示门店', 1],
  ]) await scenario(label, prompt, async (_row, answer, turn) => {
    assert.equal(answer.safecube_requests, 0)
    assert.deepEqual(answer.blocks.map(b => b.type), ['text'])
    assert(answer.text.includes(store) && answer.text.includes(String(n)))
    assert(!/000821|000822|000994|ZZZZ|distinct_count|matched_rows|数据源|记录行|Fixture/.test(answer.text))
    assert(answer.text.length < 50)
    if (screenshots) await turn.screenshot({path:join(screenshots, label+'.png'), animations:'disabled'})
  })
  if (selected.has('other') && selected.has('eta')) {
    await page.getByRole('button', {name:'新对话', exact:true}).click()
  }
  await scenario('eta', `帮我查一下${STORE}最新的 ETA 是什么时候？`, async (row, answer, turn) => {
    assert(answer.tools.some(x => LOCAL_QUERY_NAMES.test(x.name) && x.status === 'ok'),
      'Since user did not provide a container, resolve the uploaded business relation.')
    await sampleActualEta('outcome-store-eta.png', row, answer, turn)
  })

  await scenario('knowledge', 'ETA 和 ETD 在海运中有什么区别？', async (row, answer, turn) => {
    assert.deepEqual(answer.tools, [], 'A general knowledge turn after a shipment turn uses zero business tools.')
    assert.equal(answer.safecube_requests, 0)
    assert.match(answer.text, /到港|抵达|到达|arrival/i)
    assert.match(answer.text, /离港|启航|离开|出发|departure/i)
    assert(!answer.text.includes(BOX) && !answer.text.includes(STORE))
    if (screenshots) await turn.screenshot({path:join(screenshots, 'outcome-knowledge.png'), animations:'disabled'})
  })

  await scenario('mixed', 'What does ETA mean, and what is the latest ETA for this same store’s container? Reply in English.',
    async (row, answer, turn) => {
      assert.match(answer.text, /estimated time of arrival|estimated (?:arrival|time .*arriv)|expect.*arriv/i)
      await sampleActualEta('outcome-mixed-eta.png', row, answer, turn)
    })

  await scenario('products', `请用商品明细表列出${STORE}的货，包含合同号、目的门店、SKU 和数量。`, async (row, answer, turn) => {
    assert.equal(answer.safecube_requests, 0)
    assert.deepEqual(row.blocks, ['text','products'])
    const table = turn.getByRole('table', {name:'商品明细'})
    await table.waitFor()
    for (const expected of ['000821','000822','OUTCOME-821',STORE,'Fixture storage bin','Fixture display tray'])
      assert((await table.innerText()).includes(expected), expected)
    assert(!(await table.innerText()).includes('000994'))
    await turn.getByText('查看表格来源', {exact:true}).click()
    await turn.getByText(/outcome-ledger-synthetic\.csv · .* · 第 2 行/).waitFor()
    if (screenshots) await turn.screenshot({path:join(screenshots, 'outcome-product-provenance.png'), animations:'disabled'})
  })

  await scenario('visual', `把${STORE}柜子的船位地图和运输时间轴都展示一下，标明数据来源。`, async (row, answer, turn) => {
    assert.equal(answer.safecube_requests, 1, 'Map and timeline should reuse one upstream snapshot.')
    const map = answer.blocks.find(x => x.type === 'ais')
    const timeline = answer.blocks.find(x => x.type === 'timeline')
    assert.equal(map?.provenance.simulated, true)
    assert.equal(timeline?.provenance.simulated, true)
    assert(map.ais_position || map.container_position || map.route_segments.length)
    assert(timeline.events.length)
    await turn.locator('.leaflet-container').waitFor()
    await turn.getByRole('region', {name:'运输时间轴'}).waitFor()
    if (screenshots) await turn.screenshot({path:join(screenshots, 'outcome-map-and-timeline.png'), animations:'disabled'})
  })
  assert.deepEqual(pageErrors, [])
  assert.equal(errors.length, 0, JSON.stringify(errors, null, 2))
} finally {
  const complete = JSON.stringify({browser:'Chrome', mode, results, errors}, null, 2)
  if (screenshots) await writeFile(join(screenshots, 'outcome-acceptance.json'), complete)
  console.log(complete)
  await browser.close()
}
