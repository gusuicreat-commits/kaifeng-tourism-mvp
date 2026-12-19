import { test, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { createServer, type ViteDevServer } from 'vite'
import { createSSRApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { renderToString } from '@vue/server-renderer'
import type { CatalogItem } from '../../src/v2/types'

import { messageBody } from '../../src/v2/assistant'

test('小汴梁新旧消息只清理成对标记和标题，保留游客原话', () => {
  const text = '### **清明上河园**\n###### __上午__ `10:00`，3*5，#1，**未闭合'
  const expected = '清明上河园\n上午 10:00，3*5，#1，**未闭合'
  const message = { id: 'old', role: 'assistant' as const, text }
  expect(messageBody(message)).toBe(expected)
  expect(messageBody({ ...message, text: '回执', visible_answer: text, outcome_lines: [] })).toBe(expected)
  expect(messageBody({ ...message, role: 'user' })).toBe(text)
})

let server: ViteDevServer
let travel: any
let nativeFetch: typeof fetch
let payload: any
const renderOwner = `dev-render-${crypto.randomUUID()}`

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
    // Node 里没有 Cookie，渲染测试用测试身份入口（BL_TEST_OWNER_HEADER=mixed）。
    const headers = { ...(init?.headers as Record<string, string> | undefined), 'X-BL-Owner': renderOwner }
    return nativeFetch(new URL(String(url), 'http://127.0.0.1:8127'), { ...init, headers })
  }) as typeof fetch
  await travel.ensureTrip()
})
test.afterAll(async () => {
  globalThis.fetch = nativeFetch
  await server?.close()
})

