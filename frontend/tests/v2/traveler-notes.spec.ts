import { mkdir } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'

// 同行情况（TN1）：真实后端。条件页手动增删、刷新仍在、聊天回执当场删除、删除行程预览计数。
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('bl-v2-test-owner')) localStorage.setItem('bl-v2-test-owner', `dev-${crypto.randomUUID()}`)
  })
  await page.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => route.abort())
})
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

async function api(page: Page, endpoint: string) {
  const owner = (await page.evaluate(() => localStorage.getItem('bl-v2-test-owner')))!
  const response = await page.request.get(`/api/v2${endpoint}`, { headers: { 'X-BL-Owner': owner } })
  expect(response.ok(), await response.text()).toBe(true)
  return response.json()
}
async function notesSection(page: Page) {
  await page.goto('/trip/requirements')
  await expect.poll(() => page.evaluate(() => localStorage.getItem('bl-v2-trip'))).not.toBeNull()
  const section = page.getByRole('region', { name: '同行情况' })
  await expect(section).toBeVisible()
  await expect(section.getByText('正在读取……')).toHaveCount(0)
  return section
}
async function addNote(page: Page, text: string) {
  const section = page.getByRole('region', { name: '同行情况' })
  await section.getByLabel('添加同行情况').fill(text)
  await section.getByRole('button', { name: '记下' }).click()
}

test('traveler notes: add, survive reload, reject duplicates, delete, and count in trip deletion', async ({ page }, info) => {
  const section = await notesSection(page)
  await expect(section).toContainText('还没有记下的情况')
  await addNote(page, '妈妈膝盖做过手术，走不了太远')
  await expect(section.getByTestId('traveler-note')).toHaveText(['妈妈膝盖做过手术，走不了太远'])
  await expect(section.getByLabel('添加同行情况')).toHaveValue('')

  await addNote(page, ' 妈妈膝盖做过手术，走不了太远 ')
  await expect(section.getByRole('alert')).toHaveText('这条同行情况已经记过了')
  await expect(section.getByTestId('traveler-note')).toHaveCount(1)

  await addNote(page, '带着一岁半的宝宝，推婴儿车')
  await expect(section.getByTestId('traveler-note')).toHaveCount(2)
  await page.reload()
  const reloaded = page.getByRole('region', { name: '同行情况' })
  await expect(reloaded.getByTestId('traveler-note')).toHaveText(['妈妈膝盖做过手术，走不了太远', '带着一岁半的宝宝，推婴儿车'])

  const width = await page.evaluate(() => [document.documentElement.clientWidth, document.documentElement.scrollWidth])
  expect(width[1]).toBe(width[0])
  await mkdir('test-results/v2-screens', { recursive: true })
  await reloaded.screenshot({ path: `test-results/v2-screens/tn1-${info.project.name}-notes.png` })

  await reloaded.getByRole('button', { name: '删除同行情况：带着一岁半的宝宝，推婴儿车' }).click()
  await expect(reloaded.getByTestId('traveler-note')).toHaveText(['妈妈膝盖做过手术，走不了太远'])
  const tripId = (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
  expect((await api(page, `/trips/${tripId}/traveler-notes`)).map((row: { text: string }) => row.text))
    .toEqual(['妈妈膝盖做过手术，走不了太远'])

  await page.goto('/me')
  await page.getByRole('button', { name: /^删除「/ }).first().click()
  await expect(page.locator('body')).toContainText(/同行情况\s*1\s*条/)
})

test('a chat receipt for a remembered note can delete it on the spot', async ({ page }, info) => {
  await notesSection(page)
  await addNote(page, '老公恐高，高的地方不上')
  await expect(page.getByTestId('traveler-note')).toHaveCount(1)
  const tripId = (await page.evaluate(() => localStorage.getItem('bl-v2-trip')))!
  const [note] = await api(page, `/trips/${tripId}/traveler-notes`)

  // 测试后端的替身模型不会记同行情况，这里在真实回复上补一行“已记下”回执，按钮走真实删除接口。
  await page.route('**/api/v2/assistant/messages', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    const line = { kind: 'traveler_note_added', note_id: note.note_id, note_text: note.text, text: `已记下：${note.text}` }
    await route.fulfill({ response, json: { ...body, outcome_lines: [...(body.outcome_lines || []), line] } })
  })
  await page.getByRole('button', { name: '问小汴梁', exact: true }).click()
  const chat = page.locator('.v2-chat')
  await page.getByLabel('给小汴梁的消息').fill('我老公恐高，高的地方一概不上。')
  await chat.getByRole('button', { name: '发送', exact: true }).click()
  const receipt = chat.locator('[data-kind="traveler_note_added"]')
  await expect(receipt).toContainText('已记下：老公恐高，高的地方不上')
  await mkdir('test-results/v2-screens', { recursive: true })
  await receipt.screenshot({ path: `test-results/v2-screens/tn1-${info.project.name}-receipt.png` })

  await receipt.getByRole('button', { name: '删除同行情况：老公恐高，高的地方不上' }).click()
  await expect(receipt.getByText('已删除')).toBeVisible()
  await expect(receipt.getByRole('button', { name: /删除同行情况/ })).toHaveCount(0)
  expect(await api(page, `/trips/${tripId}/traveler-notes`)).toEqual([])
})
