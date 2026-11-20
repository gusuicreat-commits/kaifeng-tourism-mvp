import { expect, test, type Page } from '@playwright/test'
import { MAINTENANCE_SESSION_KEY, type ChangeSet, type ChangeSetSummary, type FactGap } from '../../src/v2/maintenance'

const token = 'test-maintenance-only'
const path = '/admin/catalog'
const api = '/api/v2/admin/catalog'
const date = '2026-11-21'
const createdAt = `${date}T09:00:00+08:00`

function draft(title = '节目资料核对'): ChangeSet {
  return {
    change_set_id: 'catalog-change', title, status: 'draft', created_at: createdAt, source_note: '示例来源',
    published_at: null, errors: [], warnings: [],
    changes: [{
      change_id: 'session-edit', object_type: 'show_session', object_id: 'session-20261121', operation: 'create',
      diff: { starts_at: { before: null, after: `${date}T15:00:00+08:00` }, stage_place_id: { before: null, after: 'unknown' } },
    }],
  }
}

const gaps: FactGap[] = [{
  object_type: 'program', object_id: 'program-1', object_name: '测试节目', target_date: date,
  field: 'sessions', reason: 'no_sessions_on_date', requirement: 'blocking', affected_trips: 2, first_seen_at: createdAt,
}, {
  object_type: 'place', object_id: 'place-' + 'very-long-identifier-'.repeat(12), object_name: null, target_date: null,
  field: 'opening_rules', reason: 'dated_rule_missing', requirement: 'advisory', affected_trips: 1, first_seen_at: createdAt,
}]

async function stub(page: Page, options: { initial?: ChangeSet; invalid?: boolean; disabled?: boolean } = {}) {
  let changeSet = options.initial
  const imports: { body: string; contentType: string }[] = []
  const merges: unknown[] = []
  const seenPaths: string[] = []

  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (!url.pathname.startsWith(`${api}/`)) return route.continue()
    const endpoint = url.pathname.slice(api.length)
    seenPaths.push(endpoint)
    expect(request.headers()['x-bl-owner']).toBeUndefined()
    expect(request.url()).not.toContain(token)
    if (options.disabled) return route.fulfill({ status: 503, json: { detail: 'maintenance_disabled' } })
    if (request.headers()['x-bl-maintainer'] !== token) {
      return route.fulfill({ status: 401, json: { detail: 'maintainer_required' } })
    }
    if (endpoint === '/change-sets') {
      const items: ChangeSetSummary[] = []
      if (changeSet) {
        const { change_set_id, title, source_note, status, created_at, published_at } = changeSet
        items.push({ change_set_id, title, source_note, status, created_at, published_at })
      }
      return route.fulfill({ json: { items } })
    }
    if (endpoint === '/fact-gaps') {
      expect(url.searchParams.get('status')).toBe('open')
      return route.fulfill({ json: { items: changeSet?.status === 'published' ? gaps.slice(1) : gaps } })
    }
    if (endpoint === '/possible-duplicates') {
      return route.fulfill({ json: { items: [{
        item_type: 'program', normalized_title: '同名节目', place_id: 'park-1',
        items: [{ item_id: 'program:one', source_ids: ['source-a'] }, { item_id: 'program:two', source_ids: ['source-b'] }],
      }] } })
    }
    if (endpoint === '/imports') {
      expect(request.method()).toBe('POST')
      imports.push({ body: request.postData() ?? '', contentType: request.headers()['content-type'] ?? '' })
      changeSet = draft()
      return route.fulfill({ status: 201, json: changeSet })
    }
    if (endpoint === '/merge') {
      expect(request.method()).toBe('POST')
      merges.push(request.postDataJSON())
      changeSet = draft('合并节目草稿')
      return route.fulfill({ status: 201, json: changeSet })
    }
    if (changeSet && endpoint === `/change-sets/${changeSet.change_set_id}`) return route.fulfill({ json: changeSet })
    if (changeSet && endpoint.endsWith('/validate')) {
      expect(request.method()).toBe('POST')
      if (options.invalid) {
        changeSet.errors = [{ change_id: 'session-edit', code: 'invalid_structure',
          errors: [{ loc: ['name'], msg: 'Field required', type: 'missing' }] }]
      } else {
        changeSet.status = 'validated'
        changeSet.warnings = [{ change_id: 'session-edit', code: 'possible_duplicate_session' }]
      }
      return route.fulfill({ json: changeSet })
    }
    if (changeSet && endpoint === `/revisions/${changeSet.change_set_id}/publish`) {
      expect(request.method()).toBe('POST')
      expect(changeSet.status).toBe('validated')
      changeSet.status = 'published'
      changeSet.published_at = createdAt
      return route.fulfill({ json: { ...changeSet, gap_recheck: { checked: 3, resolved: 2 } } })
    }
    return route.fulfill({ status: 404, json: { detail: 'not_found' } })
  })
  return { imports, merges, seenPaths }
}

