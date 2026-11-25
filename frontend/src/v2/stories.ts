// Short Kaifeng stories shown while a plan is being worked out. Collected with sources in D17
// (data/stories-20261125/); legends, plays and novels carry legend: true and are shown as 相传.
import raw from './data/kaifengStories.json'

export type StoryKind = '典故' | '传说' | '人物' | '美食来历' | '风物'
export interface KaifengStory {
  id: string
  title: string
  kind: StoryKind
  era: string
  legend: boolean
  body: string
  place_item_id: string | null
  food: string | null
  sources: { name: string; url: string; accessed: string }[]
  note: string | null
}

export const KAIFENG_STORIES = raw as KaifengStory[]