test('trip map opens by default above the mobile breakpoint', async () => {
  const { defaultMapExpanded } = await server.ssrLoadModule('/src/v2/components/TripMap.vue')
  expect(defaultMapExpanded(768)).toBe(false)
  expect(defaultMapExpanded(769)).toBe(true)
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

const transferActivities = [
  { activity_id: 'park', title: '清明上河园', kind: 'park_visit', start: 540, end: 780 },
  { activity_id: 'fu', title: '开封府', kind: 'visit', start: 794, end: 900 },
  { activity_id: 'market', title: '鼓楼夜市', kind: 'visit', start: 930, end: 1020 },
]
const trafficNote = '交通耗时为参考估计；道路拥堵不等于景区排队。'
function transferLeg(mode = 'taxi', distance: number | null | undefined = 4300) {
  return {
    from_activity_id: 'park',
    to_activity_id: 'fu',
    estimate: {
      mode,
      minutes: 14,
      from_loc: 'park-loc',
      to_loc: 'fu-loc',
      source_ref: {
        note: trafficNote,
        modes: { [mode]: { minutes: 14, distance_m: distance, cost: 2345 } },
      },
    },
  }
}
async function renderTimeline(transfers?: any) {
  const component = (await server.ssrLoadModule('/src/v2/components/Timeline.vue')).default
  return renderToString(createSSRApp(component, { activities: transferActivities, transfers }))
}

test('timeline shows the meal ranking and any repeat notice', async () => {
  const timeline = (await server.ssrLoadModule('/src/v2/components/Timeline.vue')).default
  const activities = [
    { ...transferActivities[0], kind: 'meal', origin: 'system', meal_pick: { list: '开封特色必吃榜', rank: 1, dish: '灌汤包' } },
    { ...transferActivities[1], kind: 'meal', origin: 'system', meal_pick: { list: '爱吃辣榜', rank: 2, dish: '芥辣肉丝带底' },
      meal_note: '榜单内可选门店已用完，重复推荐' },
  ]
  const html = await renderToString(createSSRApp(timeline, { activities }))
  expect(html).toContain('系统安排 · 开封特色必吃榜第 1 名 · 灌汤包')
  expect(html).toMatch(/系统安排 · 爱吃辣榜第 2 名 · 芥辣肉丝带底.* · 榜单内可选门店已用完，重复推荐/)
})

test('timeline shows the nested meal note and missing price without a ranking', async () => {
  const timeline = (await server.ssrLoadModule('/src/v2/components/Timeline.vue')).default
  const park = transferActivities[0]
  const activities = [park, {
    activity_id: 'dinner', parent_activity_id: park.activity_id, kind: 'meal', title: '晚饭',
    origin: 'system', start: 660, end: 720, meal_pick: null,
    meal_note: '园内就餐：东京食坊、孙羊正店（园内餐饮营业时间未收录，以现场为准）',
    cost: { known: false, reason: 'in_park_dining_price_missing' },
  }]
  const html = await renderToString(createSSRApp(timeline, { activities }))
  expect(html).toContain('园内就餐：东京食坊、孙羊正店（园内餐饮营业时间未收录，以现场为准）')
  expect(html).toContain('园内餐饮价格未收录')
  expect(html).not.toContain('园内景点')
})

test('timeline lists only omitted meals for the displayed day', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/PlanDays.vue')).default
  const date = '2026-11-21'
  const html = await renderToString(createSSRApp(component, {
    days: [{ date, activities: transferActivities }],
    meals: [
      { need_id: 'breakfast', date, meal: 'breakfast', satisfied: false, reason_text: '按当天出发时间和路程放不下，未安排早饭' },
      { need_id: 'lunch', date, meal: 'lunch', satisfied: true, reason_text: '已安排的午饭不出现在说明里' },
      { need_id: 'dinner', date: '2026-11-22', meal: 'dinner', satisfied: false, reason_text: '第二天的晚饭' },
    ],
  }))
  expect(html).toContain('未安排的餐次：')
  expect(html.replace(/<!--.*?-->/g, '')).toContain('早饭（按当天出发时间和路程放不下，未安排早饭）')
  expect(html).not.toContain('已安排的午饭不出现在说明里')
  expect(html).not.toContain('第二天的晚饭')
})

test('timeline inserts travel modes and selected distances between their activities without fares', async () => {
  for (const [mode, label] of [
    ['walk', '步行'], ['transit', '公交'], ['taxi', '打车'],
    ['drive', '自驾'], ['bike', '骑行'], ['shuttle', '交通方式未知'],
  ]) {
    const leg = transferLeg(mode)
    leg.estimate.source_ref.modes.alternative = { minutes: 80, distance_m: 99999, cost: 9999 }
    const html = await renderTimeline([leg])
    expect(html.replace(/<[^>]+>/g, '')).toContain(`${label} · 约 14 分钟 · 4.3 公里`)
    const position = html.indexOf('data-testid="transfer-row"')
    expect(position).toBeGreaterThan(html.indexOf('清明上河园'))
    expect(position).toBeLessThan(html.indexOf('开封府'))
    expect(html.match(/data-testid="transfer-row"/g)).toHaveLength(1)
    for (const hidden of ['99.9 公里', '2345', '9999', '¥', '车费'])
      expect(html).not.toContain(hidden)
  }
})

test('timeline shows the evening peak margin next to the taxi wait', async () => {
  const taxi = transferLeg()
  const peakTaxi = { ...taxi, estimate: { ...taxi.estimate, minutes: 28, peak_added_min: 8,
    source_ref: { ...taxi.estimate.source_ref, taxi_wait_min: 5 } } }
  expect((await renderTimeline([peakTaxi])).replace(/<[^>]+>/g, ''))
    .toContain('打车 · 约 28 分钟（含等车 5 分钟，晚高峰多留 8 分钟） · 4.3 公里')
  const drive = transferLeg('drive')
  const peakDrive = { ...drive, estimate: { ...drive.estimate, minutes: 21, peak_added_min: 7 } }
  expect((await renderTimeline([peakDrive])).replace(/<[^>]+>/g, '')).toContain('自驾 · 约 21 分钟（晚高峰多留 7 分钟） · 4.3 公里')
  for (const peak of [0, null, undefined]) {
    const plain = { ...drive, estimate: { ...drive.estimate, peak_added_min: peak } }
    expect(await renderTimeline([plain])).not.toContain('晚高峰')
  }
})

test('timeline omits absent distances and preserves an explicit zero distance', async () => {
  for (const reference of [undefined, null, {}, { modes: {} }, { modes: { taxi: {} } },
    { modes: { taxi: { distance_m: null }, walk: { distance_m: 4300 } } }]) {
    const leg = { ...transferLeg(), estimate: { ...transferLeg().estimate, source_ref: reference } }
    const html = await renderTimeline([leg])
    expect(html).toContain('打车 · 约 14 分钟')
    expect(html).not.toContain('公里')
  }
  expect((await renderTimeline([transferLeg('walk', 0)])).replace(/<[^>]+>/g, '')).toContain('步行 · 约 14 分钟 · 0.0 公里')
})

test('timeline shows the original traffic note once and adds the day start query basis only when present', async () => {
  for (const basis of [undefined, 'activity_start', 'day_window_start']) {
    const second = {
      ...transferLeg(),
      from_activity_id: 'fu',
      to_activity_id: 'market',
      estimate: {
        ...transferLeg().estimate,
        source_ref: { ...transferLeg().estimate.source_ref, departure_basis: basis },
      },
    }
    const html = await renderTimeline([transferLeg(), second])
    expect(html.match(/data-testid="transfer-row"/g)).toHaveLength(2)
    expect(html.split(trafficNote)).toHaveLength(2)
    expect(html.includes('按当天开始时间查询的路况')).toBe(basis === 'day_window_start')
  }
})

test('timeline tolerates missing transfers and omits incomplete, unmatched and same-location legs', async () => {
  const leg = transferLeg()
  for (const transfers of [undefined, null, [], [null], [{}], [
    { ...leg, estimate: undefined },
    { ...leg, estimate: null },
    { ...leg, estimate: {} },
    { ...leg, estimate: { mode: 'walk' } },
    { ...leg, estimate: { mode: 'walk', minutes: null } },
    { ...leg, estimate: { minutes: 14 } },
    { ...leg, from_activity_id: undefined },
    { ...leg, to_activity_id: undefined },
    { ...leg, from_activity_id: 'unknown' },
    { ...leg, to_activity_id: 'park' },
    { ...leg, estimate: { ...leg.estimate, minutes: 0, to_loc: 'park-loc' } },
  ]]) {
    const html = await renderTimeline(transfers)
    expect(html).toContain('清明上河园')
    expect(html).toContain('开封府')
    expect(html).not.toContain('data-testid="transfer-row"')
    expect(html).not.toContain(trafficNote)
    expect(html).not.toContain('v2-transfer-note')
  }
})

test('candidate and itinerary pages pass their respective transfer lists to the timeline', async () => {
  const savedState = { candidate: travel.state.candidate, itinerary: travel.state.itinerary, trip: travel.state.trip }
  const savedMethods = {
    loadCandidate: travel.loadCandidate,
    refresh: travel.refresh,
    loadItinerary: travel.loadItinerary,
    loadItineraryView: travel.loadItineraryView,
  }
  const savedPayload = payload
  Object.assign(travel, {
    loadCandidate: async () => travel.state.candidate, refresh: async () => {}, loadItinerary: async () => {},
    loadItineraryView: async () => {},
  })
  payload = { input: { base_itinerary_version_id: null, progress_version: 0 } }
  try {
    const taxi = transferLeg()
    const waitedTaxi = {
      ...taxi,
      estimate: { ...taxi.estimate, minutes: 19, source_ref: { ...taxi.estimate.source_ref, taxi_wait_min: 5 } },
    }
    travel.state.candidate = {
      candidate_id: 'with-transfer', job_id: 'preview', status: 'confirmed',
      trip_id: travel.state.trip.trip_id, is_current_input: true,
      day: { date: '2026-11-20', activities: transferActivities, transfers: [waitedTaxi] },
    }
    travel.state.itinerary = {
      itinerary_version_id: 'with-transfer', version_no: 1, lifecycle: 'confirmed',
      day: transferActivities, transfers: [transferLeg()], versions: [], affected: [
        { activity_id: 'fu', reason: 'projected_late', minutes: 25 },
        { activity_id: 'market', reason: 'time_passed' },
      ],
    }
    travel.state.trip = { ...travel.state.trip, current_itinerary_version_id: 'with-transfer' }
    for (const [name, route] of [
      ['Candidate', '/trip/candidates/with-transfer'], ['Itinerary', '/trip/itinerary'],
    ]) {
      const html = await render(name, route)
      expect(html).toContain(trafficNote)
      if (name === 'Itinerary') {
        expect(html.replace(/<[^>]+>/g, '')).toContain('打车 · 约 14 分钟 · 4.3 公里')
        expect(html).toContain('预计晚到约 25 分钟')
        expect(html).toContain('计划时间已过')
        expect(html).toContain('可以让小汴梁重新安排今天后面的行程')
      } else {
        expect(html.replace(/<[^>]+>/g, '')).toContain('打车 · 约 19 分钟（含等车 5 分钟） · 4.3 公里')
      }
    }
  } finally {
    Object.assign(travel, savedMethods)
    Object.assign(travel.state, savedState)
    payload = savedPayload
  }
})

test('requirements render all registered cards without silently adopting suggestions', async () => {
  const html = await render('Requirements', '/trip/requirements')
  for (const name of [
    '日期',
    '每天的时间',
    '人数',
    '交通方式',
    '交给我们安排的餐次',
    '预算',
    '停留时长',
    '忌口',
  ])
    expect(html).toContain(name)
  expect(html).toContain('日期状态：待填写')
  expect(html).toContain('每天的时间状态：默认安排')
  expect(html).toContain('交通方式状态：默认安排')
  expect(html).not.toContain('aria-label="每日开始"')
  expect(html).not.toContain('填写每天的时间')
  expect(html).not.toContain('填写交通方式')
  expect(html).toContain('开始日期')
  expect(html).toContain('不用帮我安排吃饭')
  expect(html).toContain('停留时长状态：可不填')
  expect(html).not.toContain('日期设置')
  expect(html).not.toMatch(/未设置|明确填写/)
})

test('saved optional unlimited stays collapsed and saved values open their controls', async () => {
  const saved = travel.state.requirements
  travel.state.requirements = {
    ...saved,
    fields: {
      ...saved.fields,
      walking_limit: { state: 'unlimited', value: null, strength: null },
      visit_durations: { state: 'value', value: {}, strength: null },
    },
  }
  try {
    const html = await render('Requirements', '/trip/requirements')
    expect(html).toContain('步行上限状态：无偏好')
    expect(html).toContain('改为填写')
    expect(html).not.toContain('最多步行公里')
    expect(html).toContain('停留时长状态：已填写')
    expect(html).toContain('请先确认素材篮中的景区或美食目标')
  } finally {
    travel.state.requirements = saved
  }
})

test('requirements show a muted estimate note until the party breakdown is saved', async () => {
  const { candidate, requirements } = travel.state
  const party = { state: 'value', value: { size: 2, breakdown: null }, strength: null }
  travel.state.candidate = { costs: { items: [{ known: true, reason: 'full_price_no_breakdown' }] } }
  travel.state.requirements = { ...requirements, fields: { ...requirements.fields, party } }
  const note = '未填人群构成时门票按全价估算；填写后学生、老人、儿童可按优惠价计算。'
  try {
    const html = await render('Requirements', '/trip/requirements#party')
    expect(html).toContain(`<p class="v2-muted">${note}</p>`)
    expect(html).not.toContain('v2-needs-attention')
    travel.state.requirements.fields.party.value.breakdown = { adult: 1, student: 1 }
    expect(await render('Requirements', '/trip/requirements#party')).not.toContain(note)
  } finally {
    Object.assign(travel.state, { candidate, requirements })
  }
})

test('job rendering keeps all five business results distinct', async () => {
  for (const [result, title] of [
    ['need_user_info', '还需要你补充'],
    ['need_facts', '还缺资料，暂时排不了'],
    ['proven_conflict', '按现在的条件排不下'],
    ['not_found_yet', '这次还没找到合适的方案'],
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
        needs: [{ field: 'visit_durations' }, { field: 'overnights', requirement: 'blocking', lodging_reason: 'hotel_no_quote',
          message: '飞猪暂时没有可用的参考价，你可以自己选酒店或填写已订酒店', nights: ['2026-11-21'] }],
        gaps: [
          ...['2026-11-20', '2026-11-21'].map((date) => ({
            field: 'opening_rules', reason: 'dated_rule_missing', object_type: 'place', object_id: 'park',
            item_id: 'place:park', requirement: 'blocking', date,
          })),
          { field: 'opening_rules', reason: 'vendor_dated_rule_missing', object_type: 'vendor', object_id: 'shop',
            item_id: 'food:dish', requirement: 'advisory', date: '2026-11-20' },
        ],
        visit_duration_estimates: [{ item_id: 'place:park', title: '测试景区', minutes: 150,
          min: 120, max: 180, basis: 'data', explanation: '参考范围' }],
      },
      events: [],
      input: {},
    }
    travel.state.job = payload
    const html = await render('Job', '/trip/jobs/render')
    expect(html).toContain(title)
    if (result === 'need_user_info') {
      expect(html).toContain('/trip/requirements#overnights')
      expect(html).toContain('飞猪暂时没有可用的参考价，你可以自己选酒店或填写已订酒店')
      expect(html.match(/飞猪暂时没有可用的参考价/g)).toHaveLength(1)
    }
    expect(html).not.toContain('去改预算')
    expect(html).toContain('可调整的估计')
    expect(html).toContain('景区建议 2–3 小时')
    expect(html).not.toContain('去补停留时长')
    if (result === 'need_facts') {
      expect(html).toContain('2026-11-20、2026-11-21')
      expect(html.match(/系统没有这些日期可用于排程的开放时间/g)).toHaveLength(1)
      expect(html).toMatch(/<summary[^>]*>其他待补信息（不阻塞生成）<\/summary>/)
      expect(html).toContain('关联门店营业时间')
      expect(html).not.toContain('已完成安排')
    }
  }
})

