// 三端自适应验证：390(手机) / 768(平板) / 1440(电脑)，登录后截 CRM/支付/工具箱/案件页
const { chromium } = require('playwright-core')

const BASE = 'http://localhost:5173'
const VIEWPORTS = [
  { name: 'phone', width: 390, height: 844 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'desktop', width: 1440, height: 900 },
]
const PAGES = ['/cases', '/crm', '/pay', '/tools']

;(async () => {
  const browser = await chromium.launch({ executablePath: require('path').join(process.env.LOCALAPPDATA, 'ms-playwright', 'chromium-1248', 'chrome-win64', 'chrome.exe') })
  const report = []
  for (const vp of VIEWPORTS) {
    const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height } })
    const page = await ctx.newPage()
    // 检测横向溢出
    await page.goto(BASE + '/login')
    await page.fill('input[type="text"], input:not([type])', 'lawyer_wb').catch(() => {})
    // 登录表单两个输入框（用户名/密码）
    const inputs = page.locator('.login input, form input')
    const n = await inputs.count()
    if (n >= 2) {
      await inputs.nth(0).fill('lawyer_wb')
      await inputs.nth(1).fill('Lawyer#2026')
      await page.click('button:has-text("登录")')
      await page.waitForTimeout(1500)
    }
    for (const p of PAGES) {
      await page.goto(BASE + p)
      await page.waitForTimeout(900)
      const overflow = await page.evaluate(() => {
        const doc = document.documentElement
        const bad = []
        if (doc.scrollWidth > doc.clientWidth + 2) {
          // 找出溢出元素
          document.querySelectorAll('*').forEach(el => {
            if (el.scrollWidth > doc.clientWidth + 2 && el.clientWidth > 0 && !el.closest('[data-ok-overflow]')) {
              const cls = (el.className && typeof el.className === 'string') ? el.className.slice(0, 40) : el.tagName
              bad.push(cls)
            }
          })
        }
        return { scrollW: doc.scrollWidth, clientW: doc.clientWidth, bad: [...new Set(bad)].slice(0, 5) }
      })
      const file = `../quality/reports/responsive_${vp.name}${p.replace('/', '_')}.png`
      await page.screenshot({ path: require('path').join(__dirname, file), fullPage: false })
      report.push(`${vp.name} ${vp.width}px ${p}: scrollW=${overflow.scrollW} clientW=${overflow.clientW} ${overflow.scrollW <= overflow.clientW + 2 ? 'OK' : 'OVERFLOW ' + overflow.bad.join(',')}`)
    }
    await ctx.close()
  }
  await browser.close()
  console.log(report.join('\n'))
})()
