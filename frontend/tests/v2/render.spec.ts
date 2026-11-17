import { test, expect } from '@playwright/test'
import { createServer, type ViteDevServer } from 'vite'
import { createSSRApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { renderToString } from '@vue/server-renderer'

let server: ViteDevServer
let travel: any
let nativeFetch: typeof fetch
let payload: any

test.beforeAll(async () => {
  const previous = process.env.VITE_BACKEND
  process.env.VITE_BACKEND = 'v2'
  try {
    server = await createServer({
      configLoader: 'runner',
      server: { middlewareMode: true, hmr: false },
      appType: 'custom',
    })
  } finally {
    if (previous === undefined) delete process.env.VITE_BACKEND
    else process.env.VITE_BACKEND = previous
  }
  travel = (await server.ssrLoadModule('/src/v2/store.ts')).travel
  nativeFetch = globalThis.fetch
  globalThis.fetch = (async (url, init) => {
    if (String(url).includes('/planning-jobs/')) return new Response(JSON.stringify(payload))
    return nativeFetch(new URL(String(url), 'http://127.0.0.1:8127'), init)
  }) as typeof fetch
  await travel.ensureTrip()
})
test.afterAll(async () => {
  globalThis.fetch = nativeFetch
  await server?.close()
})

async function render(name: string, route: string) {
  const component = (await server.ssrLoadModule(`/src/v2/pages/${name}.vue`)).default
  const routePath =
    name === 'Job'
      ? '/trip/jobs/:job_id'
      : name === 'Candidate'
        ? '/trip/candidates/:id'
        : '/:pathMatch(.*)*'
  const routes = [{ path: routePath, component }]
  if (routePath !== '/:pathMatch(.*)*')
    routes.push({ path: '/:pathMatch(.*)*', component: { render: () => null } })
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(route)
  await router.isReady()
  return renderToString(createSSRApp(component).use(router))
}

test('requirements render all registered cards without silently adopting suggestions', async () => {
  const html = await render('Requirements', '/trip/requirements')
  for (const name of [
    '日期',
    '每日时间窗',
    '人数',
    '交通方式',
    '补餐授权',
    '预算',
    '停留时长',
    '忌口',
  ])
    expect(html).toContain(name)
  expect(html).toContain('<select value="unset"')
  expect(html).toContain('不用安排 / 不限')
  expect(html).toContain('请先确认素材篮中的景区或美食目标')
})

test('job rendering keeps all five business results distinct', async () => {
  for (const [result, title] of [
    ['need_user_info', '还需要你补充'],
    ['need_facts', '资料待补，补齐后可继续生成'],
    ['proven_conflict', '这是对本次条件的结论'],
    ['not_found_yet', '本次计算时限内还没找到方案'],
    ['feasible', '已找到可预览的方案'],
  ]) {
    payload = {
      job_id: 'render',
      trip_id: travel.state.trip.trip_id,
      status: 'succeeded',
      business_result: result,
      is_current_input: true,
      cancel_requested: false,
      result_ref: {
        candidate_id: 'render-candidate',
        needs: [{ field: 'visit_durations' }],
        gaps: [{ field: 'opening_rules', date: '2026-11-20' }],
      },
      events: [],
      input: {},
    }
    travel.state.job = payload
    const html = await render('Job', '/trip/jobs/render')
    expect(html).toContain(title)
    if (result === 'need_user_info') expect(html).toContain('/trip/requirements#visit_durations')
    if (result === 'need_facts') expect(html).toContain('2026-11-20')
  }
})

test('changed dates expose outdated meal authorizations and day windows for explicit removal', async () => {
  const saved = travel.state.requirements
  travel.state.requirements = {
    ...saved,
    fields: {
      ...saved.fields,
      dates: { state: 'value', value: { start_date: '2026-11-20', end_date: '2026-11-20' } },
      day_windows: {
        state: 'value',
        value: {
          default: { start: '09:00', end: '21:00' },
          overrides: { '2026-10-27': { start: '10:00', end: '20:00' } },
        },
      },
      meal_authorizations: {
        state: 'value',
        value: {
          meals: [
            {
              date: '2026-10-27',
              meal: 'lunch',
              window: { start: '11:30', end: '13:30' },
              stay_min: 45,
            },
          ],
          snack_substitutions: [],
        },
      },
    },
  }
  try {
    const html = await render('Requirements', '/trip/requirements')
    expect(html).toContain('移除旧日期时间窗')
    expect(html).toContain('移除旧日期补餐授权')
    expect(html).toContain('2026-10-27 午餐')
  } finally {
    travel.state.requirements = saved
  }
})

test('candidate and formal timeline render nested sessions and honest cost/assumption labels', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/Timeline.vue')).default
  const activities = [
    {
      activity_id: 'park',
      title: '清明上河园',
      kind: 'park_visit',
      start: 540,
      end: 780,
      origin: 'basket',
      parent_activity_id: null,
    },
    {
      activity_id: 'show',
      title: '园内节目',
      kind: 'session',
      start: 600,
      end: 630,
      origin: 'basket',
      parent_activity_id: 'park',
    },
  ]
  const html = await renderToString(createSSRApp(component, { activities }))
  expect(html).toContain('09:00')
  expect(html).toContain('10:00')
  expect(html).toContain('v2-nested-sessions')
  expect(html).toContain('园内场次 · 包含在景区游览段中')
  const details = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  const explanation = await renderToString(
    createSSRApp(details, {
      activities,
      plan: {
        costs: { known_minor: 0, unknown_items: ['park'] },
        assumptions: [{ code: 'in_park_transition_estimate', minutes: 15 }],
        interest_outcomes: [],
      },
    }),
  )
  expect(explanation).toContain('以下费用未知，不视为免费')
  expect(explanation).toContain('暂无已知价格')
  expect(explanation).not.toContain('¥0.00')
  expect(explanation).toContain('园内场次间隔为估计缓冲：15 分钟')
})

