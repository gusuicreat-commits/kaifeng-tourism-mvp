// Festival marks on the brand icon (Design Spells #15). Lunar holidays are listed per year; extend the table yearly.
interface Festival { mark: string; greeting: string }
const FIXED: Array<[string, string, Festival]> = [
  ['01-01', '01-03', { mark: '元', greeting: '元旦快乐' }],
  ['04-04', '04-06', { mark: '清', greeting: '清明时节，宜踏青' }],
  ['10-01', '10-07', { mark: '国', greeting: '国庆假期快乐' }],
]
const LUNAR: Array<[string, string, Festival]> = [
  ['2026-06-19', '2026-06-19', { mark: '端', greeting: '端午安康' }],
  ['2026-09-25', '2026-09-25', { mark: '秋', greeting: '中秋快乐' }],
  ['2027-02-05', '2027-02-12', { mark: '春', greeting: '新春快乐' }],
  ['2027-02-20', '2027-02-20', { mark: '宵', greeting: '元宵快乐' }],
  ['2027-06-09', '2027-06-09', { mark: '端', greeting: '端午安康' }],
  ['2027-09-15', '2027-09-15', { mark: '秋', greeting: '中秋快乐' }],
]

export function festivalOn(date: Date): Festival | null {
  const pad = (value: number) => String(value).padStart(2, '0')
  const day = `${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
  const full = `${date.getFullYear()}-${day}`
  for (const [from, to, festival] of LUNAR) if (full >= from && full <= to) return festival
  for (const [from, to, festival] of FIXED) if (day >= from && day <= to) return festival
  return null
}
