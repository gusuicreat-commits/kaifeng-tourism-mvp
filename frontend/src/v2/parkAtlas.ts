import type { Trip, PlanDay } from './types'

// 有立体导览的景区（目前只有万岁山武侠城）；详情页和「此行地图」按这个 ID 显示入口。
export const WANSUI_ITEM_ID = 'place:pl_wb_000002'

// 「此行地图」只在这趟行程或素材篮里有万岁山时才放入口，没去万岁山的游客不被打扰。
export function tripHasWansui(days: PlanDay[], trip: Trip | null | undefined): boolean {
  if (days.some((day) => day.activities?.some((activity) => activity.item_id === WANSUI_ITEM_ID))) return true
  return Object.values(trip?.basket ?? {}).some((group) =>
    Object.values(group ?? {}).some((items) => (items ?? []).some((item) => item.item_id === WANSUI_ITEM_ID)))
}
