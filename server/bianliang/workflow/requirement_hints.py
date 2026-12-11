import json
import math

from bianliang.requirements.fields import FIELD_REGISTRY


def resolved(schema, definitions):
    if "$ref" in schema:
        return definitions[schema["$ref"].rsplit("/", 1)[-1]]
    return schema


def value_shape(schema, definitions):
    schema = resolved(schema, definitions)
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    if "anyOf" in schema:
        return "|".join(value_shape(branch, definitions) for branch in schema["anyOf"])
    if "enum" in schema:
        return "|".join(json.dumps(value, ensure_ascii=False) for value in schema["enum"])
    kind = schema.get("type")
    if kind == "object":
        if "properties" not in schema:
            return "{key:" + value_shape(schema["additionalProperties"], definitions) + "}"
        required = schema.get("required", [])
        return "{" + ",".join(name + ("" if name in required else "?") + ":" + value_shape(field, definitions)
                              for name, field in schema["properties"].items()) + "}"
    if kind == "array":
        return "[" + value_shape(schema["items"], definitions) + "]"
    if kind == "string":
        if schema.get("format") == "date":
            return '"YYYY-MM-DD"'
        if "pattern" in schema:
            return "string(pattern=" + schema["pattern"] + ")"
    if kind in ("integer", "number"):
        limits = [(key, symbol) for key, symbol in (("minimum", ">="), ("exclusiveMinimum", ">"),
                                                   ("maximum", "<="), ("exclusiveMaximum", "<")) if key in schema]
        return kind + "".join(symbol + str(schema[key]) for key, symbol in limits)
    return kind or "any"


def value_example(schema, definitions, clocks):
    schema = resolved(schema, definitions)
    if "const" in schema:
        return schema["const"]
    if "default" in schema:
        return schema["default"]
    if "anyOf" in schema:
        branch = next(branch for branch in schema["anyOf"] if branch.get("type") != "null")
        return value_example(branch, definitions, clocks)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        if "properties" not in schema:
            return {"item_id": value_example(schema["additionalProperties"], definitions, clocks)}
        return {name: value_example(schema["properties"][name], definitions, clocks) for name in schema.get("required", [])}
    if kind == "array":
        return [value_example(schema["items"], definitions, clocks) for _ in range(max(1, schema.get("minItems", 0)))]
    if kind in ("integer", "number"):
        lower = max(schema.get("minimum", 1), schema.get("exclusiveMinimum", 0) + 1)
        return math.ceil(lower) if kind == "integer" else float(lower)
    if kind == "boolean":
        return True
    if kind == "null":
        return None
    if kind == "string":
        if schema.get("format") == "date":
            return "2026-10-27"
        if "pattern" in schema:
            hour = 9 + len(clocks)
            clocks.append(hour)
            return f"{hour:02}:00"
        return "example"
    raise ValueError("unsupported_requirement_schema")


# 模型容易借用的字段：说明它只表示什么。
FIELD_NOTES = {
    "start_point": "游客明说从第一个景点开始玩、不用管怎么过去等意思时才填 unlimited，value 为 null；没说起点就别填; ",
    "end_point": "游客明说玩完就结束、不用回去等意思时才填 unlimited，value 为 null；没说终点就别填; ",
    "play_eat_focus": "只表示玩和吃的时间比重，游客明确说以玩为主/以吃为主/都要时才写；对演出、购物等某一类活动的好恶不是这个字段; ",
}


def requirement_hints():
    lines = []
    for name, spec in FIELD_REGISTRY.items():
        schema = spec.value_model.model_json_schema()
        definitions = schema.get("$defs", {})
        example = value_example(schema, definitions, [])
        spec.value_model.model_validate(example)
        states = ["unset", "value"] + (["unlimited"] if spec.allow_unlimited else [])
        evidence = ("part_quotes={per?:原话,period?:原话,mode?:原话(如总共/一共/总预算/还剩),amount?:原话}; "
                    "无本轮原话的口径沿用已保存值，当前也没有才追问; ") if name == "budget" else ""
        lines.append(f"{name}; state={'|'.join(states)}; value={value_shape(schema, definitions)}; "
                     + evidence + FIELD_NOTES.get(name, "") +
                     f"example={json.dumps(example, ensure_ascii=False, separators=(',', ':'))}")
    return "\n".join(lines)
