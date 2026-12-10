import { existsSync } from 'node:fs'
import { test, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { watch } from 'vue'
import { ApiError, createClient, errorMessage } from '../../src/v2/client'
import { clockToMinute, FIELD_LABELS, fieldLabel, minuteToClock, OUTCOME_LABELS } from '../../src/v2/utils'
import { createTravelStore, safeStorage } from '../../src/v2/store'
import { dateRange, draftState, emptyFormFields, fieldChange, formFieldStatus, mealDraft, mealDraftValue } from '../../src/v2/requirements'
import { fallbackCover, selectRailItems } from '../../src/v2/coverFallback'
import type { CatalogItem } from '../../src/v2/types'
import { amapMarkerLink, endpointFromMap, endpointFromResult, searchResults, type MapPoint } from '../../src/v2/endpoint'
import { foodPriceText, supplyBasis } from '../../src/v2/foodDetail'
import { priceReason } from '../../src/v2/tripDetails'
import { changeSetActions, formatFactValue, gapRecheckSummary, issueDescription, maintenanceErrorMessage,
  safeMaintenanceMessage } from '../../src/v2/maintenance'
import { gcjPosition, type AmapSdk } from '../../src/v2/amap'
import { locationUsable, markerUrl, navigationUrl, type MapLocation } from '../../src/v2/mapLocation'
import { groupMapMarkers, tripMapStops, type MapStop } from '../../src/v2/tripMap'
import type { Activity } from '../../src/v2/types'

test('traveler labels cover every review issue and interest outcome reason', async () => {
  const source = (path: string) => readFile(new URL(`../../../server/bianliang/${path}`, import.meta.url), 'utf8')
  const [review, contract, service, scoring, notices, preparation, meals, multiday] = await Promise.all([
    source('planning/review.py'), source('planner/contract.py'), source('planning/service.py'),
    source('planner/scoring.py'), source('planning/timing_notices.py'), source('planning/prepare.py'),
    source('planning/meal_candidates.py'), source('planning/multiday.py'),
  ])
  const reviewCodes = [...review.matchAll(/self\.issue\(([^,\n]+)/g)].flatMap(([, expression]) => {
    if (expression === 'f"{activity.kind}_outside_park"') {
      const kinds = contract.match(/class Activity\([\s\S]*?kind: Literal\[([^\]]+)\]/)?.[1] ?? ''
      expect(kinds).not.toBe('')
      return [...kinds.matchAll(/"([a-z_]+)"/g)].map(([, kind]) => `${kind}_outside_park`)
    }
    const codes = [...expression.matchAll(/"([a-z_]+)"/g)].map(([, code]) => code)
    expect(codes.length, expression).toBeGreaterThan(0)
    return codes
  })
  const outcomeReasons = [...`${service}\n${scoring}\n${notices}`.matchAll(
    /(?:"reason"\s*:|\breason=|\["reason"\]\s*=)\s*"([a-z_]+)"/g,
  )].map(([, code]) => code).filter((code) => code !== 'review_rejected')
  const gapFields = [...`${preparation}\n${meals}\n${multiday}`.matchAll(
    /(?:\.gap\(|"field"\s*:\s*|trip_gap\(snapshot_id, [^,]+, )"([a-z_]+)"/g,
  )].map(([, field]) => field)
  expect(reviewCodes.length).toBeGreaterThan(40)
  expect(outcomeReasons.length).toBeGreaterThan(10)
  expect(gapFields).toContain('entry_authorizations')
  for (const code of new Set([...reviewCodes, ...outcomeReasons, ...gapFields])) {
    expect(Object.hasOwn(FIELD_LABELS, code), code).toBe(true)
    expect(fieldLabel(code), code).toMatch(/\p{Script=Han}/u)
    expect(fieldLabel(code), code).not.toMatch(/[a-z]/i)
  }
  for (const label of Object.values(OUTCOME_LABELS)) {
    expect(label).toMatch(/\p{Script=Han}/u)
    expect(label).not.toMatch(/[a-z]/i)
  }
  expect(fieldLabel('future_issue')).toBe('其他原因')
  expect(fieldLabel('constructor')).toBe('其他原因')
})

test('multiday ticket price reason includes the first date when supplied', () => {
  expect(priceReason('included_in_multiday_ticket', '2026-11-20')).toBe('已含在多日票中（2026-11-20 起有效）')
  expect(priceReason('included_in_multiday_ticket')).toBe('已含在多日票中')
  expect(priceReason('included_in_ticket')).toBe('已含在通票中')
})

test('maintenance buttons follow validation status and error count', () => {
  expect(changeSetActions('draft', 0)).toEqual({ canValidate: true, canPublish: false })
  expect(changeSetActions('validated', 0)).toEqual({ canValidate: true, canPublish: true })
  expect(changeSetActions('validated', 1)).toEqual({ canValidate: true, canPublish: false })
  expect(changeSetActions('published', 0)).toEqual({ canValidate: false, canPublish: false })
  expect(changeSetActions('rejected', 0)).toEqual({ canValidate: false, canPublish: false })
})

test('maintenance diffs distinguish unknown, null, zero and false', () => {
  expect([formatFactValue('unknown'), formatFactValue(null), formatFactValue(0), formatFactValue(false)])
    .toEqual(['未知', '空', '0', 'false'])
  expect(JSON.parse(formatFactValue({ values: ['unknown', null, 0] }))).toEqual({ values: ['未知', '空', 0] })
})

test('maintenance translates structure errors and preserves field paths', () => {
  const describe = (type: string, loc: (string | number)[], msg: string) => issueDescription({
    change_id: 'change', code: 'invalid_structure', errors: [{ type, loc, msg }],
  })
  expect(describe('missing', ['name'], 'Field required')).toBe('缺少必填字段 name')
  expect(describe('literal_error', ['coordinate_system'], "Input should be 'gcj02', 'wgs84' or 'unknown'"))
    .toBe('coordinate_system 只能是 gcj02、wgs84、unknown')
  expect(describe('literal_error', ['coordinate_system'], 'Invalid choice')).toBe('coordinate_system 的取值不在允许范围内')
  expect(describe('string_type', ['media', 0, 'url'], 'Input should be a valid string')).toBe('media.0.url 应为 文本')
  for (const [type, expected] of Object.entries({
    int_type: 'value 应为 整数', int_parsing: 'value 应为 整数', float_parsing: 'value 应为 小数',
    bool_parsing: 'value 应为 是或否', list_type: 'value 应为 列表', dict_type: 'value 应为 对象',
    extra_forbidden: '不认识的字段 value', date_from_datetime_parsing: 'value 日期格式不对',
    time_parsing: 'value 时间格式不对', datetime_from_date_parsing: 'value 日期时间格式不对',
    value_error: 'value 格式不对（原文：Details）',
  })) {
    expect(describe(type, ['value'], 'Details')).toBe(expected)
  }
})

test('maintenance describes known warnings and falls back for unknown codes', () => {
  expect(issueDescription({ change_id: 'change', code: 'no_field_changes' }))
    .toBe('与现有资料完全相同，发布后只增加版本号')
  expect(issueDescription({ change_id: 'change', code: 'unknown_code' })).toBe('校验未通过（unknown_code）')
})

test('maintenance recheck summary uses the checked and resolved counts', () => {
  expect(gapRecheckSummary({ checked: 0, resolved: 0 })).toBe('没有需要重检的缺口')
  expect(gapRecheckSummary({ checked: 3, resolved: 2 })).toBe('重检缺口 3 个：补齐 2、仍待补 1')
})

test('maintenance requests show fixed error copy without echoing diagnostics', () => {
  expect(maintenanceErrorMessage(401, 'synthetic-secret')).toBe('维护口令不正确')
  expect(maintenanceErrorMessage(503, 'maintenance_disabled'))
    .toBe('维护功能未开启：需要在服务器环境变量中设置 BL_MAINTAINER_TOKEN 后重启后端')
  expect(maintenanceErrorMessage(503, 'synthetic-secret')).toBe('维护请求失败，请刷新页面后重试。')
  expect(safeMaintenanceMessage(new Error('synthetic-secret'))).toBe('维护请求失败，请刷新页面后重试。')
})


const position: MapLocation = { lon: 114.35, lat: 34.8, label: '我的位置', coordinate_system: 'gcj02',
  accuracy_m: 200, obtained_at: new Date().toISOString(), method: 'gps' }

test('Amap navigation encodes targets, modes and only usable origins', () => {
  for (const [mode, expected] of [['walk', 'walk'], ['taxi', 'car'], ['drive', 'car'], ['transit', 'bus'],
    ['bike', 'ride'], [undefined, 'car']]) {
    const url = new URL(navigationUrl([114.4, 34.9], '景区,东门', mode, position))
    expect(url.origin + url.pathname).toBe('https://uri.amap.com/navigation')
    expect(Object.fromEntries(url.searchParams)).toEqual({ to: '114.4,34.9,景区，东门', mode: expected,
      from: '114.35,34.8,我的位置', coordinate: 'gaode', src: 'bianliangyouji', callnative: '1' })
  }
  for (const from of [undefined, { ...position, method: 'IP' }, { ...position, accuracy_m: 201 }]) {
    expect(new URL(navigationUrl([114.4, 34.9], '景区', 'walk', from)).searchParams.has('from')).toBe(false)
  }
})

test('Amap marker links encode the position and a comma in the name', () => {
  const url = new URL(markerUrl([114.4, 34.9], '景区,东门 & 售票处'))
  expect(url.origin + url.pathname).toBe('https://uri.amap.com/marker')
  expect(Object.fromEntries(url.searchParams)).toEqual({ position: '114.4,34.9', name: '景区，东门 & 售票处',
    coordinate: 'gaode', src: 'bianliangyouji', callnative: '1' })
})

test('location accuracy and age have inclusive 200m and exclusive 15 minute limits', () => {
  const obtained = Date.parse(position.obtained_at)
  expect(locationUsable(position, obtained + 14 * 60000 + 59000)).toBe(true)
  expect(locationUsable(position, obtained + 15 * 60000)).toBe(false)
  for (const change of [{ accuracy_m: 201 }, { accuracy_m: null }, { method: 'coarse_ip' }, { lon: 181 },
    { coordinate_system: 'wgs84' }, { obtained_at: 'invalid' }]) {
    expect(locationUsable({ ...position, ...change }, obtained)).toBe(false)
  }
})

test('map numbering and next stop use planned order and recorded progress', () => {
  const activity = (id: string, start: number, state?: string): Activity => ({ activity_id: id, title: id, kind: 'visit',
    start, end: start + 30, origin: 'basket', parent_activity_id: null, selected_vendor: null,
    ...(state ? { progress: { state, at: null, last_event_id: null } } : {}) })
  const stops = tripMapStops({ date: '2026-01-01', activities: [activity('active', 60, 'in_progress'),
    activity('later', 180), activity('skipped', 90, 'skipped'), activity('first pending', 0),
    activity('done', 120, 'completed'), activity('arrived', 30, 'arrived')] })
  expect(stops.map(({ id, badge, state }) => [id, badge, state])).toEqual([
    ['first pending', '1', 'next'], ['arrived', '2', 'pending'], ['active', '3', 'in_progress'],
    ['skipped', '4', 'skipped'], ['done', '5', 'completed'], ['later', '6', 'pending'],
  ])
})

test('map merges boundary markers only when every pair is under 30 meters', () => {
  const start: MapStop = { id: 'start', name: '车站', badge: '起', state: 'boundary' }
  const end: MapStop = { id: 'end', name: '车站出口', badge: '终', state: 'boundary' }
  const stay: MapStop = { id: 'stay', name: '酒店', badge: '住', state: 'boundary' }
  const visit: MapStop = { id: 'activity', name: '景区', badge: '1', state: 'next' }
  const north = (meters: number): MapPoint => [114.3, (meters / 6_371_008.8) / (Math.PI / 180)]
  const badges = (stops: MapStop[], points: (MapPoint | null)[]) =>
    groupMapMarkers(stops, points).map((group) => group.map(({ stop }) => stop.badge).join(' / '))

  expect(badges([start, end], [north(0), north(29)])).toEqual(['起 / 终'])
  expect(badges([start, end], [north(0), north(30)])).toEqual(['起', '终'])
  expect(badges([start, end, stay, visit], [north(0), north(30), north(30), north(30)])).toEqual(['起', '终 / 住', '1'])
  expect(badges([start, end, stay], [north(0), north(29), north(58)])).toEqual(['起 / 终', '住'])
  expect(badges([start, end, stay], [north(0), null, north(0)])).toEqual(['起 / 住'])
  expect(badges([start, end, stay], [north(0), north(0), north(0)])).toEqual(['起 / 终 / 住'])
})

test('only WGS84 is converted to GCJ02 and unknown coordinates stay off the map', async () => {
  let calls = 0
  const sdk = { convertFrom: (point, kind, callback) => {
    calls++
    expect(point).toEqual([114.35, 34.8])
    expect(kind).toBe('gps')
    callback('complete', { locations: [{ lng: 114.356, lat: 34.797 }] })
  } } satisfies Pick<AmapSdk, 'convertFrom'>
  expect(await gcjPosition(position)).toEqual([114.35, 34.8])
  expect(await gcjPosition({ ...position, coordinate_system: 'unknown' })).toBeNull()
  expect(await gcjPosition({ ...position, coordinate_system: 'wgs84' }, sdk as AmapSdk)).toEqual([114.356, 34.797])
  expect(calls).toBe(1)
})

test('supply labels reflect the recorded basis and prefer the strongest of multiple supplies', () => {
  const menu = { planning_note: '分店平台菜式有图文条目，实际供应以店内为准。' }
  const diner = { planning_note: '分店食客有点单或食用记录，实际供应以店内为准。' }
  const nameOnly = { planning_note: '依据店名，未见菜单。实际供应以店内为准。' }
  const team = {
    planning_note: '已有团队或公开来源资料，按 MVP 参考准入。',
    evidence_note: '队员针对2026-10-25回填寺后街店有灌汤包；作为分店供应参考。',
  }
  expect(supplyBasis([menu])).toBe('菜单可见')
  expect(supplyBasis([diner])).toBe('食客记录')
  expect(supplyBasis([nameOnly])).toBe('依据店名')
  expect(supplyBasis([team])).toBe('团队资料')
  expect(supplyBasis([{ planning_note: team.planning_note }])).toBe('参考资料')
  expect(supplyBasis([{ evidence_note: '地址已录入，菜单待核实' }])).toBe('参考资料')
  expect(supplyBasis([team, nameOnly, diner, menu])).toBe('菜单可见')
  expect(supplyBasis([diner, nameOnly])).toBe('食客记录')
})

test('older supply records use evidence and source type without treating all sources as menus', () => {
  const listing = { source_type: 'platform_listing', name: '平台菜式' }
  const review = { source_type: 'travel_review', name: '分店食客点评' }
  const workbook = { source_type: 'other', name: '团队数据工作簿v1.1（成员交接）·vendor_foods' }
  expect(supplyBasis([{ sources: [listing] }])).toBe('菜单可见')
  expect(supplyBasis([{ sources: [review] }])).toBe('食客记录')
  expect(supplyBasis([{ sources: [workbook] }])).toBe('团队资料')
  expect(supplyBasis([{ sources: [{ source_type: 'official_website', name: '官网首页' }] }])).toBe('参考资料')
  expect(supplyBasis([{ evidence_note: '公开平台页面/推荐菜列表列有“灌汤包”；正式推荐前需以商家当前菜单复核。', sources: [workbook] }])).toBe('菜单可见')
  expect(supplyBasis([{ planning_note: '依据店名，未见菜单', sources: [listing] }])).toBe('依据店名')
})

test('known per-person figures are compact and unknown prices stay absent', () => {
  expect(foodPriceText('高德人均参考65.00元（非菜品单价，不能直接用作固定预算）')).toBe('人均约 ¥65（高德参考）')
  expect(foodPriceText('人均 30 元')).toBe('人均约 ¥30')
  expect(foodPriceText('33元/人')).toBe('人均约 ¥33')
  expect(foodPriceText('菜品 15 元起')).toBe('价格参考：菜品 15 元起')
  for (const missing of [null, undefined, ' ', ' UNKNOWN ', '未知', '待补', '暂无资料']) {
    expect(foodPriceText(missing)).toBe('')
  }
})

test('endpoint search ranks catalog name matches before Amap and caps catalog results at five', () => {
  const places: CatalogItem[] = ['北门开封府', '开封府西门', '开封府', '开封府南门', '开封府北门', '开封府东门', '不匹配'].map((title, index) => ({
    title, item_id: `place:${index}`, item_type: 'place', status: {}, cover: null, place: null, summary: null, category: null,
  }))
  const poi = { name: '开封府东门', address: '测试地址', poi_id: 'amap-1', type: '入口',
    location: { lon: 114.35, lat: 34.8, coordinate_system: 'gcj02' } }
  const results = searchResults(' 开封府 ', places, [poi, { ...poi, poi_id: 'missing', location: null }])
  expect(results.map(({ source, label }) => [source, label])).toEqual([
    ['catalog', '开封府'], ['catalog', '开封府西门'], ['catalog', '开封府南门'], ['catalog', '开封府北门'],
    ['catalog', '开封府东门'], ['amap_poi', '开封府东门'],
  ])
  expect(searchResults('开', places, [poi])).toEqual([])
})

test('endpoint values save source-specific fields and open the confirmed position in Amap', () => {
  expect(endpointFromResult({ source: 'catalog', id: 'fu', label: '开封府' })).toEqual({
    place_id: 'fu', label: '开封府', source: 'catalog', coordinate_system: 'unknown',
  })
  expect(endpointFromResult({ source: 'amap_poi', id: 'north', label: '开封北站', point: [114.35, 34.8],
    address: '测试地址', type: '车站' })).toEqual({
    label: '开封北站', address: '测试地址', poi_id: 'north', lon: 114.35, lat: 34.8, source: 'amap_poi', coordinate_system: 'gcj02',
  })
  expect(endpointFromMap([114.36, 34.81], '开封北站附近')).toEqual({
    label: '开封北站附近', address: null, lon: 114.36, lat: 34.81, source: 'map_pick', coordinate_system: 'gcj02',
  })
  expect(amapMarkerLink([114.35, 34.8], '开封站 & 北')).toBe(
    `https://uri.amap.com/marker?position=114.35,34.8&name=${encodeURIComponent('开封站 & 北')}`,
  )
})

test('cover fallback resolves illustration names within their own category', () => {
  const expected = {
    place: {
      万岁山武侠城: 'scenics/wansui', 清明上河园: 'scenics/qingming', 龙亭景区: 'scenics/longting', 铁塔景区: 'scenics/tieta',
      开封府: 'scenics/kaifengfu', 开封城墙: 'scenics/chengqiang',
      中国翰园碑林: 'covers/hanyuan', 书店街夜市: 'covers/shudianjie', 余店乡村旅游度假区: 'covers/yudian', 兰考县文化交流中心: 'covers/lankaowenhua', 刘少奇在开封陈列馆: 'covers/liushaoqi', 包公祠: 'covers/baogongci', 启封故园: 'covers/qifeng', 大相国寺: 'covers/xiangguosi', 天波杨府: 'covers/tianboyangfu', 山陕甘会馆: 'covers/shanshangan', 岳飞庙: 'covers/yuefeimiao', 延庆观: 'covers/yanqingguan', 张庄: 'covers/zhangzhuang', 汴梁小宋城: 'covers/xiaosongcheng', 焦裕禄纪念园: 'covers/jiaoyulu', '爱思嘉·农业嘉年华': 'covers/aisijia', 皇宋大观: 'covers/huangsongdaguan', 禹王台景区: 'covers/yuwangtai', 老河大夜市: 'covers/laohedayeshi', 西司夜市: 'covers/xisiyeshi', 鼓楼夜市: 'covers/gulouyeshi', 雨诺生态园: 'covers/yunuo',
    },
    food: {
      宫廷杏仁茶: 'foods/xingrentea', 开封花生糕: 'foods/huashenggao', 炒凉粉: 'foods/chaoliangfen', 开封小笼包: 'foods/xiaolongbao',
      套四宝: 'foods/taosibao', 桶子鸡: 'foods/tongziji', 羊肉炕馍: 'foods/yangroukangmo', 鲤鱼焙面: 'foods/liyubeimian',
      四味菜: 'foods/siweicai', 三狠汤: 'foods/sanhentang', 驴肉汤: 'foods/lvroutang', 玉米糁: 'foods/yumisan',
      炒红薯泥: 'foods/chaohongshuni', 红薯泥: 'foods/chaohongshuni', 招牌爆汁嫩牛肉: 'foods/baozhiniurou',
      烟熏慢烤猪肋排: 'foods/yanxunzhupai', 朱仙镇豆干丝: 'foods/douganshi', 宫廷豌豆糕: 'foods/wandougao',
      五香豆沫: 'covers/wuxiangdoumo', 开封传统米线: 'covers/kaifengmixian', 汴京果木烤鸭: 'covers/guomukaoya', 炸八件: 'covers/zhabajian', 炸八块: 'covers/zhabakuai', 羊双肠: 'covers/yangshuangchang', 羊肉胡辣汤: 'covers/yangrouhulatang', 胡辣汤: 'covers/hulatang', 锅贴: 'covers/guotie', 麻辣花生: 'covers/malahuasheng', 黄焖鱼: 'covers/huangmenyu', 鸡蛋布袋: 'covers/jidanbudai',
    },
  }
  for (const [type, files] of Object.entries(expected)) {
    for (const [title, file] of Object.entries(files)) {
      expect(fallbackCover(type, ` ${title} `)).toBe(`/images/${file}.jpg`)
      expect(existsSync(new URL(`../../public/images/${file}.jpg`, import.meta.url))).toBe(true)
      // 卡片用缩略图；新增插画后要跑 scripts/make_thumbs.sh。
      expect(existsSync(new URL(`../../public/images/thumbs/${file}.webp`, import.meta.url))).toBe(true)
    }
  }
  expect(fallbackCover('food', '清明上河园')).toBeNull()
  expect(fallbackCover('program', '开封府')).toBeNull()
  expect(fallbackCover('place', '龙亭展厅')).toBeNull()
  expect(fallbackCover('food', 'constructor')).toBeNull()
})

test('rail selection ranks local illustrations before photo covers and preserves order within each tier', () => {
  function place(title: string, path?: string): CatalogItem {
    return {
      item_id: title,
      item_type: 'place',
      title,
      category: null,
      summary: null,
      cover: path === undefined ? null : { path, kind: 'image' },
      status: {},
      place: null,
    }
  }
  const items = Object.freeze([
    place('爱思嘉·农业嘉年华'),
    place('开封府', '//example.test/invalid.jpg'),
    place('皇宋大观', ' '),
    ...Array.from({ length: 42 }, (_, index) => place(`景点 ${index + 1}`)),
    place('清明上河园', ' https://example.test/cover.jpg '),
    place('铁塔景区'),
    place('万岁山武侠城', '/images/scenics/wansui.jpg'),
    place('未画插画的景点', 'https://example.test/photo.jpg'),
  ])
  // 同档保持后端给的顺序（后端已热门优先），插画在前、照片其次、都没有的最后。
  expect(selectRailItems(items, 12).map((item) => item.title)).toEqual([
    '爱思嘉·农业嘉年华', '开封府', '皇宋大观', '清明上河园', '铁塔景区', '万岁山武侠城', '未画插画的景点',
    ...items.slice(3, 8).map((item) => item.title),
  ])
  expect(items[0].title).toBe('爱思嘉·农业嘉年华')
  expect(items[47].title).toBe('万岁山武侠城')
})

test('client maps codes, relies on cookies plus the CSRF header and refreshes once on 409 without retrying writes', async () => {
  expect(errorMessage('revision_conflict')).toContain('已刷新')
  expect(errorMessage('new_code')).toBe('操作未完成，请稍后再试')
  const calls: string[] = [],
    conflicts: string[] = []
  const request = createClient({
    owner: () => 'dev-test',
    fetcher: (async (url, init) => {
      calls.push(`${init?.method} ${url}`)
      expect(init?.headers).toMatchObject({ 'X-BL-CSRF': '1' })
      expect(init?.headers).not.toHaveProperty('X-BL-Owner')
      expect(init?.credentials).toBe('same-origin')
      return new Response(JSON.stringify({ detail: 'revision_conflict' }), { status: 409 })
    }) as typeof fetch,
    onConflict: async (error) => {
      conflicts.push(error.code)
    },
  })
  await expect(
    request('/trips/t/requirements', 'PATCH', { expected_revision: 1 }),
  ).rejects.toBeInstanceOf(ApiError)
  expect(calls).toEqual(['PATCH /api/v2/trips/t/requirements'])
  expect(conflicts).toEqual(['revision_conflict'])
})

test('planning and confirmation conflicts show actionable Chinese messages', async () => {
  for (const [code, message] of [
    ['trip_in_progress_use_replan', '行程已经开始，请用‘调整后面的行程’来修改'],
    ['trip_finished', '这次旅行已经结束，无法再修改行程'],
    ['candidate_dates_passed', '方案日期已过，请更新旅行日期后重新生成'],
  ]) {
    const request = createClient({
      owner: () => 'dev-test',
      fetcher: async () => new Response(JSON.stringify({ detail: code }), { status: 409 }),
    })
    await expect(request('/trips/t/itinerary/confirm', 'POST', {})).rejects.toMatchObject({ status: 409, code, message })
  }
})

test('time conversion preserves endpoints and rejects invalid input', () => {
  for (const minute of [0, 1, 59, 540, 1439, 1440])
    expect(clockToMinute(minuteToClock(minute))).toBe(minute)
  for (const clock of ['9:00', '24:01', '-1:00', 'hello', '12:60'])
    expect(clockToMinute(clock)).toBeNull()
  expect(minuteToClock(-1)).toBe('—')
  expect(Object.keys(OUTCOME_LABELS)).toEqual(
    expect.arrayContaining([
      'scheduled',
      'backup_not_used',
      'diet_unverified',
      'user_info_missing',
      'facts_missing',
      'proven_conflict',
      'not_selected_soft',
    ]),
  )
})

test('responses from a previous identity cannot repopulate current state', async () => {
  let owner = 'dev-before',
    release: (response: Response) => void = () => {}
  const response = new Promise<Response>((resolve) => {
    release = resolve
  })
  const request = createClient({ owner: () => owner, fetcher: (() => response) as typeof fetch })
  const pending = request('/planning-jobs/old')
  owner = 'dev-after'
  release(new Response(JSON.stringify({ job_id: 'old' })))
  await expect(pending).rejects.toMatchObject({ code: 'identity_changed' })
})

test('in-memory writes and removals take precedence when persistent storage is partly blocked', () => {
  const storage = safeStorage(
    () =>
      ({
        getItem: () => 'stale',
        setItem: () => {
          throw new Error('blocked')
        },
        removeItem: () => {
          throw new Error('blocked')
        },
      }) as unknown as Storage,
  )
  expect(storage.get('key')).toBe('stale')
  storage.set('key', 'current')
  expect(storage.get('key')).toBe('current')
  storage.remove('key')
  expect(storage.get('key')).toBeNull()
})

test('blocked storage has a memory fallback, forgetting the trip clears all travel state', () => {
  const persistence = safeStorage(() => {
    throw new Error('blocked')
  })
  persistence.set('test', 'value')
  expect(persistence.get('test')).toBe('value')
  persistence.remove('test')
  expect(persistence.get('test')).toBeNull()
  persistence.set('bl-v2-owner', 'dev-legacy')
  const store = createTravelStore(undefined, persistence)
  expect(store.state.owner).toBe('guest')
  expect(persistence.get('bl-v2-owner')).toBeNull()
  store.state.trip = { trip_id: 'old' } as any
  store.state.candidate = { candidate_id: 'old' } as any
  store.state.job = { job_id: 'old' } as any
  store.state.itinerary = { version_no: 1 } as any
  store.forgetTrip()
  for (const field of [
    'trip',
    'candidate',
    'job',
    'itinerary',
    'snapshot',
    'requirements',
  ] as const)
    expect(store.state[field]).toBeNull()
  expect(persistence.get('bl-v2-trip')).toBeNull()
})

test('requirements preserve unset/unlimited/value and keep dates within three days', () => {
  expect(dateRange('2026-10-27', '2026-10-29')).toHaveLength(3)
  expect(dateRange('2026-10-27', '2026-10-30')).toEqual([])
  expect(
    fieldChange('budget', { state: 'unlimited', value: { amount_minor: 100 }, strength: 'hard' }),
  ).toMatchObject({ value: null, strength: null })
  expect(
    fieldChange('budget', { state: 'value', value: { amount_minor: 100 }, strength: 'hard' }),
  ).toMatchObject({
    value: { amount_minor: 100 },
    strength: 'hard',
    provenance: { channel: 'text' },
  })
})

test('direct edits map filled and cleared controls to value and unset', () => {
  const blanks = emptyFormFields()
  const filled = {
    dates: { start_date: '2026-11-17', end_date: '2026-11-18' },
    day_windows: { default: { start: '09:00', end: '21:00' }, overrides: {} },
    start_point: { label: '开封北站' },
    end_point: { label: '开封府' },
    party: { size: 2, breakdown: null },
    transport_modes: ['walk'],
    budget: { ...blanks.budget.value, amount_minor: 12000 },
    walking_limit: { max_km: 3 },
    pace: 'relaxed',
    play_eat_focus: 'eat',
    spiciness: { max: 'none' },
    taste_preferences: ['清淡'],
    dietary_exclusions: [{ text: '花生' }],
    visit_durations: { 'place:park': { minutes: 45 } },
    crowd_preferences: { avoid_crowds: false, avoid_queues: true },
    entry_authorizations: [{ place_id: 'park', date: '2026-11-17', for_item_id: 'program:show' }],
  }
  for (const [name, value] of Object.entries(filled)) {
    const state = draftState(name, value)
    expect(fieldChange(name, { ...blanks[name], state, value })).toMatchObject({ state: 'value', value })
    const emptyValue = name === 'dates' ? { start_date: '', end_date: '' } : blanks[name].value
    expect(draftState(name, emptyValue)).toBe('unset')
    expect(fieldChange(name, blanks[name])).toMatchObject({ state: 'unset', value: null, strength: null })
  }
  expect(draftState('dates', { start_date: '2026-11-17', end_date: '' })).toBe('unset')
  expect(draftState('day_windows', { default: { start: '', end: '21:00' } })).toBe('unset')
  expect(draftState('party', { size: 0 })).toBe('value')
  expect(draftState('budget', { ...filled.budget, categories: [] })).toBe('unset')
})

test('meal drafts default to three checked meals and serialize only the enabled rows', () => {
  const field = emptyFormFields().meal_authorizations
  const day = '2026-10-27'
  const drafts = (['breakfast', 'lunch', 'dinner'] as const).map((meal) => mealDraft(day, meal, field))
  expect(drafts.map((meal) => [meal.enabled, meal.window.start, meal.window.end, meal.stay_min])).toEqual([
    [true, '07:00', '08:30', 30], [true, '11:00', '12:30', 60], [true, '17:00', '19:00', 60],
  ])
  expect(fieldChange('meal_authorizations', field)).toMatchObject({ state: 'unset', value: null })
  drafts[2].enabled = false
  const value = mealDraftValue(drafts)
  expect(fieldChange('meal_authorizations', { ...field, state: draftState('meal_authorizations', value), value })).toMatchObject({
    state: 'value', value: { meals: [{ meal: 'breakfast' }, { meal: 'lunch' }], snack_substitutions: [] },
  })
  expect(mealDraft(day, 'lunch', { ...field, state: 'value', value: { meals: [{ date: day, meal: 'lunch', window: null }] } }))
    .toMatchObject({ enabled: true, window: { start: '11:00', end: '12:30' }, stay_min: 60 })
})

test('only budget and meals can opt out, and saved optional unlimited remains visible', () => {
  const value = { ...emptyFormFields().budget.value, amount_minor: 12000 }
  const budget = { state: draftState('budget', value, true), value, strength: 'hard' as const }
  expect(fieldChange('budget', budget)).toMatchObject({ state: 'unlimited', value: null, strength: null })
  expect(draftState('budget', value, false)).toBe('value')
  expect(draftState('meal_authorizations', { meals: [] }, true)).toBe('unlimited')
  expect(draftState('walking_limit', { max_km: 3 }, true)).toBe('value')
  expect(formFieldStatus('unlimited', false, false, true)).toBe('无偏好')
  expect(formFieldStatus('unlimited', true, false, true)).toBe('不限')
  expect(formFieldStatus('unset', false, false, true)).toBe('可不填')
  expect(formFieldStatus('value', true, false, false)).toBe('待填写')
  expect(formFieldStatus('value', true, false, true)).toBe('已填写')
})

test('empty optional fields show pending only when manually expanded', () => {
  expect(formFieldStatus('unset', false, true, true)).toBe('待填写')
  expect(formFieldStatus('unset', false, false, true, true)).toBe('可不填')
  expect(formFieldStatus('unset', false, true, true, true)).toBe('可不填')
})

test('store restores latest job and conflict refresh adopts latest revision without replay', async () => {
  const persistence = safeStorage(() => {
    throw new Error('blocked')
  })
  persistence.set('bl-v2-trip', 't')
  let revision = 1,
    writes = 0
  const trip = () => ({
    trip_id: 't',
    basket_revision: revision,
    current_interest_snapshot: null,
    current_itinerary_version_id: null,
    latest_job: { job_id: 'j' },
  })
  const fetcher = (async (url: string, init: RequestInit) => {
    if (init.method === 'PUT') {
      writes++
      revision = 2
      return new Response(JSON.stringify({ detail: 'revision_conflict' }), { status: 409 })
    }
    const value = url.endsWith('/requirements')
      ? { revision, fields: {} }
      : url.includes('/planning-jobs/')
        ? { job_id: 'j', status: 'queued' }
        : trip()
    return new Response(JSON.stringify(value), { status: 200 })
  }) as typeof fetch
  const store = createTravelStore(fetcher, persistence)
  await store.ensureTrip()
  expect(store.state.job?.job_id).toBe('j')
  await store.run(() => store.basketWrite('place:p', { priority: 'must' }))
  expect(writes).toBe(1)
  expect(store.state.trip?.basket_revision).toBe(2)
  expect(store.state.notice).toBe('内容已在别处更新，已刷新')
})

test('store publishes a candidate and its requirements together across overlapping refreshes', async () => {
  const persistence = safeStorage(() => { throw new Error('blocked') })
  persistence.set('bl-v2-trip', 't')
  let revision = 1, snapshotId = 's1', candidateReads = 0
  const trip = () => ({ trip_id: 't', basket_revision: 1,
    current_interest_snapshot: { snapshot_id: snapshotId }, latest_job: { job_id: `j${revision}` } })
  const requirements = () => ({ revision, fields: {}, applied: [], rejected: [] })
  function deferred() {
    let release!: () => void
    const promise = new Promise<void>((resolve) => { release = resolve })
    return { promise, release }
  }
  const reads = Array.from({ length: 2 }, () => ({ started: deferred(), finished: deferred() }))
  const fetcher: typeof fetch = async (url, init) => {
    const path = String(url).replace('/api/v2', '')
    if (path === '/auth/me') return Response.json(null)
    if (path.endsWith('/requirements')) {
      if (init?.method === 'PATCH') revision++
      return Response.json(requirements())
    }
    if (path.startsWith('/candidates/')) {
      const id = path.split('/').at(-1)!
      const current = id === 'replacement' || revision === 1
      const data = { candidate_id: id, trip_id: 't', is_current_input: current, confirmable: current,
        interest_snapshot_id: snapshotId }
      const read = id === 'preview' && reads[candidateReads++ - 1]
      if (read) {
        read.started.release()
        await read.finished.promise
      }
      return Response.json(data)
    }
    if (path.endsWith('/interests/confirm')) {
      snapshotId = 's2'
      return Response.json({ trip: trip(), snapshot: { snapshot_id: snapshotId, entries: [] } })
    }
    if (path.includes('/interests/snapshots/')) return Response.json({ snapshot_id: snapshotId, entries: [] })
    if (path.startsWith('/planning-jobs/')) return Response.json({ job_id: path.split('/').at(-1) })
    return Response.json(trip())
  }
  const store = createTravelStore(fetcher, persistence)
  await store.ensureTrip()
  await store.loadCandidate('preview')
  const updates: unknown[] = []
  const unwatch = watch([
    () => store.state.requirements?.revision,
    () => store.state.job?.job_id,
    () => store.state.candidate?.is_current_input,
  ], (state) => updates.push(state))

  const prior = store.refresh()
  await reads[0].started.promise
  const saving = store.saveRequirements([])
  await reads[1].started.promise
  expect(store.state.requirements?.revision).toBe(1)
  reads[0].finished.release()
  await prior
  expect(updates).toEqual([])
  reads[1].finished.release()
  await saving
  expect(updates).toEqual([[2, 'j2', false]])
  unwatch()

  await store.loadCandidate('replacement')
  expect(store.state.candidate?.is_current_input).toBe(true)
  await store.confirmInterests()
  expect(store.state.snapshot?.snapshot_id).toBe('s2')
  expect(store.state.candidate).toMatchObject({ is_current_input: false, confirmable: false })
})

test('store keeps trip and expense updates when the old candidate cannot be read', async () => {
  const persistence = safeStorage(() => { throw new Error('blocked') })
  persistence.set('bl-v2-trip', 't')
  let expense = 1, candidateDown = false
  const fetcher: typeof fetch = async (url) => {
    const path = String(url).replace('/api/v2', '')
    if (path === '/auth/me') return Response.json(null)
    if (path.endsWith('/requirements')) return Response.json({ revision: 1, fields: {}, applied: [], rejected: [] })
    if (path.startsWith('/candidates/')) {
      if (candidateDown) return Response.json({ detail: { code: 'unavailable' } }, { status: 503 })
      return Response.json({ candidate_id: 'preview', trip_id: 't', is_current_input: true, confirmable: true })
    }
    return Response.json({ trip_id: 't', basket_revision: 1, expense_revision: expense, current_interest_snapshot: null, latest_job: null })
  }
  const store = createTravelStore(fetcher, persistence)
  await store.ensureTrip()
  await store.loadCandidate('preview')
  expense = 2
  candidateDown = true
  await expect(store.refresh()).rejects.toThrow()
  expect(store.state.trip?.expense_revision).toBe(2)
  expect(store.state.candidate?.candidate_id).toBe('preview')
})

test('quiet saveRequirements suppresses generic toast but still surfaces notices', async () => {
  const persistence = safeStorage(() => { throw new Error('blocked') })
  persistence.set('bl-v2-trip', 't')
  let revision = 1
  let patchBody: Record<string, unknown> = { revision: 2, fields: {}, applied: [], rejected: [] }
  const fetcher: typeof fetch = async (url, init) => {
    const path = String(url).replace('/api/v2', '')
    if (path === '/auth/me') return Response.json(null)
    if (path.endsWith('/requirements')) {
      if (init?.method === 'PATCH') {
        revision++
        return Response.json({ ...patchBody, revision })
      }
      return Response.json({ revision, fields: {}, applied: [], rejected: [] })
    }
    return Response.json({ trip_id: 't', basket_revision: 1, current_interest_snapshot: null, latest_job: null })
  }
  const store = createTravelStore(fetcher, persistence)
  await store.ensureTrip()
  await store.saveRequirements([], [], { quiet: true })
  expect(store.state.notice).toBe('')

  patchBody = { fields: {}, applied: [], rejected: [], free_period_notices: ['已保留自由时段'] }
  await store.saveRequirements([], [], { quiet: true })
  expect(store.state.notice).toContain('已保留自由时段')

  store.state.notice = ''
  patchBody = { fields: {}, applied: [], rejected: [] }
  await store.saveRequirements([], [])
  expect(store.state.notice).toBe('出行条件已保存')
})
