OMITTED_DATA_KEYS = frozenset({
    "sources", "revision", "verification_method", "verified_at", "reviewer", "rights_status",
    "effective_from", "effective_to", "observed_at", "unresolved_refs", "legacy_kind", "legacy_id",
    "created_at", "updated_at", "coordinate_system", "external_poi_id", "superseded_by", "result_digest",
})


def selected_fields(row, fields):
    return {key: row[key] for key in fields if row.get(key) is not None}


def model_data(value):
    if isinstance(value, list):
        return [model_data(entry) for entry in value]
    if not isinstance(value, dict):
        return value
    compact = {}
    for key, entry in value.items():
        if key in OMITTED_DATA_KEYS or entry is None:
            continue
        if key == "status" and isinstance(entry, dict):
            if status := selected_fields(entry, ("validation_status", "business_status")):
                compact[key] = status
        elif key == "media" and isinstance(entry, list):
            compact["media_count"] = len(entry)
        else:
            compact[key] = model_data(entry)
    return compact


def model_result(name, result):
    compact = dict(result)
    if "data" in result:
        data = result["data"]
        if name == "catalog_detail" and isinstance(data, dict) and data.get("item_type") == "place":
            programs = data.get("programs")
            if isinstance(programs, list):
                data = {key: value for key, value in data.items() if key != "programs"}
                data["program_count"] = len(programs)
                data["programs_hint"] = "当天节目与场次请用 sessions_on_date 按地点查询"
        compact["data"] = model_data(data)
    if "sources" in result:
        compact["sources"] = [selected_fields(row, ("source_id", "name")) for row in result["sources"]]
    return compact
