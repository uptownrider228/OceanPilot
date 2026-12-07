// Browser E2E. Uses the real localhost backend (one explicit Sandbox fetch), except the labeled network-failure case.
import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'

const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright')
const baseURL = process.env.OCEANPILOT_URL || 'http://127.0.0.1:5173'
const screenshotDir = process.env.OCEANPILOT_WORKSPACE_SCREENSHOTS
const timeouts = { timeout: 18_000 }
const browser = await chromium.launch({ channel: 'chrome', headless: true, ...timeouts })
const report = { passed: [], safecube_requests: 0 }
const pageErrors = []
const pathIs = (response, pathname, method = 'GET') => new URL(response.url()).pathname === pathname && response.request().method() === method

function watch(page) {
  page.on('pageerror', error => pageErrors.push(error.message))
  page.setDefaultTimeout(timeouts.timeout)
  return page
}
const page = watch(await browser.newPage({ baseURL, viewport: { width: 1440, height: 1000 } }))
await page.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');})
const nav = page.getByRole('navigation', { name: 'Workspaces' })
async function screenshot(name) {
  if (!screenshotDir) return
  await mkdir(screenshotDir, { recursive: true })
  await page.screenshot({ path: join(screenshotDir, `${name}.png`), animations: 'disabled', ...timeouts })
}

