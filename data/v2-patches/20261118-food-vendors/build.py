import argparse
from hashlib import sha256
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent
FACT = {"planning_status": "reference", "validation_status": "unverified",
        "rights_status": "internal_only", "business_status": "unknown"}
NOTES = {
    "menu": "分店平台菜式有图文条目，实际供应以店内为准。",
    "review": "分店食客有点单或食用记录，实际供应以店内为准。",
    "name": "依据店名，未见菜单。实际供应以店内为准。",
}
NAME_ONLY = {"000011": "000008", "000012": "000001", "000013": "000001",
             "000014": "000001", "000017": "000015", "000021": "000001",
             "000024": "000001", "000032": "000001"}
SUPPLIES = [
    (vendor, f"food_wb_{food}", "name", (f"name_{vendor}",))
    for vendor, food in NAME_ONLY.items()
] + [
    ("000010", "food_wb_000007", "menu", ("xing_dishes",)),
    ("000016", "food_wb_000001", "review", ("huang_review",)),
    ("000016", "food_wb_000002", "menu", ("huang_dishes",)),
    ("000016", "food_wb_000003", "review", ("huang_review",)),
    ("000016", "food_wb_000014", "menu", ("huang_dishes",)),
    ("000018", "food_wb_000018", "review", ("huasan_review",)),
    ("000019", "food_wb_000016", "review", ("ximen_review",)),
    ("000022", "food_wb_000001", "review", ("song_review",)),
    ("000025", "food_d3_smoked_pork_ribs", "review", ("tankao_review", "tankao_dishes")),
    ("000026", "food_d3_grilled_beef", "menu", ("liangshan_dishes",)),
]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def source_id(key):
    return f"src_d3_{key}"


def source_row(key, evidence):
    return {
        **FACT, "source_id": source_id(key), "name": evidence["name"], "source_type": evidence["source_type"],
        "url": evidence["url"], "observed_at": evidence["collected_at"], "collected_at": evidence["collected_at"],
        "locator": f"evidence/excerpts.json#{key} sha256={evidence['sha256']}",
    }


def supply_row(spec, excerpts):
    vendor_suffix, food_id, tier, keys = spec
    vendor_id = f"ven_wb_{vendor_suffix}"
    return {
        **FACT, "supply_id": f"supp_d3_{vendor_suffix}_{food_id}", "vendor_id": vendor_id, "food_id": food_id,
        "observed_at": excerpts[keys[0]]["collected_at"], "planning_note": NOTES[tier],
        "evidence_note": "\n".join(excerpts[key]["raw_text"] for key in keys),
        "source_ids": [source_id(key) for key in keys],
    }


def food_rows():
    return [
        {**FACT, "food_id": "food_d3_smoked_pork_ribs", "name": "烟熏慢烤猪肋排",
         "aliases": ["德克萨斯烟熏慢烤猪肋排"], "description": "贪烤在平台菜式中列出的烟熏慢烤猪肋排。",
         "source_ids": [source_id("tankao_dishes")]},
        {**FACT, "food_id": "food_d3_grilled_beef", "name": "招牌爆汁嫩牛肉",
         "aliases": ["爆汁嫩牛肉"], "description": "梁山烤肉东京总店在平台菜式中列出的烤牛肉。",
         "source_ids": [source_id("liangshan_dishes")]},
    ]


def vendor_update(vendor):
    vendor = dict(vendor)
    revision = vendor.pop("revision")
    note = "中山路店公开资料支持花生、糕点和熟食零售；堂食正餐无足够依据，保留为小吃及特产采购点。"
    return {"operation": "update", "base_revision": revision, "payload": {
        **vendor, "meal_periods": [], "planning_note": f"{vendor['planning_note']} {note}",
        "source_ids": [source_id("xingshengde_retail"), source_id("xingshengde_brand")],
    }}


def build(output):
    evidence_dir = ROOT / "evidence"
    excerpts = read_json(evidence_dir / "map_names.json") | read_json(evidence_dir / "web_excerpts.json")
    for evidence in excerpts.values():
        evidence["sha256"] = sha256(evidence["raw_text"].encode("utf-8")).hexdigest()
    snapshot = read_json(evidence_dir / "demo_snapshot.json")
    (output / "evidence").mkdir(parents=True, exist_ok=True)
    write_json(output / "evidence/excerpts.json", excerpts)
    write_json(output / "source.json", [source_row(key, row) for key, row in sorted(excerpts.items())])
    write_json(output / "food_supply.json", [supply_row(spec, excerpts) for spec in sorted(SUPPLIES)])
    write_json(output / "food.json", food_rows())
    write_json(output / "vendor.json", [vendor_update(snapshot["retail_vendor"])])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path, nargs="?", default=ROOT)
    build(parser.parse_args().output)
