type SupplySource = {
  source_id: string
  source_type: string
  name: string
  url: string | null
}

type SupplyClues = {
  planning_note?: string | null
  evidence_note?: string | null
  sources?: readonly Pick<SupplySource, 'source_type' | 'name'>[]
}

export type SupplyEvidence = Omit<SupplyClues, 'sources'> & {
  supply_id: string
  status: { validation_status: string }
  sources: SupplySource[]
}

const supplyLabels = ['菜单可见', '食客记录', '依据店名', '团队资料', '参考资料'] as const

function noteBasis(note: string) {
  if (/(?:依据|仅凭|根据)店名|店名(?:含|包含)|确认店名为/.test(note)) return 2
  if (/平台菜式有图文条目|热门餐点图文条目|熱門餐點图文条目|推荐菜列表列有|主营产品为|特色菜列为|(?:菜单|官方介绍)(?:明确)?(?:列有|列出|包含)/.test(note)) return 0
  if (/点单或食用记录|食客.{0,30}(?:点了|吃了|吃过|食用)|(?:点评|游记).{0,30}(?:点了|吃了|吃过)/.test(note)) return 1
}

function supplyRank(record: SupplyClues): number {
  const notes = [record.planning_note || '', record.evidence_note || '']
  const explicit = noteBasis(notes[0]) ?? noteBasis(notes[1])
  if (explicit !== undefined) return explicit

  const sources = record.sources || []
  if (sources.some((source) => source.source_type === 'platform_listing')) return 0
  if (sources.some((source) => source.source_type === 'travel_review')) return 1
  if (sources.some((source) => source.source_type === 'team' || /团队数据工作簿|队员回填/.test(source.name))) return 3
  if (notes.some((note) => /队员.{0,24}回填|团队(?:采集|回填|资料)/.test(note))) return 3
  return 4
}

export function supplyBasis(records: readonly SupplyClues[]) {
  return supplyLabels[records.reduce((rank, record) => Math.min(rank, supplyRank(record)), 4)]
}

export function foodPriceText(value?: string | null) {
  const text = value?.trim()
  if (!text || /^(?:unknown|未知|待补|暂无资料)$/i.test(text)) return ''
  if (/^(?:价格参考[：:]|人均约|参考人均|熟食(?:特产)?零售消费人均约)/.test(text)) return text

  const amap = /^高德人均参考\s*(\d+(?:\.\d+)?)\s*元(?:（非菜品单价，不能直接用作固定预算）)?$/.exec(text)
  if (amap) return `人均约 ¥${Number(amap[1])}（高德参考）`

  const perPerson = /^(?:人均\s*(\d+(?:\.\d+)?)\s*元|(\d+(?:\.\d+)?)\s*元\s*\/\s*人)$/.exec(text)
  if (perPerson) return `人均约 ¥${Number(perPerson[1] || perPerson[2])}`
  return `价格参考：${text}`
}