try {
  await page.goto('/', { waitUntil: 'domcontentloaded', ...timeouts })
  const inventoryResponse = page.waitForResponse(response => pathIs(response, '/api/workspace/shipments'), timeouts)
  await nav.getByRole('button', { name: 'Shipments', exact: true }).click()
  await page.getByRole('heading', { name: 'Shipments', exact: true }).waitFor()
  const inventoryReply = await inventoryResponse
  assert.equal(inventoryReply.status(), 200)
  const inventory = await inventoryReply.json()
  const rows = inventory.shipments
  assert(Array.isArray(rows))
  if (inventory.status === 'connected' && rows.length) {
    const table = page.getByRole('table')
    const sample = rows[0]
    const row = table.getByRole('button', { name: sample.container_number, exact: true })
    await row.waitFor()
    if (sample.transport_data_environment === 'sandbox') {
      assert.match(await row.locator('xpath=ancestor::tr').innerText(), /Sandbox/)
    }
    if (sample.transport_status) {
      await page.getByRole('combobox', { name: 'Filter by transport status' }).selectOption(sample.transport_status)
      assert.equal(await table.locator('tbody tr').count(), rows.filter(item => item.transport_status === sample.transport_status).length)
      await page.getByRole('combobox', { name: 'Filter by transport status' }).selectOption('')
    }
    await page.getByRole('searchbox', { name: 'Search shipments' }).fill('NO_TEST_MATCH_X_784')
    await page.getByRole('heading', { name: 'No matching containers' }).waitFor()
    await page.getByRole('searchbox', { name: 'Search shipments' }).fill(sample.container_number)
    await row.waitFor()
    await row.click()
    await page.getByRole('heading', { name: sample.container_number, exact: true }).waitFor()
    if (sample.sandbox_query_number) await page.getByRole('button', { name: 'Fetch Sandbox tracking' }).waitFor()
    await page.getByRole('searchbox', { name: 'Search shipments' }).fill('')
    await screenshot('shipments')
    report.passed.push(`Personal Feishu tracker: ${rows.length} actual rows, search/filter/details and explicit provenance`)
  } else {
    assert.equal(rows.length, 0, 'A missing/unavailable scope may not populate shared ledger rows.')
    const label = inventory.status === 'connected' ? 'No containers in the tracker' :
      inventory.status === 'not_connected' ? 'Personal tracker not connected' : 'Personal tracker unavailable'
    await page.getByRole('heading', { name: label }).waitFor()
    report.passed.push(`Personal scope ${inventory.status} displays truthful empty state without shared fallback`)
  }

  const initialSources = page.waitForResponse(response => pathIs(response, '/api/workspace/sources'), timeouts)
  await nav.getByRole('button', { name: 'Data Sources', exact: true }).click()
  const sourceReply = await initialSources
  assert.equal(sourceReply.status(), 200)
  const sources = (await sourceReply.json()).sources
  assert.equal(sources.length, 4)
  const cards = {
    shared_ledger: 'Shared Shipment Ledger', personal_tracker: 'Personal Container Tracker',
    excel_upload: 'Excel Upload', safecube: 'Safecube API',
  }
  const statuses = { connected: 'Connected', configured: 'Not yet verified', not_connected: 'Not connected', not_available: 'Not open', error: 'Check failed' }
  for (const source of sources) {
    assert(Object.hasOwn(cards, source.id), 'Source id is expected.')
    const card = page.getByRole('article').filter({ has: page.getByRole('heading', { name: cards[source.id], exact: true }) })
    await card.getByText(statuses[source.status], { exact: true }).waitFor()
    assert(!/\bsk-\S{8,}/.test(await card.innerText()), 'Credentials are not visible in sources.')
  }
  assert.equal(sources.find(source => source.id === 'excel_upload')?.status, 'not_available')
  report.passed.push('Data Sources: four actual server states; Excel correctly not open')
  await screenshot('data-sources')

  const monitorResponse = page.waitForResponse(response => pathIs(response, '/api/workspace/monitoring'), timeouts)
  await nav.getByRole('button', { name: 'Monitoring', exact: true }).click()
  const monitor = await (await monitorResponse).json()
  await page.getByRole('heading', { name: 'Monitoring', exact: true }).waitFor()
  assert.equal(monitor.monitor_running, false)
  await page.getByText('Manual refresh', { exact: true }).waitFor()
  assert(monitor.targets.every(target => rows.some(row => row.container_number === target.container_number)),
    'Default monitor scope cannot come from the shared ledger.')
  if (monitor.targets.length) {
    await page.getByRole('columnheader', { name: 'Previous ETA', exact: true }).waitFor()
    await page.getByRole('columnheader', { name: 'Last query', exact: true }).waitFor()
  } else {
    await page.getByRole('heading', { name: 'No monitoring targets', exact: true }).waitFor()
  }
  const example = 'ZZZZ0000000'
  const localHistoryReply = page.waitForResponse(response => pathIs(response, '/api/workspace/monitoring') &&
    new URL(response.url()).searchParams.get('sandbox_number') === example, timeouts)
  await page.locator('.op-work-form-hint').getByRole('button', { name: example, exact: true }).click()
  await page.getByRole('button', { name: 'View history', exact: true }).click()
  const localHistory = await (await localHistoryReply).json()
  assert.equal(localHistory.targets.length, 1)
  assert.equal(localHistory.targets[0].container_number, example)
  await page.getByText('Separate Sandbox example · Explicit query scope', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Refresh observation' }).waitFor()
  assert.equal(localHistory.monitor_running, false)
  report.passed.push('Monitoring: personal scope/read-only local history, separate explicit example, no background polling')
  await screenshot('monitoring')

  await nav.getByRole('button', { name: 'Vessels', exact: true }).click()
  const input = page.getByLabel('Sandbox container number')
  await input.fill('INVALIDSAMPLE')
  const rejected = page.waitForResponse(response => pathIs(response, '/api/workspace/tracking', 'POST'), timeouts)
  await page.getByRole('button', { name: 'Locate vessel' }).click()
  assert.equal((await rejected).status(), 422)
  await page.getByRole('alert').getByText(/Enter an official Safecube Sandbox test number/).waitFor()
  report.passed.push('Vessels: invalid Sandbox id rejected visibly with no provider call')

  // UI error exercise with a simulated network failure, never substituted for the live cases.
  const mobile = watch(await browser.newPage({ baseURL, viewport: { width: 390, height: 824 }, isMobile: true, hasTouch: true }))
  await mobile.addInitScript(()=>{localStorage.setItem('oceanpilot.locale','en-US');})
  await mobile.route('**/api/workspace/shipments', route => route.abort())
  await mobile.goto('/', { waitUntil: 'domcontentloaded', ...timeouts })
  await mobile.getByRole('button', { name: 'Open sidebar' }).click()
  await mobile.getByRole('navigation', { name: 'Workspaces' }).getByRole('button', { name: 'Shipments' }).click()
  await mobile.getByRole('heading', { name: 'Personal tracker unavailable' }).waitFor()
  await mobile.getByRole('alert').getByText(/local backend is unreachable/i).waitFor()
  assert(await mobile.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'Mobile page has no horizontal overflow.')
  await mobile.getByRole('button', { name: 'View data sources' }).click()
  await mobile.getByRole('heading', { name: 'Data Sources', exact: true }).waitFor()
  await mobile.close()
  report.passed.push('Mobile navigation and visible no-data/backend-offline state (network failure simulated)')

  if (process.env.OCEANPILOT_SKIP_VESSEL_FETCH !== '1') {
    await page.locator('.op-work-form-hint').getByRole('button', { name: example, exact: true }).click()
    const tracking = page.waitForResponse(response => pathIs(response, '/api/workspace/tracking', 'POST'), { timeout: 38_000 })
    await page.getByRole('button', { name: 'Locate vessel' }).click()
    const real = await tracking
    report.safecube_http_status = real.status()
    const result = await real.json()
    assert.equal(real.status(), 200, result.error?.code ?? 'Live vessel request should succeed.')
    assert.equal(result.safecube_requests, 1, 'Only one Safecube request should serve this workspace lookup.')
    report.safecube_requests = result.safecube_requests
    const ais = result.blocks.find(block => block.type === 'ais' && block.ais_position)
    assert(ais && ais.provenance.simulated, 'The official control sample should carry simulated AIS coordinates.')
    const map = page.getByRole('region', { name: 'Interactive vessel and shipment map' })
    await map.waitFor()
    await map.locator('.leaflet-control-zoom-in').click()
    const area = await map.boundingBox()
    assert(area)
    await page.mouse.move(area.x + area.width * .29, area.y + area.height * .35)
    await page.mouse.down()
    await page.mouse.move(area.x + area.width * .35, area.y + area.height * .41, { steps: 6 })
    await page.mouse.up()
    await page.getByRole('button', { name: 'Fit map to reported locations' }).click()
    const marker = map.locator('.leaflet-marker-icon.op-map-marker--ais').first()
    await marker.click()
    await map.locator('.leaflet-popup-content').getByText(/AIS vessel position/).waitFor()
    assert((await map.locator('.leaflet-popup-content').innerText()).includes(ais.vessel?.name ?? 'AIS vessel'))
    await screenshot('vessels')
    report.passed.push('Vessels: one live Safecube Sandbox query, interactive AIS marker/pop-up, zoom/drag/reset')
  }
  if (process.env.OCEANPILOT_TEST_MONITOR_REFRESH === '1' && rows.some(row => row.sandbox_query_number)) {
    await nav.getByRole('button', { name: 'Monitoring', exact: true }).click()
    const trackable = rows.find(row => row.sandbox_query_number)
    await page.getByRole('button', { name: trackable.container_number, exact: true }).click()
    const refreshed = page.waitForResponse(response => pathIs(response, '/api/workspace/monitoring/refresh', 'POST'), { timeout: 50_000 })
    await page.getByRole('button', { name: 'Refresh observation', exact: true }).click()
    const response = await refreshed
    assert.equal(response.status(), 200)
    const result = await response.json()
    assert.equal(result.safecube_requests, 1, 'Monitoring records ETA from the same tracking snapshot.')
    const history = result.blocks.find(block => block.type === 'eta_history')
    assert(history && history.observation_count > 0 && history.provenance.simulated)
    await page.getByRole('heading', {name:'ETA history', exact:true}).waitFor()
    await screenshot('monitoring-live-eta')
    report.safecube_requests += result.safecube_requests
    report.passed.push('Monitoring refresh: one actual Sandbox snapshot and an ETA observation saved locally')
  }
  assert.deepEqual(pageErrors, [], 'Browser has no uncaught client-side errors.')
} catch (error) {
  report.failed = error instanceof Error ? error.message : String(error)
  process.exitCode = 1
} finally {
  console.log(JSON.stringify(report, null, 2))
  await browser.close()
}