test('an over-budget lodging need offers raising the budget beside filling lodging', async () => {
  const message = '按当前价格估算，查到的酒店最便宜每晚 ¥268，预算还差约 ¥68。可以提高预算，或自己选择、填写已订酒店'
  payload = {
    job_id: 'render', trip_id: travel.state.trip.trip_id, status: 'succeeded', business_result: 'need_user_info',
    is_current_input: true, cancel_requested: false, events: [], input: {},
    result_ref: { candidate_id: 'render-candidate', gaps: [], needs: [{ field: 'overnights', requirement: 'blocking',
      lodging_reason: 'hotel_over_budget', cheapest_minor: 26800, shortfall_minor: 6800, message, nights: ['2026-11-21'] }] },
  }
  travel.state.job = payload
  const html = await render('Job', '/trip/jobs/render')
  expect(html).toContain(message)
  expect(html).toContain('/trip/requirements#budget')
  expect(html).toContain('去改预算 →')
  expect(html).toContain('/trip/requirements#overnights')
})

test('coverage acceptance requires the current trip snapshot without invalid snapshot props', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CoverageException.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/:pathMatch(.*)*', component: { render: () => null } },
  ] })
  await router.push('/')
  const saved = { trip: travel.state.trip, snapshot: travel.state.snapshot }
  const trip = saved.trip
  try {
    travel.state.snapshot = { snapshot_id: 'previous-snapshot' }
    for (const [currentTrip, disabled] of [
      [null, true],
      [{ ...trip, current_interest_snapshot: null }, true],
      [{ ...trip, current_interest_snapshot: {} }, true],
      [{ ...trip, current_interest_snapshot: { snapshot_id: '' } }, true],
      [{ ...trip, trip_id: 'other-trip', current_interest_snapshot: { snapshot_id: 'other-snapshot' } }, true],
      [{ ...trip, current_interest_snapshot: { snapshot_id: 'current-snapshot' } }, false],
    ]) {
      travel.state.trip = currentTrip
      const warnings: string[] = []
      const app = createSSRApp(component, {
        offers: [{ group: 'play', allowed: true }],
        tripId: trip.trip_id, jobId: 'coverage', current: true,
      }).use(router)
      app.config.warnHandler = (message) => warnings.push(message)
      const html = await renderToString(app)
      expect(/<button[^>]*\bdisabled\b/.test(html)).toBe(disabled)
      expect(html.includes('请刷新后再试')).toBe(disabled)
      expect(warnings.filter((message) => message.includes('Invalid prop'))).toEqual([])
    }
  } finally {
    Object.assign(travel.state, saved)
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
    expect(html).toContain('删除旧日期的时间')
    expect(html).toContain('删除旧日期的餐次')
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
      visit_duration: { minutes: 75, min: 75, max: 75, basis: 'park_projects',
        explanation: '按你选的 1 个项目估算：入园 45 分钟 + 节目 30 分钟 ≈ 75 分钟。' },
    },
    {
      activity_id: 'show',
      title: '园内节目',
      kind: 'session',
      start: 600,
      end: 630,
      origin: 'basket',
      parent_activity_id: 'park',
      visit_duration: { minutes: 30, min: 30, max: 30, basis: 'similar_programs', explanation: '参考同类演出。' },
    },
  ]
  const html = await renderToString(createSSRApp(component, { activities }))
  expect(html).toContain('09:00')
  expect(html).toContain('10:00')
  expect(html).toContain('v2-nested-sessions')
  expect(html).toContain('园内场次 · 包含在景区游览段中')
  expect(html).toContain('约 30 分钟（估计：参照同类节目）')
  expect(html).toContain('演出时长为估计值，以现场为准')
  expect(html).toContain('入园 45 分钟 + 节目 30 分钟')
  const details = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  const explanation = await renderToString(
    createSSRApp(details, {
      activities,
      plan: {
        costs: { known_total_minor: 0, unknown_count: 1, by_category: {}, items: [
          { activity_id: 'park', category: 'tickets', date: '2026-10-27', known: false,
            amount_minor: null, unit: 'person', quantity: 2, reason: 'price_rules_missing' },
        ] },
        assumptions: [{ code: 'in_park_transition_estimate', minutes: 15 }],
        interest_outcomes: [],
      },
    }),
  )
  expect(explanation).toContain('清明上河园的票价待确认，未计入')
  expect(explanation).toContain('暂无已知价格')
  expect(explanation).not.toContain('¥0.00')
  expect(explanation).toContain('园内项目之间按每次约 15 分钟走动预留，实际可能更长。')
})

