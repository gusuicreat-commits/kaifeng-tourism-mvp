from dataclasses import dataclass
from unicodedata import normalize


@dataclass(frozen=True)
class Dish:
    name: str
    food_id: str | None = None
    vendors: tuple[str, ...] = ()


BREAKFAST = "早餐榜"
SIGNATURE = "开封特色必吃榜"
SPICY = "爱吃辣榜"
BREAKFAST_DISHES = (
    Dish("胡辣汤", "food_wb_000015", ("ven_wb_000017", "ven_wb_000009")),
    Dish("五香豆沫", "food_wb_000017", ("ven_wb_000020",)),
    Dish("灌汤小笼包", "food_wb_000001", ("ven_wb_000032",)),
    Dish("羊双肠", "food_wb_000016", ("ven_wb_000019",)),
    Dish("驴肉汤", "food_wb_000018", ("ven_wb_000018",)),
    Dish("四味菜", "food_wb_000021", ("ven_wb_000023",)),
    Dish("羊肉烧卖", vendors=("ven_wb_000028",)),
)
SIGNATURE_DISHES = (
    Dish("灌汤包", "food_wb_000001"),
    Dish("鲤鱼焙面", "food_wb_000002"),
    Dish("桶子鸡", "food_wb_000003"),
    Dish("汴京果木烤鸭", "food_wb_000020"),
    Dish("黄焖鱼", "food_wb_000010"),
    Dish("锅贴", "food_wb_000008"),
    Dish("炒凉粉", "food_wb_000004"),
    Dish("三狠汤", "food_wb_000009"),
    Dish("炸八块", "food_wb_000012"),
    Dish("炒红薯泥", "food_wb_000014"),
)
SPICY_BREAKFAST = (
    Dish("胡辣汤", "food_wb_000015", ("ven_wb_000017",)),
    Dish("羊肉胡辣汤", "food_wb_000015", ("ven_wb_000009",)),
)
SPICY_LUNCH = (
    Dish("开封炒凉粉", "food_wb_000004", ("ven_wb_000012",)),
    Dish("芥辣肉丝带底", vendors=("ven_wb_000022",)),
)
SPICY_DINNER = (*SPICY_LUNCH, Dish("油焖大虾", vendors=("ven_wb_000031",)),
                Dish("麻辣鸡肠", vendors=("ven_wb_000029",)))


def likes_spicy(preferences):
    return any("辣" in preference and not any(word in preference for word in "不少别微免") for preference in preferences)


def ranked_dishes(meal, spicy):
    base = (BREAKFAST, BREAKFAST_DISHES) if meal == "breakfast" else (SIGNATURE, SIGNATURE_DISHES)
    spicy_dishes = {"breakfast": SPICY_BREAKFAST, "lunch": SPICY_LUNCH, "dinner": SPICY_DINNER}[meal]
    lists = [(SPICY, spicy_dishes), base] if spicy else [base]
    return [(name, dish) for name, dishes in lists for dish in dishes]


def ranked_food(meal, food_id):
    return any(dish.food_id == food_id for _, dish in ranked_dishes(meal, spicy=True))


def dish_identity(food_id, name):
    normalized = normalize("NFKC", name or "").strip()
    for dish in (*BREAKFAST_DISHES, *SIGNATURE_DISHES, *SPICY_BREAKFAST, *SPICY_DINNER):
        if (food_id and dish.food_id == food_id) or dish.name == normalized:
            return dish.food_id or normalized
    return food_id or normalized or None
