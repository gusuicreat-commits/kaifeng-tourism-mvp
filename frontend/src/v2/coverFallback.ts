import type { CatalogItem, Media } from './types'

const scenicFiles = new Map([
  ['万岁山武侠城', 'wansui'],
  ['清明上河园', 'qingming'],
  ['龙亭景区', 'longting'],
  ['铁塔景区', 'tieta'],
  ['开封府', 'kaifengfu'],
  ['开封城墙', 'chengqiang'],
])

const foodFiles = new Map([
  ['宫廷杏仁茶', 'xingrentea'],
  ['杏仁茶', 'xingrentea'],
  ['开封花生糕', 'huashenggao'],
  ['花生糕', 'huashenggao'],
  ['炒凉粉', 'chaoliangfen'],
  ['开封小笼包', 'xiaolongbao'],
  ['小笼包', 'xiaolongbao'],
  ['小笼灌汤包', 'xiaolongbao'],
  ['小笼灌汤包子', 'xiaolongbao'],
  ['灌汤包', 'xiaolongbao'],
  ['套四宝', 'taosibao'],
  ['桶子鸡', 'tongziji'],
  ['羊肉炕馍', 'yangroukangmo'],
  ['鲤鱼焙面', 'liyubeimian'],
  ['黄河鲤鱼焙面', 'liyubeimian'],
  ['四味菜', 'siweicai'],
  ['三狠汤', 'sanhentang'],
  ['驴肉汤', 'lvroutang'],
  ['玉米糁', 'yumisan'],
  ['炒红薯泥', 'chaohongshuni'],
  ['招牌爆汁嫩牛肉', 'baozhiniurou'],
  ['烟熏慢烤猪肋排', 'yanxunzhupai'],
  ['朱仙镇豆干丝', 'douganshi'],
  ['宫廷豌豆糕', 'wandougao'],
])

export function fallbackCover(type: string, title: string): string | null {
  const name = title.trim()
  const scenic = type === 'place' ? scenicFiles.get(name) : undefined
  const food = type === 'food' ? foodFiles.get(name) : undefined
  if (scenic) return `/images/scenics/${scenic}.jpg`
  if (food) return `/images/foods/${food}.jpg`
  return null
}

export function mediaCoverPath(media?: Media | null): string | null {
  const path = media?.path?.trim()
  return path && /^(https?:\/\/|\/(?!\/))/i.test(path) ? path : null
}

export function selectRailItems(items: readonly CatalogItem[], limit: number): CatalogItem[] {
  return items
    .map((item) => ({
      item,
      priority: mediaCoverPath(item.cover) ? 0 : fallbackCover(item.item_type, item.title) ? 1 : 2,
    }))
    .sort((first, second) => first.priority - second.priority)
    .slice(0, limit)
    .map(({ item }) => item)
}