for (const { scenario, explanation } of [
  { scenario: 'without an in-park meal', explanation: '未选园内项目，参考游览时长按最多 4 小时安排。' },
  { scenario: 'with an in-park meal', explanation: '园区停留共 240 分钟：自由游览 180 分钟（含入园） + 用餐 60 分钟。' },
]) {
  test(`capped park duration shows its explanation and dated program link ${scenario}`, async () => {
    const component = (await server.ssrLoadModule('/src/v2/components/VisitDuration.vue')).default
    const router = createRouter({ history: createMemoryHistory(), routes: [
      { path: '/:pathMatch(.*)*', component: { render: () => null } },
    ] })
    await router.push('/')
    const html = await renderToString(createSSRApp(component, {
      estimate: { minutes: 240, min: 240, max: 240, basis: 'data', capped: true, explanation },
      itemId: 'place:garden', kind: 'park_visit', date: '2026-11-21', suggestProjects: true,
    }).use(router))
    expect(html).toContain('240 分钟（依据：未选园内项目时的时长上限）')
    expect(html).toContain(`>${explanation}</small>`)
    expect(html).toContain('选几个想看的演出或景点，我按项目帮你算时间')
    expect(html).toContain('href="/item/place%3Agarden?date=2026-11-21#v2-program-heading"')
  })
}

test('S9 cost labels distinguish missing prices, explicit zero and a partially priced plan', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  for (const { items, total, unknown, expected } of [
    { items: [], total: 0, unknown: 0, expected: '暂无已知价格' },
    { items: [{ known: false, amount_minor: null }], total: 0, unknown: 1, expected: '暂无已知价格' },
    { items: [{ known: true, amount_minor: 0 }], total: 0, unknown: 0, expected: '预计待付¥0.00' },
    { items: [{ known: true, amount_minor: 12500 }, { known: false, amount_minor: null }],
      total: 12500, unknown: 1, expected: '已知待付¥125.00' },
  ]) {
    const costs = { items: items.map((item) => ({ date: '2026-10-27', unit: 'person', quantity: 2,
      category: 'tickets', reason: item.known ? null : 'price_rules_missing', ...item })),
      known_total_minor: total, unknown_count: unknown, by_category: {} }
    const html = await renderToString(createSSRApp(component, { activities: [], plan: { costs } }))
    expect(html.replace(/<[^>]*>/g, '')).toContain(expected)
    expect(html).not.toContain('当前已知估价')
    if (expected === '暂无已知价格') {
      expect(html).not.toContain('¥0.00')
      expect(html).not.toContain('按当前估价核算')
    }
  }
})

test('F14 category subtotals distinguish missing prices from known amounts', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const renderTotals = async (tickets: { known_count: number; known_total_minor: number; unknown_count: number }) => {
    const html = await renderToString(createSSRApp(component, { activities: [], costs: {
      items: [], known_count: 1 + tickets.known_count, known_total_minor: 2300 + tickets.known_total_minor,
      unknown_count: tickets.unknown_count, by_category: { tickets,
        local_transport: { known_count: 1, known_total_minor: 2300, unknown_count: 0 } },
    } }))
    return html.replace(/<[^>]*>/g, '')
  }
  const unknown = await renderTotals({ known_count: 0, known_total_minor: 0, unknown_count: 2 })
  expect(unknown).toContain('已知待付¥23.00')
  expect(unknown).toContain('门票待确认2 项票价待确认，未计入')
  expect(unknown).toContain('市内交通¥23.00')
  expect(unknown).not.toContain('¥0.00')
  expect(await renderTotals({ known_count: 1, known_total_minor: 1000, unknown_count: 1 }))
    .toContain('门票¥10.001 项票价待确认，未计入')
  expect(await renderTotals({ known_count: 1, known_total_minor: 0, unknown_count: 0 }))
    .toContain('门票¥0.00')
})

test('partly priced tickets name the omitted visits beside the subtotal before expanding details', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const activities = [
    { activity_id: 'old', item_id: 'repeat', title: '上次游览' },
    { activity_id: 'second', item_id: 'repeat', title: '天波杨府' },
    { activity_id: 'third', item_id: 'farm', title: '爱思嘉·农业嘉年华' },
  ]
  const items = activities.map((row, index) => ({ activity_id: row.activity_id, item_id: row.item_id,
    category: 'tickets', date: '2026-11-26', known: index === 0, amount_minor: index === 0 ? 30000 : null }))
  const html = await renderToString(createSSRApp(component, { activities, costs: {
    known_total_minor: 30000, unknown_count: 2, items, by_category: {},
  } }))
  const overview = html.split('<details')[0].replace(/<[^>]*>/g, '')
  expect(overview).toContain('门票¥300.00天波杨府、爱思嘉·农业嘉年华的票价待确认，未计入')
  expect(overview).not.toContain('上次游览')
})

test('cost card shows when the multi-day ticket starts', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const html = await renderToString(createSSRApp(component, { activities: [], costs: {
    items: [{ category: 'tickets', date: '2026-11-29', unit: 'ticket', quantity: 2, known: true,
      amount_minor: 0, reason: 'included_in_multiday_ticket', ticket_first_date: '2026-11-28' }],
    known_total_minor: 0, unknown_count: 0, by_category: {},
  } }))
  expect(html).toContain('已含在多日票中（11-28 起有效）')
})

test('cost card marks vendor-average estimates and dishes already counted in the same meal', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const html = await renderToString(createSSRApp(component, {
    activities: [{ activity_id: 'soup', title: '三狠汤' }, { activity_id: 'tea', title: '杏仁茶' }],
    costs: {
      items: [
        { activity_id: 'soup', category: 'food', date: '2026-11-30', unit: 'person', quantity: 3, known: true,
          amount_minor: 19500, price_basis: 'vendor_average' },
        { activity_id: 'tea', category: 'food', date: '2026-11-30', unit: 'person', quantity: 3, known: true,
          amount_minor: 0, reason: 'included_in_vendor_meal', shared_with: 'soup' },
      ],
      known_total_minor: 19500, unknown_count: 0, by_category: {},
    },
  }))
  const text = html.replace(/<[^>]*>/g, '')
  expect(text).toContain('餐饮 · 三狠汤¥195.00')
  expect(text).toContain('按店家人均估算，不是这道菜的价格，以实际消费为准')
  expect(text).toContain('餐饮 · 杏仁茶¥0.00')
  expect(text).toContain('和上一项在同一家店连着吃，已算在店家人均里')
})

test('cost card explains why an in-park meal price is unknown', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const html = await renderToString(createSSRApp(component, {
    activities: [{ activity_id: 'dinner', title: '晚饭' }],
    costs: {
      items: [{ activity_id: 'dinner', category: 'food', date: '2026-11-28', unit: 'person', quantity: 2,
        known: false, amount_minor: null, reason: 'in_park_dining_price_missing' }],
      known_total_minor: 0, unknown_count: 1, by_category: {},
    },
  }))
  expect(html).toContain('餐饮 · 晚饭')
  expect(html).toContain('园内餐饮价格未收录')
})

