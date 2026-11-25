import { computed, ref, shallowRef } from 'vue'
import { travel } from './store'
import type { Media } from './types'

type Feedback =
  | { kind: 'added'; message: string; itemId: string; origin?: DOMRect; media?: Media; must?: boolean }
  | { kind: 'duplicate'; message: string }
  | { kind: 'error'; message: string }

export const basketItems = computed(() => new Map(
  Object.values(travel.state.trip?.basket ?? {}).flatMap((group) =>
    Object.values(group).flat().map((item) => [item.item_id, item] as const),
  ),
))
export const pendingBasketItem = ref<string | null>(null)
export const basketFeedback = shallowRef<Feedback | null>(null)
