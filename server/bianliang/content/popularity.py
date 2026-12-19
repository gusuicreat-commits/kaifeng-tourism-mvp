"""目录按景点名单、菜品供应覆盖和文旅片区排序，不推断评分或实时客流。

美食先分多店、单店、无店，多店和单店各自优先有热区门店的菜品。
只有多店且覆盖热区的名单美食与名单景点交错置顶。
"""

from math import cos, radians

from sqlalchemy import case, func, or_

from bianliang.content import models as m

# GCJ-02 经纬度，依次为清明上河园—龙亭—万岁山、鼓楼—开封府、铁塔片区。
HOT_AREA_CENTERS = ((114.347, 34.813), (114.352, 34.794), (114.3697, 34.8161))
HOT_AREA_RADIUS_M = 1500

POPULAR_TITLES = {
    # 万岁山有园区立体地图，排在第一位。
    "place": ("万岁山武侠城", "清明上河园", "开封府", "龙亭景区", "大相国寺", "铁塔景区",
              "包公祠", "鼓楼夜市", "天波杨府", "开封城墙", "书店街夜市", "中国翰园碑林"),
    "food": ("灌汤包", "鲤鱼焙面", "桶子鸡", "炒凉粉", "杏仁茶", "花生糕", "羊肉炕馍", "胡辣汤"),
}


def in_hot_area():
    """按开封纬度做局部平面近似，比较距离平方。"""
    meters_per_degree = 111_195
    meters_per_lon = meters_per_degree * cos(radians(34.8))
    return (m.Place.longitude.is_not(None) & m.Place.latitude.is_not(None)
            & (func.lower(m.Place.coordinate_system) == "gcj02")
            & or_(*(func.power((m.Place.longitude - lon) * meters_per_lon, 2)
                    + func.power((m.Place.latitude - lat) * meters_per_degree, 2) <= HOT_AREA_RADIUS_M ** 2
                    for lon, lat in HOT_AREA_CENTERS)))


def popularity_order(vendor_count, hot_vendor_count):
    item_type = m.CatalogItem.item_type
    title = func.btrim(m.CatalogItem.title)
    rank = case(*(((item_type == kind) & (title == name), index)
                  for kind, titles in POPULAR_TITLES.items() for index, name in enumerate(titles)))
    food_tier = case(
        ((vendor_count >= 2) & (hot_vendor_count >= 1), 0),
        (vendor_count >= 2, 1),
        ((vendor_count == 1) & (hot_vendor_count >= 1), 2),
        (vendor_count == 1, 3),
        else_=4,
    )
    # 置顶项先按名次交错，再按类型破同名次。其余项先分类型，再排美食档位。
    featured_rank = case(((item_type == "place") | ((item_type == "food") & (food_tier == 0)), rank))
    kind = case({"place": 0, "food": 1, "program": 2}, value=item_type, else_=3)
    return (featured_rank.asc().nulls_last(), kind, food_tier, rank.asc().nulls_last(),
            hot_vendor_count.desc().nulls_last(), vendor_count.desc().nulls_last())