test('two meals at the same restaurant on one day read as lunch and dinner with their dishes', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const meal = (id: string, need: string, dish: string) => ({ activity_id: id, title: '黄家老店（西司店）', kind: 'meal',
    satisfies_meals: [`meal:2026-11-25:${need}`], meal_pick: { list: '开封特色必吃榜', rank: 1, dish } })
  const cost = (id: string) => ({ activity_id: id, category: 'food', date: '2026-11-25', unit: 'person', quantity: 4, known: true, amount_minor: 23600 })
  const html = await renderToString(createSSRApp(component, {
    activities: [meal('system:meal:2026-11-25:lunch:v16', 'lunch', '灌汤包'), meal('system:meal:2026-11-25:dinner:v16', 'dinner', '桶子鸡'),
      { activity_id: 'eat:food:x', title: '炒凉粉', kind: 'food', item_id: 'food:x', selected_vendor: { title: '梅利汴京烤鸭' } }],
    costs: { items: [cost('system:meal:2026-11-25:lunch:v16'), cost('system:meal:2026-11-25:dinner:v16'),
      { ...cost('eat:food:x'), item_id: 'food:x' }], known_total_minor: 70800, unknown_count: 0, by_category: {} },
  }))
  const text = html.replace(/<!--.*?-->/g, '').replace(/<[^>]+>/g, '')
  expect(text).toContain('餐饮 · 午饭 · 黄家老店（西司店）')
  expect(text).toContain('餐饮 · 晚饭 · 黄家老店（西司店）')
  expect(text).toContain('2026-11-25 · 推荐灌汤包 · ')
  expect(text).toContain('2026-11-25 · 推荐桶子鸡 · ')
  // a dish from the basket is not a planned meal: no meal label, no "推荐"
  expect(text).toContain('餐饮 · 炒凉粉')
  expect(text).toContain('2026-11-25 · 梅利汴京烤鸭 · ')
  expect(text.match(/推荐/g)).toHaveLength(2)
})

test('F14 budget distinguishes all unpriced items from a known zero and omits empty payments', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/BudgetSummary.vue')).default
  for (const { knownCount, unknownCount, label } of [
    { knownCount: 0, unknownCount: 2, label: '暂无已知价格' },
    { knownCount: 1, unknownCount: 0, label: '¥0.00' },
  ]) {
    const html = await renderToString(createSSRApp(component, { planSummary: {
      budget: { state: 'value' }, paid_included_minor: 0, known_outstanding_minor: 0, unknown_outstanding: [],
      estimated_pending: { state: unknownCount ? 'unknown' : 'known', known_total_minor: 0,
        known_count: knownCount, unknown_count: unknownCount },
      remaining_minor: 80000, complete: unknownCount === 0,
    } }))
    const text = html.replace(/<[^>]*>/g, '')
    expect(text).toContain((unknownCount ? '预算内已知待付' : '预算内预计待付') + label)
    expect(text).toContain(unknownCount ? '预计剩余待价格确认' : '预计剩余¥800.00')
    expect(text).not.toContain('已记付款')
    expect(text).not.toContain('已记欠款')
  }
})

test('S19 candidate displays the explanation instead of its reason code', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  const text = '多去龙亭约增加 70 分钟交通和等待，按均衡节奏未排入。'
  const html = await renderToString(createSSRApp(component, { activities: [], plan: {
    interest_outcomes: [{ item_id: 'place:longting', group: 'play', status: 'not_selected_soft',
      reason: 'pace_cost_exceeded', reason_text: text }],
    assumptions: [{ code: 'walking_data_missing', detail: '缺步行数据，未按少走路优化。' }],
  } }))
  expect(html).toContain(text)
  expect(html).not.toContain('缺步行数据，未按少走路优化。')
  expect(html).not.toContain('pace_cost_exceeded')
})

test('interest groups show only relevant dates across a year boundary and keep the reason for a missed visit', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  const html = await renderToString(createSSRApp(component, { activities: [], plan: {
    days: [{ date: '2026-12-31', activities: [] }, { date: '2027-01-01', activities: [{ satisfies_items: ['food:x'] }] }],
    interest_outcomes: [
      { item_id: 'food:x', group: 'eat', status: 'scheduled' },
      { item_id: 'place:y', group: 'play', status: 'outside_opening_hours', date: '2026-12-31', reason_text: '当天闭馆' },
    ],
  } }))
  const groups = html.split('<h3').slice(1).map((group) => group.replace(/<[^>]*>/g, ''))
  expect(groups).toHaveLength(2)
  expect(groups[0]).toContain('2026年12月31日')
  expect(groups[0]).toContain('当天闭馆')
  expect(groups[0]).not.toContain('2027年1月1日')
  expect(groups[1]).toContain('2027年1月1日')
  expect(groups[1]).not.toContain('2026年12月31日')
})

test('budget separates a reported balance, a narrower category scope and outstanding payments', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/BudgetSummary.vue')).default
  const html = await renderToString(createSSRApp(component, {
    costs: { known_total_minor: 15000, unknown_count: 0, items: [
      { category: 'tickets' }, { category: 'lodging' },
    ] },
    planSummary: {
      budget: { state: 'value', value: { mode: 'remaining', amount_minor: 50000 } },
      cap_minor: 150000, included_categories: ['tickets'], paid_included_minor: 3000,
      known_outstanding_minor: 2000, unknown_outstanding: ['first'],
      estimated_pending: { state: 'known', known_total_minor: 10000, unknown_count: 0 },
      remaining_minor: 45000, complete: false,
    },
  }))
  const text = html.replace(/<[^>]*>/g, '')
  for (const line of ['设定余额 ¥500.00', '已记付款¥30.00', '已记欠款¥20.00', '金额待确认的欠款1 笔',
    '预算内预计待付¥100.00', '计入门票', '按已知费用预计剩余¥350.00']) expect(text).toContain(line)
  expect(text).not.toContain('¥1500.00')
})

test('planned stay renders the FlyAI reference price and labels its time as a query', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/PlannedStayCard.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { render: () => null } }] })
  const app = createSSRApp(component, { stay: {
    night_date: '2026-11-21', kind: 'hotel_candidate', booked: false, selection: 'system_recommended',
    place: { label: '候选客栈' }, quoted_at: '2026-11-18T08:00:00Z',
    quote: { known: true, amount_minor: 15400, unit: 'room_night', price_basis: 'display_reference' },
  } })
  app.use(router)
  const html = await renderToString(app)
  expect(html).toContain('参考价 ¥154 / 晚（飞猪展示价，以预订页为准）')
  expect(html).toContain('查询</small>')
})

test('multiday rendering keeps endpoints, lodging transfer legs, weather and all cost units', async () => {
  const days = [{ date: '2026-10-27', activities: transferActivities, transfers: [
    { ...transferLeg(), from_activity_id: null, to_activity_id: 'park' },
    { ...transferLeg(), from_activity_id: 'market', to_activity_id: null },
  ], start: { label: '我的出发点' }, end: { label: '已订酒店' } },
  { date: '2026-10-28', activities: [], start: { label: '已订酒店' }, end: { label: '返程终点' } }]
  const component = (await server.ssrLoadModule('/src/v2/components/PlanDays.vue')).default
  const html = await renderToString(createSSRApp(component, { days, weather: [{ date: '2026-10-27', status: 'ok',
    data: { temp_min: 8, temp_max: 19, text_day: '多云' } }] }))
  expect(html).toContain('第1天 · 2026-10-27')
  expect(html).toContain('第2天 · 2026-10-28')
  expect(html).toContain('8–19°C · 多云')
  expect(html).toMatch(/data-testid="day-start"[^>]*><small>起点<\/small><strong>我的出发点<\/strong>/)
  expect(html).toMatch(/data-testid="day-end"[^>]*><small>终点<\/small><strong>已订酒店<\/strong>/)
  expect(html.match(/data-testid="transfer-row"/g)).toHaveLength(2)
  const details = (await server.ssrLoadModule('/src/v2/components/PlanDetails.vue')).default
  const costRouter = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }] })
  await costRouter.push('/')
  const offsetNote = '已按 11 月 19 日记录的已付费用冲抵'
  const costs = {
    expense_offset_note: offsetNote,
    known_total_minor: 1500, unknown_count: 1,
    by_category: { lodging: { known_total_minor: 0, unknown_count: 0 }, local_transport: { known_total_minor: 1500, unknown_count: 0 } },
    items: [{ night: '2026-10-27', date: '2026-10-27', category: 'lodging', unit: 'room_night', quantity: 1,
      known: true, amount_minor: 0, covered_by_expense_id: 'paid' },
    { transfer: 'trip-leg', date: '2026-10-27', category: 'local_transport', unit: 'vehicle', quantity: 1, known: true, amount_minor: 1500 },
    { activity_id: 'park', date: '2026-10-27', category: 'tickets', unit: 'person', quantity: 2,
      known: false, amount_minor: null, reason: 'party_breakdown_needed' }],
  }
  const budgetSummary = { budget: { state: 'value' }, paid_included_minor: 20000, known_outstanding_minor: 0,
    unknown_outstanding: [], estimated_pending: { state: 'unknown', known_total_minor: 1500, unknown_count: 1 },
    remaining_minor: 80000, complete: false, notes: [offsetNote] }
  const result = await renderToString(createSSRApp(details, { activities: transferActivities,
    plan: { days, costs, budget_summary: budgetSummary, is_current_input: false } }).use(costRouter))
  for (const text of ['已订酒店', '1 间夜', '1 辆车', '2 人', '你已支付，预计待付费用里已扣除', '请填写人群构成', '清明上河园的票价待确认，未计入'])
    expect(result).toContain(text)
  expect(result).toContain('data-testid="budget-summary"')
  expect(result).toContain('已记付款</dt><dd>¥200.00')
  expect(result.split(offsetNote)).toHaveLength(2)
  expect(result).not.toContain('安排所用的信息有变化，请重新安排行程再看预算')
  expect(result).toContain('href="/trip/requirements#party" class="text-link">填写人群构成，按优惠票价估算 →</a>')
})