async function enter(page: Page, password = token) {
  await page.goto(path)
  await page.getByLabel('维护口令').fill(password)
  await page.getByRole('button', { name: '进入维护' }).click()
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('maintenance signs in, imports files, reviews validation and publishes with recheck', async ({ page }) => {
  const { imports } = await stub(page)
  const visitorRequests: string[] = []
  page.on('request', (request) => { if (request.url().includes('/api/v2/trips')) visitorRequests.push(request.url()) })
  await enter(page)
  await expect(page).toHaveTitle('资料维护')
  await expect(page.getByRole('navigation', { name: '主导航' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '问小汴梁' })).toHaveCount(0)
  await expect(page.getByText('素材篮', { exact: true })).toHaveCount(0)
  await expect(page.getByLabel('对象类型')).toHaveValue('')
  await expect(page.getByLabel('对象类型').locator('option')).toHaveCount(16)
  await page.getByLabel('标题').fill('节目资料核对')
  await page.getByLabel('资料文件').setInputFiles([
    { name: 'show_session.json', mimeType: 'application/json', buffer: Buffer.from('[{"session_id":"session-20261121"}]') },
    { name: 'source.csv', mimeType: 'text/csv', buffer: Buffer.from('source_id\nsource-1') },
  ])
  await expect(page.getByRole('button', { name: '导入资料' })).toBeDisabled()
  await page.getByLabel('来源说明').fill('示例来源')
  await page.getByRole('button', { name: '导入资料' }).click()
  await expect(page.getByRole('heading', { name: '节目资料核对' })).toBeVisible()
  expect(imports).toHaveLength(1)
  expect(imports[0].contentType).toContain('multipart/form-data')
  expect(imports[0].body).toContain('filename="show_session.json"')
  expect(imports[0].body).toContain('filename="source.csv"')
  expect(imports[0].body).toContain('name="source_note"')
  expect(imports[0].body).not.toContain('name="object_type"')
  await expect(page.getByRole('button', { name: /节目资料核对.*草稿.*1 条/ })).toBeVisible()
  await expect(page.locator('#maintenance-change-session-edit').getByText('空', { exact: true })).toHaveCount(2)
  await expect(page.locator('#maintenance-change-session-edit').getByText('未知', { exact: true })).toBeVisible()
  await expect(page.getByText('测试节目', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '发布', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: '校验', exact: true }).click()
  await expect(page.getByText('错误 0 / 提醒 1')).toBeVisible()
  await expect(page.getByRole('list', { name: '提醒' }).getByRole('link')).toHaveAttribute('href', '#maintenance-change-session-edit')
  page.once('dialog', async (dialog) => {
    expect(dialog.message()).toBe('发布后首页与查询立即可见，并重检相关旅行的资料缺口；不会自动重新生成任何行程。')
    await dialog.accept()
  })
  await page.getByRole('button', { name: '发布', exact: true }).click()
  await expect(page.getByText('重检缺口 3 个：补齐 2、仍待补 1', { exact: true })).toBeVisible()
  await expect(page.getByText(/发布于/)).toBeVisible()
  await expect(page.getByText('测试节目', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '校验', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '发布', exact: true })).toHaveCount(0)
  expect(visitorRequests).toEqual([])
  expect(await page.evaluate(() => localStorage.getItem('bl-v2-owner'))).toBeNull()
  expect(await page.evaluate((key) => sessionStorage.getItem(key), MAINTENANCE_SESSION_KEY)).toBe(token)
  await page.reload()
  await page.getByRole('button', { name: '退出维护' }).click()
  await expect(page.getByLabel('维护口令')).toBeVisible()
  expect(await page.evaluate((key) => sessionStorage.getItem(key), MAINTENANCE_SESSION_KEY)).toBeNull()
})

test('maintenance validates a single pasted object and requires the object type', async ({ page }) => {
  const { imports } = await stub(page)
  await enter(page)
  await page.getByRole('button', { name: '粘贴 JSON' }).click()
  await page.getByLabel('来源说明').fill('粘贴资料来源')
  await page.getByRole('textbox', { name: '粘贴 JSON' }).fill('[]')
  await expect(page.getByRole('button', { name: '导入资料' })).toBeDisabled()
  await page.getByLabel('对象类型').selectOption('show_session')
  await page.getByRole('button', { name: '导入资料' }).click()
  await expect(page.getByRole('alert')).toHaveText('请输入一条 JSON 对象。')
  await page.getByRole('textbox', { name: '粘贴 JSON' }).fill('{"session_id":"one","external_id":9007199254740993}')
  await page.getByRole('button', { name: '导入资料' }).click()
  await expect(page.getByRole('heading', { name: '节目资料核对' })).toBeVisible()
  expect(imports).toHaveLength(1)
  expect(imports[0].body).toContain('[{"session_id":"one","external_id":9007199254740993}]')
  expect(imports[0].body).toContain('name="object_type"')
  expect(imports[0].body).toContain('粘贴资料来源')
})