test('cost labels distinguish missing prices, explicit zero and a partially priced plan', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  for (const { activities, costs, expected } of [
    { activities: [], costs: undefined, expected: '暂无已知价格' },
    {
      activities: [{ kind: 'visit', cost: { known: false, amount_minor: null } }],
      costs: { known_minor: 0, unknown_items: ['park'] },
      expected: '暂无已知价格',
    },
    {
      activities: [{ kind: 'rest', cost: { known: true, amount_minor: 0 } }],
      costs: { known_minor: 0, unknown_items: [] },
      expected: '暂无已知价格',
    },
    {
      activities: [{ kind: 'visit', cost: { known: true, amount_minor: 0 } }],
      costs: { known_minor: 0, unknown_items: [] },
      expected: '已知部分合计 ¥0.00',
    },
    {
      activities: [
        { kind: 'visit', cost: { known: true, amount_minor: 12500 } },
        { kind: 'food', cost: { known: false, amount_minor: null } },
      ],
      costs: { known_minor: 12500, unknown_items: ['food', 'transfer:0'] },
      expected: '已知部分合计 ¥125.00（另有 2 项价格未知）',
    },
  ]) {
    const html = await renderToString(createSSRApp(component, { activities, plan: { costs } }))
    expect(html.replace(/<!--[\s\S]*?-->/g, '')).toContain(expected)
    expect(html).not.toContain('当前已知估价')
    if (expected === '暂无已知价格') {
      expect(html).not.toContain('¥0.00')
      expect(html).not.toContain('按当前估价核算')
    }
  }
})

test('covers preserve HTTPS media and local static paths and show typed placeholders without media', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/Cover.vue')).default
  for (const source of [
    'https://www.qingmings.com/images/index_q_02_2.jpg',
    'http://127.0.0.1:8127/api/v2/media/test.jpg',
    '/images/scenics/qingming.jpg',
  ]) {
    const html = await renderToString(
      createSSRApp(component, {
        title: '清明上河园',
        type: 'place',
        media: { path: source, kind: 'image', usage_scope: '不公开，仅供校内演示' },
      }),
    )
    expect(html).toContain(`src="${source}"`)
    expect(html).not.toContain('v2-cover-placeholder')
    expect(html).toContain('仅校内演示')
  }
  for (const [type, label] of [
    ['place', '景区'],
    ['program', '节目'],
    ['food', '美食'],
    ['vendor', '门店'],
  ]) {
    const html = await renderToString(createSSRApp(component, { title: '测试资料', type }))
    expect(html).toContain('role="img" aria-label="测试资料图片待补"')
    expect(html).toContain(`${label}图片待补`)
    expect(html).toContain('<svg')
    expect(html).not.toContain('<img')
  }
})

test('assistant seal is decorative and the map keeps a non-floating mobile entry', async () => {
  const component = (await server.ssrLoadModule('/src/v2/App.vue')).default
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }],
  })
  await router.push('/guide')
  const html = await renderToString(createSSRApp(component).use(router))
  expect(html).toContain('<span class="xiaobianliang-seal" aria-hidden="true">汴</span>对话功能升级中')
  const map = await render('Placeholder', '/guide')
  expect(map).toContain('class="text-link v2-mobile-assistant-entry"')
  expect(map).toContain('>对话功能升级中</a>')
  expect(await render('Placeholder', '/assistant')).not.toContain('v2-mobile-assistant-entry')
})