test('a day starting at its first stop gives a route to that stop and shows no start or end row', async () => {
  const place = (lon: number) => ({ label: '清明上河园', lon, lat: 34.81, coordinate_system: 'gcj02' })
  const activities = [
    { ...transferActivities[0], place: place(114.33) },
    { ...transferActivities[2], place: { ...place(114.35), label: '鼓楼夜市' } },
  ]
  const component = (await server.ssrLoadModule('/src/v2/components/Timeline.vue')).default
  const open = await renderToString(createSSRApp(component, { activities, start: null, end: null }))
  expect(open.match(/data-testid="first-stop-route"/g)).toHaveLength(1)
  expect(open).toMatch(/data-testid="first-stop-route"[\s\S]*自行前往第一站[\s\S]*清明上河园/)
  expect(open).not.toContain('data-testid="day-start"')
  expect(open).not.toContain('data-testid="day-end"')
  // 有具体起点的天，或旧行程没有起点字段：不出这条导航
  for (const start of [{ label: '开封北站' }, undefined]) {
    const html = await renderToString(createSSRApp(component, { activities, start }))
    expect(html).not.toContain('first-stop-route')
  }
})

test('known full-price ticket estimates explain discounts and link to the party field', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }] })
  await router.push('/')
  const item = { category: 'tickets', date: '2026-10-27', unit: 'ticket', quantity: 2, known: true, amount_minor: 24000 }
  const render = (estimated: boolean) => renderToString(createSSRApp(component, { activities: [], costs: {
    known_total_minor: 24000, known_count: 1, unknown_count: 0, full_price_estimate_count: Number(estimated),
    by_category: { tickets: { known_total_minor: 24000, known_count: 1, unknown_count: 0 } },
    items: [estimated ? { ...item, reason: 'full_price_no_breakdown' } : item],
  } }).use(router))

  const estimate = await render(true)
  expect(estimate).toContain('<span>¥240.00</span>')
  expect(estimate).toContain('<p class="v2-muted">按全价估算（未填人群构成），有学生、老人、儿童可能更便宜</p>')
  expect(estimate).toContain('href="/trip/requirements#party" class="text-link">填写人群构成，按优惠票价估算 →</a>')
  expect(await render(false)).not.toContain('/trip/requirements#party')
})

test('covers preserve HTTPS media and local static paths and show typed placeholders without media', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/Cover.vue')).default
  const gallery = await renderToString(
    createSSRApp(component, { title: '清明上河园', type: 'place', useFallback: false }),
  )
  expect(gallery).toContain('v2-cover-placeholder')
  expect(gallery).not.toContain('<img')
  for (const source of [
    'https://www.qingmings.com/images/index_q_02_2.jpg',
    'http://127.0.0.1:8127/api/v2/media/test.jpg',
    '/images/scenics/qingming.jpg',
  ]) {
    const html = await renderToString(
      createSSRApp(component, {
        title: '清明上河园',
        type: 'place',
        preferMedia: true,
        media: { path: source, kind: 'image', usage_scope: '不公开，仅供校内演示' },
      }),
    )
    expect(html).toContain(`src="${source}"`)
    expect(html).not.toContain('v2-cover-placeholder')
    expect(html).not.toContain('仅校内演示')
  }
  const card = await renderToString(createSSRApp(component, {
    title: '清明上河园', type: 'place',
    media: { path: 'https://www.qingmings.com/images/index_q_02_2.jpg', kind: 'image', usage_scope: '不公开，仅供校内演示' },
  }))
  expect(card).toContain('src="/images/thumbs/scenics/qingming.webp"')
  expect(card).not.toContain('仅校内演示')
  const photoOnly = await renderToString(createSSRApp(component, {
    title: '没有插画的景区', type: 'place',
    media: { path: 'https://media.example.test/only.jpg', kind: 'image', usage_scope: '不公开，仅供校内演示' },
  }))
  expect(photoOnly).toContain('src="https://media.example.test/only.jpg"')
  expect(photoOnly).not.toContain('仅校内演示')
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

test('home rails request two filtered first pages, while catalog and search use a single grid request', async () => {
  const originalFetch = globalThis.fetch
  const requests: Record<string, string>[] = []
  globalThis.fetch = async (url) => {
    const request = new URL(String(url), 'http://127.0.0.1')
    expect(request.pathname).toBe('/api/v2/catalog')
    requests.push(Object.fromEntries(request.searchParams))
    return Response.json({ items: [], total: 0 })
  }
  try {
    const home = await render('Catalog', '/')
    expect(requests.splice(0)).toEqual(
      ['place', 'food'].map((type) => ({ type, q: '', offset: '0', limit: '48',
        ...(type === 'food' ? { has_vendor: 'true' } : {}),
      })),
    )
    expect(home).toContain('v2-catalog-groups')
    expect(home).not.toContain('v2-pagination')
    for (const [path, type, q, filters] of [
      ['/?type=place', 'place', '', {}],
      [`/?q=${encodeURIComponent('炒凉粉')}`, '', '炒凉粉', {}],
      [`/?q=${encodeURIComponent('第一楼')}`, '', '第一楼', {}],
      [`/?q=${encodeURIComponent('中华巨马')}`, '', '中华巨马', {}],
      ['/catalog', '', '', { has_vendor: 'true', include_vendors: 'false', include_programs: 'false' }],
    ] as const) {
      const grid = await render('Catalog', path)
      expect(requests.splice(0)).toEqual([{ type, q, offset: '0', limit: '12', ...filters }])
      expect(grid).not.toContain('v2-catalog-groups')
      expect(grid).toContain('v2-pagination')
    }
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('park programs render a dated row, collapse extra times and hide rows without sessions', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/ParkPrograms.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/item/:id', component }] })
  const date = '2026-10-27'
  await router.push('/item/place:garden')
  const program = { name: '测试演出', item_id: 'program:dated', stage_name: '测试舞台' }
  const sessions = [
    { session_id: 'first', starts_at: `${date}T09:00:00+08:00`, ends_at: `${date}T09:10:00+08:00`, business_date: date },
    { session_id: 'second', starts_at: `${date}T10:00:00+08:00`, estimated_minutes: 15, business_date: date },
  ]
  const programs = [{ ...program, sessions }, { name: '测试无场次', item_id: 'program:undated', sessions: [] }]
  const html = await renderToString(createSSRApp(component, { programs, date, priority: 'want' }).use(router))
  for (const text of ['09:00 起 2 场', '09:00 — 09:10 · 10 分钟', '10:00 · 约 15 分钟（估计）', '测试舞台',
    '加入素材篮：测试演出', '该日暂无场次（1 项）']) expect(html).toContain(text)
  expect(html).not.toContain('测试无场次')
})

test('catalog cards show a food vendor count only when a shop sells the dish', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CatalogCard.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/item/:id', component }] })
  await router.push('/item/food:fixture')
  for (const vendorCount of [0, 2]) {
    const item = { item_id: 'food:fixture', item_type: 'food', title: '测试菜', vendor_count: vendorCount, status: {} }
    const html = await renderToString(createSSRApp(component, { item }).use(router))
    expect(html.includes(`${vendorCount} 家店有售`)).toBe(vendorCount > 0)
  }
})

test('catalog cards use local illustrations for demo foods without a cover', async () => {
  const demoFoods: CatalogItem[] = JSON.parse(await readFile(new URL('./fixtures/demo-catalog-foods.json', import.meta.url), 'utf8'))
  const component = (await server.ssrLoadModule('/src/v2/components/CatalogCard.vue')).default
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/item/:id', component }],
  })
  await router.push('/item/food:food_chaoliangfen')
  const files = ['chaoliangfen', 'xiaolongbao']
  for (const [index, item] of demoFoods.entries()) {
    const html = await renderToString(createSSRApp(component, { item }).use(router))
    expect(html).toContain(`src="/images/thumbs/foods/${files[index]}.webp"`)
    expect(html).toContain(`alt="${item.title}"`)
    expect(html).toContain('loading="lazy"')
    expect(html).not.toContain('v2-cover-placeholder')
    const rail = await renderToString(createSSRApp(component, { item, eager: true }).use(router))
    expect(rail).toContain('loading="eager"')
  }
})

