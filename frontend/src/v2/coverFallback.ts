import type { CatalogItem, Media } from './types'

const scenicFiles = new Map([
  ['万岁山武侠城', 'scenics/wansui'],
  ['清明上河园', 'scenics/qingming'],
  ['龙亭景区', 'scenics/longting'],
  ['铁塔景区', 'scenics/tieta'],
  ['开封府', 'scenics/kaifengfu'],
  ['开封城墙', 'scenics/chengqiang'],
  ['中国翰园碑林', 'covers/hanyuan'],
  ['书店街夜市', 'covers/shudianjie'],
  ['余店乡村旅游度假区', 'covers/yudian'],
  ['兰考县文化交流中心', 'covers/lankaowenhua'],
  ['刘少奇在开封陈列馆', 'covers/liushaoqi'],
  ['包公祠', 'covers/baogongci'],
  ['启封故园', 'covers/qifeng'],
  ['大相国寺', 'covers/xiangguosi'],
  ['天波杨府', 'covers/tianboyangfu'],
  ['山陕甘会馆', 'covers/shanshangan'],
  ['岳飞庙', 'covers/yuefeimiao'],
  ['延庆观', 'covers/yanqingguan'],
  ['张庄', 'covers/zhangzhuang'],
  ['汴梁小宋城', 'covers/xiaosongcheng'],
  ['焦裕禄纪念园', 'covers/jiaoyulu'],
  ['爱思嘉·农业嘉年华', 'covers/aisijia'],
  ['皇宋大观', 'covers/huangsongdaguan'],
  ['禹王台景区', 'covers/yuwangtai'],
  ['老河大夜市', 'covers/laohedayeshi'],
  ['西司夜市', 'covers/xisiyeshi'],
  ['鼓楼夜市', 'covers/gulouyeshi'],
  ['雨诺生态园', 'covers/yunuo'],
])

const foodFiles = new Map([
  ['宫廷杏仁茶', 'foods/xingrentea'],
  ['杏仁茶', 'foods/xingrentea'],
  ['开封花生糕', 'foods/huashenggao'],
  ['花生糕', 'foods/huashenggao'],
  ['炒凉粉', 'foods/chaoliangfen'],
  ['开封小笼包', 'foods/xiaolongbao'],
  ['小笼包', 'foods/xiaolongbao'],
  ['小笼灌汤包', 'foods/xiaolongbao'],
  ['小笼灌汤包子', 'foods/xiaolongbao'],
  ['灌汤包', 'foods/xiaolongbao'],
  ['套四宝', 'foods/taosibao'],
  ['桶子鸡', 'foods/tongziji'],
  ['羊肉炕馍', 'foods/yangroukangmo'],
  ['鲤鱼焙面', 'foods/liyubeimian'],
  ['黄河鲤鱼焙面', 'foods/liyubeimian'],
  ['四味菜', 'foods/siweicai'],
  ['三狠汤', 'foods/sanhentang'],
  ['驴肉汤', 'foods/lvroutang'],
  ['玉米糁', 'foods/yumisan'],
  ['炒红薯泥', 'foods/chaohongshuni'],
  ['招牌爆汁嫩牛肉', 'foods/baozhiniurou'],
  ['烟熏慢烤猪肋排', 'foods/yanxunzhupai'],
  ['朱仙镇豆干丝', 'foods/douganshi'],
  ['宫廷豌豆糕', 'foods/wandougao'],
  ['五香豆沫', 'covers/wuxiangdoumo'],
  ['开封传统米线', 'covers/kaifengmixian'],
  ['汴京果木烤鸭', 'covers/guomukaoya'],
  ['炸八件', 'covers/zhabajian'],
  ['炸八块', 'covers/zhabakuai'],
  ['羊双肠', 'covers/yangshuangchang'],
  ['羊肉胡辣汤', 'covers/yangrouhulatang'],
  ['胡辣汤', 'covers/hulatang'],
  ['锅贴', 'covers/guotie'],
  ['麻辣花生', 'covers/malahuasheng'],
  ['黄焖鱼', 'covers/huangmenyu'],
  ['鸡蛋布袋', 'covers/jidanbudai'],
  ['红薯泥', 'foods/chaohongshuni'],
])

export function fallbackCover(type: string, title: string): string | null {
  const name = title.trim()
  const scenic = type === 'place' ? scenicFiles.get(name) : undefined
  const food = type === 'food' ? foodFiles.get(name) : undefined
  const file = scenic || food
  return file ? `/images/${file}.jpg` : null
}

export function mediaCoverPath(media?: Media | null): string | null {
  const path = media?.path?.trim()
  return path && /^(https?:\/\/|\/(?!\/))/i.test(path) ? path : null
}

// 后端已按热门优先排好（server/bianliang/content/popularity.py）；这里只把有插画的排到没插画的前面，同档保持后端顺序。
export function selectRailItems(items: readonly CatalogItem[], limit: number): CatalogItem[] {
  return items
    .map((item) => ({
      item,
      // Cards draw the illustration first, so illustrated items lead the rail and keep its look uniform.
      priority: fallbackCover(item.item_type, item.title) ? 0 : mediaCoverPath(item.cover) ? 1 : 2,
    }))
    .sort((first, second) => first.priority - second.priority)
    .slice(0, limit)
    .map(({ item }) => item)
}
