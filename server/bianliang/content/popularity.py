"""目录的“热门优先”顺序。

目前没有评分和客流数据，不能编热度数字：景点和美食先按游客最常去、最常点的名单排在前面
（景点名单是用户 2026-11-30 定的，美食名单用户 2026-12-09 要求“灌汤包等比较火的放前边”），
名单外的美食按有几家已发布的店在卖排，其余保持原来的顺序。名单可直接调整。
"""

from sqlalchemy import case

from bianliang.content import models as m

POPULAR_TITLES = {
    "place": ("清明上河园", "万岁山武侠城", "开封府", "龙亭景区", "大相国寺", "铁塔景区",
              "包公祠", "鼓楼夜市", "天波杨府", "开封城墙", "书店街夜市", "中国翰园碑林"),
    "food": ("灌汤包", "鲤鱼焙面", "桶子鸡", "炒凉粉", "杏仁茶", "花生糕", "羊肉炕馍", "胡辣汤"),
}


def popularity_order(vendor_count):
    """目录列表的排序：名单内按名单顺序（同名次时景点在前），然后名单外的美食按在卖店数多少。"""
    rank = case(*(((m.CatalogItem.item_type == kind) & (m.CatalogItem.title == title), index)
                  for kind, titles in POPULAR_TITLES.items() for index, title in enumerate(titles)))
    kind = case((m.CatalogItem.item_type == "place", 0), (m.CatalogItem.item_type == "food", 1), else_=2)
    return rank.asc().nulls_last(), kind, vendor_count.desc().nulls_last()