test('assistant portrait is decorative and the floating entry keeps its accessible name', async () => {
  const component = (await server.ssrLoadModule('/src/v2/App.vue')).default
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }],
  })
  await router.push('/guide')
  const html = await renderToString(createSSRApp(component).use(router))
  expect(html).toContain('aria-label="问小汴梁"')
  expect(html).toContain('<img src="/images/assistant/xiaobianliang-character-small.webp" alt="">')
  const map = await render('Guide', '/guide')
  expect(map).toContain('<h1>此行地图</h1>')
  expect(map).not.toContain('>问小汴梁</a>')
  const assistant = await render('Assistant', '/assistant')
  expect(assistant).toContain('aria-label="小汴梁对话"')
  expect(assistant).toContain('xiaobianliang-idle.webp')
  expect(assistant).toMatch(/<img[^>]+alt=""/)
  expect(assistant).toContain('aria-label="旅行操作"')
})

test('maintenance route renders the password prompt in a separate shell', async () => {
  const root = (await server.ssrLoadModule('/src/v2/App.vue')).default
  const maintenance = (await server.ssrLoadModule('/src/v2/pages/CatalogMaintenance.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/admin/catalog', component: maintenance, meta: { maintenance: true } },
  ] })
  await router.push('/admin/catalog')
  const html = await renderToString(createSSRApp(root).use(router))
  expect(html).toContain('维护口令')
  expect(html).toContain('type="password"')
  expect(html).not.toContain('主导航')
  expect(html).not.toContain('问小汴梁')
  expect(html).not.toContain('素材篮')
})

test('maintenance change detail renders diffs, issue targets and a readonly receipt', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/MaintenanceChanges.vue')).default
  const detail = {
    change_set_id: 'revision-1', title: '核对资料', status: 'published', source_note: '本地示例',
    created_at: '2026-11-19T08:00:00+08:00', published_at: '2026-11-19T09:00:00+08:00',
    changes: [{ change_id: 'change-1', object_type: 'place', object_id: 'place-1', operation: 'update',
      diff: { coordinate_system: { before: null, after: 'unknown' } } }],
    errors: [], warnings: [{ change_id: 'change-1', code: 'possible_duplicate_session', session_ids: ['session-1'] }],
    gap_recheck: { checked: 2, resolved: 1 },
  }
  const html = await renderToString(createSSRApp(component, { detail, busy: false }))
  expect(html).toContain('href="#maintenance-change-change-1"')
  expect(html).toContain('id="maintenance-change-change-1"')
  expect(html).toContain('可能存在同一节目在同一时间开演的重复场次。 · session-1')
  expect(html).toContain('>空</span>')
  expect(html).toContain('>未知</span>')
  expect(html).toContain('重检缺口 2 个：补齐 1、仍待补 1')
  expect(html).not.toContain('已不适用')
  expect(html).not.toContain('<button')
})

test('assistant renders only the visible answer and each receipt once with current questions and preview links', async () => {
  const previous = {
    messages: travel.state.messages,
    assistantResponse: travel.state.assistantResponse,
    questions: travel.state.questions,
    answerRejections: travel.state.answerRejections,
  }
  try {
    travel.state.messages = [
      {
        id: 'message',
        role: 'assistant',
        text: '保留原文\n第二行\n\n实际已保存\n实际待确认\n实际未采用\n请到方案页确认',
        visible_answer: '保留原文\n第二行',
        outcome_lines: [
          { kind: 'saved', text: '实际已保存' },
          { kind: 'proposal', text: '实际待确认' },
          { kind: 'not_applied', text: '实际未采用' },
          { kind: 'confirmation_required', text: '请到方案页确认' },
        ],
        retry: { text: '原问题', channel: 'text', page_context: { route: '/' } },
      },
    ]
    travel.state.assistantResponse = {
      proposals: [],
      confirmation_buttons: [{ kind: 'candidate', candidate_id: 'preview' }],
      candidate: null,
      job: null,
    }
    travel.state.questions = [
      {
        question_id: 'budget-question',
        fields: ['budget'],
        status: 'open',
        card: {
          title: '预算口径待确认',
          prefill: { amount_minor: 30000, currency: 'CNY' },
          missing_parts: ['per', 'period', 'mode'],
        },
      },
    ]
    travel.state.answerRejections = [{ field: 'party', reason: 'invalid_value' }]
    const html = await render('Assistant', '/assistant')
    expect(html).toContain('保留原文\n第二行')
    expect(html).toContain('v2-outcome-saved')
    expect(html).toContain('v2-outcome-proposal')
    expect(html).toContain('v2-outcome-not-applied')
    expect(html).toContain('v2-outcome-hint')
    for (const text of ['保留原文\n第二行', '实际已保存', '实际待确认', '实际未采用', '请到方案页确认'])
      expect(html.split(text)).toHaveLength(2)
    expect(html).toMatch(/>\s*重试\s*<\/button>/)
    expect(html).toContain('href="/trip/candidates/preview"')
    expect(html).not.toMatch(/<button[^>]*>\s*确认这个方案\s*<\/button>/)
    expect(html).toContain('预算是按总额还是每人、全程还是每天，还需要你确认')
    expect(html).toContain('value="300"')
    expect(html).toContain('每人还是所有人')
    expect(html).toContain('全程还是每天')
    expect(html).toContain('总预算还是剩余预算')
    expect(html).toContain('人数：填写内容不符合要求')
    expect(html).toContain('浏览器不支持录音，请输入文字')
  } finally {
    Object.assign(travel.state, previous)
  }
})

