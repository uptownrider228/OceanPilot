// Local UI regression: navigation never sends a chat or changes a draft.
import assert from 'node:assert/strict'
const { chromium } = await import(process.env.PLAYWRIGHT_PACKAGE || 'playwright')
const url = new URL(process.env.OCEANPILOT_URL || 'http://127.0.0.1:5173')
assert.equal(url.hostname, '127.0.0.1', 'Run against a local test workspace')
const browser = await chromium.launch({channel:'chrome'})
try {
  const page = await browser.newPage({reducedMotion:'reduce'})
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.addInitScript(() => localStorage.setItem('oceanpilot.locale', 'en-US'))
  await page.goto(url.href)
  for (const width of [1280, 1024, 768, 390, 320]) {
    await page.setViewportSize({width,height:850})
    const menu = page.getByRole('button',{name:'Open sidebar',exact:true})
    const mobile = width < 761
    const open = async () => { if (mobile) await menu.click() }
    const draft = 'Test draft ' + width
    const input = page.getByRole('textbox',{name:'Ask OceanPilot'})
    await input.fill(draft)
    await open()
    const nav = page.getByRole('navigation',{name:'Workspaces'})
    for (const item of await nav.getByRole('button').all()) {
      const r = await item.boundingBox()
      assert(r && r.x >= 0 && r.x+r.width <= width+1, 'in-bounds nav at '+width)
    }
    await nav.getByRole('button',{name:'Shipments',exact:true}).click()
    await page.getByRole('heading',{name:'Shipments',exact:true}).waitFor()
    await open()
    await nav.getByRole('button',{name:'Assistant',exact:true}).click()
    assert.equal(await input.inputValue(),draft)
    if (mobile) {
      await menu.click()
      assert(await page.getByRole('button',{name:'Close sidebar',exact:true}).evaluate(b=>b===document.activeElement))
      assert(await page.locator('main').evaluate(el=>el.inert))
      await page.keyboard.press('Escape')
      assert(await menu.evaluate(b=>b===document.activeElement))
      assert(!await page.locator('main').evaluate(el=>el.inert))
    }
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    console.log(width+'px: navigation, draft continuity and viewport passed')
  }
  assert.deepEqual(errors,[])
} finally { await browser.close() }
