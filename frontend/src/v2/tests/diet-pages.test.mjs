import assert from 'node:assert/strict'
import test from 'node:test'
import { renderToString } from '@vue/server-renderer'
import { createServer } from 'vite'
import { createSSRApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

test('候选和正式行程在对应餐次与日期展示忌口说明', async () => {
  const server = await createServer({ configLoader: 'runner', server: { middlewareMode: true, hmr: false } })
  try {
    const { travel } = await server.ssrLoadModule('/src/v2/store.ts')
    const date = '2026-12-01'
    const foodNote = '是否用荤油或荤汤未查到'
    const missing = '因忌口没有确认合适的店，请自选'
    const allergy = '按菜品常见做法筛选，过敏请到店向店家确认'
    const day = { date, activities: [{ activity_id: 'yam', title: '炒红薯泥', kind: 'meal', start: 720, end: 780,
      origin: 'system', meal_note: foodNote }], transfers: [] }
    const plan = { days: [day], meals: [{ date, meal: 'dinner', need_id: 'dinner', satisfied: false, reason_text: missing }] }
    travel.state.trip = { trip_id: 'trip', current_itinerary_version_id: 'formal' }
    travel.state.candidate = { ...plan, candidate_id: 'preview', status: 'confirmed', job_id: 'job', trip_id: 'trip', is_current_input: true }
    travel.state.itinerary = { ...plan, itinerary_version_id: 'formal', version_no: 1, lifecycle: 'confirmed', versions: [], affected: [] }
    Object.assign(travel, { ensureTrip: async () => {}, refresh: async () => {}, loadItineraryView: async () => {},
      loadCandidate: async () => travel.state.candidate, request: async () => ({ input: { progress_version: 0 } }) })
    for (const page of ['Candidate', 'Itinerary']) {
      const component = (await server.ssrLoadModule(`/src/v2/pages/${page}.vue`)).default
      const router = createRouter({ history: createMemoryHistory(), routes: [
        { path: '/trip/candidates/:id', component }, { path: '/:pathMatch(.*)*', component },
      ] })
      await router.push(page === 'Candidate' ? '/trip/candidates/preview' : '/trip/itinerary')
      const render = () => renderToString(createSSRApp(component).use(router))
      const html = await render()
      assert.match(html.match(/<li id="activity-yam"[\s\S]*?<\/li>/)?.[0] ?? '', new RegExp(foodNote))
      assert.match(html.match(/data-testid="omitted-meals"[\s\S]*?<\/ul>/)?.[0] ?? '', new RegExp(`晚饭.*${missing}`))
      const state = page === 'Candidate' ? travel.state.candidate : travel.state.itinerary
      state.days = [{ date, activities: [], diet_notes: [allergy] }]
      assert.match(await render(), new RegExp(`id="day-panel-${date}"[\\s\\S]*?<p class="v2-notice">${allergy}</p>`))
    }
  } finally {
    await server.close()
  }
})