test('assistant time and party card shows only dates and party', async () => {
  const questions = travel.state.questions
  try {
    travel.state.questions = [
      { question_id: 'feedback', fields: ['walking_limit', 'pace', 'rest'], status: 'open', card: { title: '调整偏好' } },
      { question_id: 'location', fields: ['start_point'], status: 'open', card: { title: '重排起点', purpose: 'replan_location' } },
      { question_id: 'dates', fields: ['dates'], status: 'open', card: { title: '重排日期', purpose: 'replan_dates' } },
      { question_id: 'date-and-party', fields: ['dates', 'party'], status: 'open', card: { title: '先定时间和人数' } },
    ]
    const html = await render('Assistant', '/assistant')
    for (const name of ['步行上限', '节奏', '休息']) expect(html).toContain(`${name}状态：可不填`)
    expect(html.match(/>\s*添加要求\s*<\/button>/g)).toHaveLength(3)
    expect(html).not.toContain('最多步行（公里）')
    expect(html).not.toContain('需要固定休息')
    expect(html).toContain('起点状态：待填写')
    expect(html).toContain('日期状态：待填写')
    expect(html).toContain('aria-label="开始日期"')
    expect(html).toContain('人数状态：待填写')
    expect(html).not.toContain('aria-label="每日开始"')
    expect(html).not.toContain('aria-label="每日结束"')
    expect(html).not.toContain('交通方式状态：')
    expect(html).not.toMatch(/填写要求|未设置|明确填写|(?:起点|日期)设置/)
  } finally {
    travel.state.questions = questions
  }
})

test('assistant hides absent answer bodies and falls back only when outcomes are missing', async () => {
  const messages = travel.state.messages
  const assistantResponse = travel.state.assistantResponse
  try {
    travel.state.assistantResponse = null
    for (const visible_answer of [null, '', undefined]) {
      travel.state.messages = [{
        id: 'message', role: 'assistant', text: '兼容文本\n人数：2 人', visible_answer,
        outcome_lines: [{ kind: 'saved', text: '人数：2 人' }],
      }]
      const html = await render('Assistant', '/assistant')
      expect(html).not.toContain('data-testid="assistant-text"')
      expect(html).not.toContain('兼容文本')
      expect(html.split('人数：2 人')).toHaveLength(2)
    }
    travel.state.messages = [{
      id: 'message', role: 'assistant', text: '空卡片不回退', visible_answer: null, outcome_lines: [],
    }]
    const empty = await render('Assistant', '/assistant')
    expect(empty).not.toContain('data-testid="assistant-text"')
    expect(empty).not.toContain('空卡片不回退')
    travel.state.messages = [{ id: 'legacy', role: 'assistant', text: '旧版文本\n原样保留' }]
    expect(await render('Assistant', '/assistant')).toContain('旧版文本\n原样保留')
  } finally {
    travel.state.messages = messages
    travel.state.assistantResponse = assistantResponse
  }
})

test('S26 a closed regular segment does not read as a whole-day closure', async () => {
  const { closedLabel } = await server.ssrLoadModule('/src/v2/utils.ts')
  const lunch = { basis: 'regular', closed: true }
  const dinner = { basis: 'regular', closed: false }
  expect(closedLabel(lunch, [lunch, dinner], '停业')).toBe('这一时段停业，当天其他时段照常')
  expect(closedLabel(lunch, [lunch], '闭馆 / 停业')).toBe('闭馆 / 停业')
  const other = { basis: 'regular', closed: true }
  expect(closedLabel(lunch, [lunch, other], '停业')).toBe('停业')
  const dated = { basis: 'dated', closed: true }
  expect(closedLabel(dated, [dated, dinner], '停业')).toBe('停业')
})

test('TI1 cost card shows included_in_park_ticket program at zero without pending-price warning', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/CostsCard.vue')).default
  const html = await renderToString(createSSRApp(component, {
    activities: [
      { activity_id: 'park', item_id: 'place:qms', title: '清明上河园' },
      { activity_id: 'show', item_id: 'program:wyw', title: '王员外招婿' },
    ],
    costs: {
      items: [
        { activity_id: 'park', item_id: 'place:qms', category: 'tickets', date: '2026-12-12', unit: 'person',
          quantity: 2, known: true, amount_minor: 24000 },
        { activity_id: 'show', item_id: 'program:wyw', category: 'tickets', date: '2026-12-12', unit: 'person',
          quantity: 2, known: true, amount_minor: 0, reason: 'included_in_park_ticket', covered_by: 'tkt_d8_qms_day' },
      ],
      known_total_minor: 24000, known_count: 2, unknown_count: 0,
      by_category: { tickets: { known_total_minor: 24000, known_count: 2, unknown_count: 0 } },
    },
  }))
  const text = html.replace(/<[^>]*>/g, '')
  expect(text).toContain('门票¥240.00')
  expect(text).toContain('门票 · 王员外招婿¥0.00')
  expect(text).toContain('已含在景区门票中')
  expect(text).not.toContain('票价待确认')
})

test('TI1 maintenance labels cover program_ticket_inclusion and validation issues', async () => {
  const { objectTypeLabel, issueDescription } = await server.ssrLoadModule('/src/v2/maintenance.ts')
  expect(objectTypeLabel('program_ticket_inclusion')).toBe('节目门票归属')
  expect(issueDescription({ change_id: '1', code: 'program_place_required' })).toContain('所属景区')
  expect(issueDescription({ change_id: '1', code: 'conflicting_ticket_inclusion' })).toContain('冲突收费归属')
  expect(issueDescription({ change_id: '1', code: 'ticket_coverage_inclusion_conflict' })).toContain('票务覆盖')
  expect(issueDescription({ change_id: '1', code: 'generic_inclusion_with_multiple_park_tickets' })).toContain('多种入园票')
})

test('UX4 compact meals without estimates respect party breakdown and adjustment availability', async () => {
  const component = (await server.ssrLoadModule('/src/v2/components/Timeline.vue')).default
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/:pathMatch(.*)*', component: { render: () => null } },
  ] })
  await router.push('/')
  const saved = travel.state.requirements
  const savedTrip = travel.state.trip
  const renderMeals = async (adjustDurations: boolean) => renderToString(createSSRApp(component, {
    compact: true, adjustDurations, activities: [
      { activity_id: 'lunch', title: '午饭', kind: 'meal', start: 720, end: 780 },
      { activity_id: 'snack', title: '小吃', kind: 'visit', item_id: 'food:snack', start: 810, end: 840 },
    ],
  }).use(router))
  try {
    travel.state.trip = { trip_id: 'meal-trip' }
    travel.state.requirements = { fields: {} }
    expect(await renderMeals(true)).not.toContain('多人用餐建议')
    travel.state.requirements.fields.party = { state: 'value', value: { breakdown: { adult: 2, child: 1, senior: 1 } } }
    expect(await renderMeals(false)).not.toContain('多人用餐建议')
    const html = await renderMeals(true)
    expect(html.match(/多人用餐建议/g)).toHaveLength(2)
    expect(html).toMatch(/href="\/trip\/requirements#meal_authorizations"[^>]*>调整用餐时段<\/a>/)
    expect(html).toContain('duration_item=food:snack&amp;duration_minutes=75&amp;duration_preset=1&amp;duration_trip_id=meal-trip&amp;duration_base=none#visit_durations')
  } finally {
    travel.state.trip = savedTrip
    travel.state.requirements = saved
  }
})