test('maintenance shows only the edited address in a partial update', async ({ page }) => {
  await stub(page, { initial: { ...draft('开封府地址更新'), changes: [{
    change_id: 'place-edit', object_type: 'place', object_id: 'pl_wb_000003', operation: 'update',
    diff: { address: { before: '河南省开封市鼓楼区包公东湖北岸', after: '新地址' } },
  }] } })
  await enter(page)
  await expect(page.getByText('更新只改填写的字段；要清空某字段写 null（CSV 写 null，留空表示不改）。')).toBeVisible()
  await page.getByRole('button', { name: /开封府地址更新/ }).click()
  const change = page.locator('#maintenance-change-place-edit')
  await expect(change.locator('dt')).toHaveText(['address'])
  await expect(change.getByLabel('原值')).toHaveText('河南省开封市鼓楼区包公东湖北岸')
  await expect(change.getByLabel('新值')).toHaveText('新地址')
})

test('maintenance shows Chinese validation errors and blocks publication', async ({ page }) => {
  const { seenPaths } = await stub(page, { initial: draft(), invalid: true })
  await enter(page)
  await page.getByRole('button', { name: /节目资料核对/ }).click()
  await page.getByRole('button', { name: '校验', exact: true }).click()
  await expect(page.getByText('错误 1 / 提醒 0')).toBeVisible()
  await expect(page.getByRole('list', { name: '错误' })).toContainText('缺少必填字段 name')
  await expect(page.getByText('请修正文件后重新导入')).toBeVisible()
  await expect(page.getByRole('list', { name: '错误' }).getByRole('link')).toHaveAttribute('href', '#maintenance-change-session-edit')
  await expect(page.getByRole('button', { name: '发布', exact: true })).toHaveCount(0)
  expect(seenPaths.some((url) => url.endsWith('/publish'))).toBe(false)
})

test('maintenance returns to the password form on 401', async ({ page }) => {
  await stub(page)
  await enter(page, 'not-the-password')
  await expect(page.getByRole('alert')).toHaveText('维护口令不正确')
  await expect(page.getByLabel('维护口令')).toHaveValue('')
  await expect(page.getByRole('heading', { name: '新建导入' })).toHaveCount(0)
})

test('maintenance gives the operator the exact disabled message on 503', async ({ page }) => {
  await stub(page, { disabled: true })
  await enter(page)
  await expect(page.getByRole('alert')).toHaveText('维护功能未开启：需要在服务器环境变量中设置 BL_MAINTAINER_TOKEN 后重启后端')
  await expect(page.getByRole('heading', { name: '新建导入' })).toHaveCount(0)
})

test('maintenance requires an explicit keep, retire and note before making a merge draft', async ({ page }) => {
  const { merges } = await stub(page)
  await enter(page)
  await page.getByText(/同名节目/).click()
  await expect(page.getByText('共同地点 · park-1')).toBeVisible()
  await expect(page.getByText('来源 · source-a')).toBeVisible()
  const keep = page.getByLabel('保留哪一条')
  const retire = page.getByLabel('停用哪一条')
  await expect(keep).toHaveValue('')
  await expect(retire).toHaveValue('')
  await keep.selectOption('program:one')
  await retire.selectOption('program:two')
  await expect(page.getByRole('button', { name: '提交合并' })).toBeDisabled()
  await page.getByLabel('合并说明').fill('节目来源指向同一条资料')
  page.once('dialog', async (dialog) => {
    expect(dialog.message()).toContain('停用不会抹去已有方案的依据')
    await dialog.accept()
  })
  await page.getByRole('button', { name: '提交合并' }).click()
  await expect(page.getByRole('heading', { name: '合并节目草稿' })).toBeVisible()
  await expect(page.getByRole('button', { name: '校验', exact: true })).toBeVisible()
  expect(merges).toEqual([{ keep: 'program:one', retire: ['program:two'], note: '节目来源指向同一条资料' }])
})

test('visitor navigation has no maintenance entry', async ({ page }) => {
  await stub(page)
  await page.goto('/')
  const navigation = page.getByRole('navigation', { name: '主导航' })
  await expect(navigation).toBeVisible()
  await expect(navigation.getByRole('link', { name: '发现' })).toBeVisible()
  await expect(navigation.getByRole('link', { name: /维护/ })).toHaveCount(0)
  await expect(page.locator(`a[href="${path}"]`)).toHaveCount(0)
})

test('maintenance fits a 390px viewport with long field values and identifiers', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const initial = draft()
  initial.changes[0].diff.evidence_note = { before: null, after: 'long-source-id-'.repeat(40) }
  await stub(page, { initial })
  await enter(page)
  await page.getByRole('button', { name: /节目资料核对/ }).click()
  await page.getByText(/同名节目/).click()
  await expect(page.getByRole('heading', { name: '节目资料核对' })).toBeVisible()
  await expect(page.getByText(/补齐方法/).first()).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})
