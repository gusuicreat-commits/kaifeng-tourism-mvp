from bianliang.content.diet import ALLERGY_NOTE
from bianliang.content.models import CatalogItem
from bianliang.requirements.defaults import DEFAULT_VALUES, TRANSPORT_LABELS, window_for_day
from bianliang.requirements.fields import OPEN_ENDPOINT_LABELS, budget_categories
from bianliang.workflow.budget import BUDGET_PARTS
from bianliang.workflow.gaps import BEFORE_DEPARTURE, planning_next_step
from bianliang.workspace.traveler_notes import ADD_KIND, NOTE_EFFECTS, NOTE_FIELDS
from datetime import date
import re


MEALS = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐"}
CATEGORIES = {"tickets": "门票", "food": "餐饮", "local_transport": "市内交通", "lodging": "住宿",
              "shopping": "购物", "other": "其他"}
UNKNOWN_ITEM_NAME = "未找到的目标"
NOTE_REJECTION_TEXT = {
    "traveler_note_duplicate": "这条同行情况已经记过了。",
    "traveler_note_limit": "一趟行程最多记 20 条同行情况，删掉不需要的再添加。",
    "traveler_note_turn_limit": "这条消息最多记 3 条同行情况，其余的可以下一条再说。",
    "traveler_note_not_found": "没有找到要删除的同行情况。",
    "invalid_traveler_note_text": "同行情况需要是 1 到 40 字的简短说明。",
    "traveler_note_quote_too_long": "同行情况引用的原话太长，最多 120 字。",
    "quote_not_in_message": "这条消息里没有找到同行情况对应的原话。",
}
# 小汴梁自己写错（原话对不上、文字超长）的条目只丢弃并留审计，游客无从处理，不显示提示。
SILENT_NOTE_ISSUES = {"quote_not_in_message", "invalid_traveler_note_text", "traveler_note_quote_too_long"}


def basket_note_line(title, note):
    note = note.strip()
    ending = "" if note.endswith(("。", "！", "？", ".", "!", "?", "…")) else "。"
    return {"kind": "confirmation_required", "text": f"你在素材篮给「{title}」写过：{note}{ending}"}


def plain_answer_text(text):
    text = re.sub(r"^#{1,6}[ \t]+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*([^\n]+?)\*\*", r"\1", text)
    text = re.sub(r"__([^\n]+?)__", r"\1", text)
    return re.sub(r"`([^`\n]+)`", r"\1", text)


def receipt_text(visible_answer, lines):
    return "\n\n".join(part for part in (visible_answer, "\n".join(row["text"] for row in lines)) if part)


def window_text(window):
    return f"{window['start']}–{window['end']}"


def defaulted_window_text(entry, windows=None):
    day, edge = entry["date"], entry["edge"]
    prefix = f"{day} " if day else ""
    default_clock = DEFAULT_VALUES["day_windows"]["default"][edge]
    if windows is None:
        if edge == "end":
            relation = "等于" if entry["equal"] else "晚于"
            return f"{prefix}出发时间{relation}默认结束时间 {default_clock}，请告诉我几点结束。"
        relation = "等于" if entry["equal"] else "早于"
        return f"{prefix}结束时间{relation}默认出发时间 {default_clock}，请告诉我几点出发。"
    window = window_for_day(windows, day)
    if edge == "end":
        return f"{prefix}已记下 {window['start']} 出发，结束时间按默认 {default_clock}，要改可以直接告诉我。"
    return f"{prefix}已记下 {window['end']} 结束，出发时间按默认 {default_clock}，要改可以直接告诉我。"


def budget_text(value, name):
    yuan, cents = divmod(value["amount_minor"], 100)
    amount = str(yuan) if not cents else f"{yuan}.{cents:02}"
    scope = ("每人" if value["per"] == "person" else "全体") + ("每日" if value["period"] == "day" else "全程")
    mode = "总额" if value["mode"] == "total" else "剩余额度"
    labels = '、'.join(CATEGORIES[key] for key in budget_categories(value.get("categories")))
    return f"{scope}{mode} {amount} 元；计入{labels}"


def meals_text(value, name):
    from bianliang.planning.meals import meal_with_defaults

    lines = [f"{entry['date']} {MEALS[entry['meal']]} {window_text(entry['window'])}，停留 {entry['stay_min']} 分钟"
             + ("，这顿一定要吃" if entry.get("required") else "")
             for entry in map(meal_with_defaults, value["meals"])]
    lines += [f"{entry['date']} 用「{name(entry['item_id'])}」代替{MEALS[entry['meal']]}"
              for entry in value.get("snack_substitutions", [])]
    return "；".join(lines) or "不安排餐次"


FIELD_TEMPLATES = {
    "dates": ("游玩日期", lambda v, n: v["start_date"] if v["start_date"] == v["end_date"] else f"{v['start_date']} 至 {v['end_date']}"),
    "day_windows": ("每日时间", lambda v, n: "默认 " + window_text(v["default"]) + "".join(
        f"；{day} {window_text(window)}" for day, window in v.get("overrides", {}).items())),
    "start_point": ("起点", lambda v, n: v["label"]),
    "end_point": ("终点", lambda v, n: v["label"]),
    "party": ("人数", lambda v, n: f"{v['size']} 人"),
    "transport_modes": ("交通方式", lambda v, n: "、".join(TRANSPORT_LABELS[key] for key in v)),
    "pace": ("游玩节奏", lambda v, n: {"more": "多安排", "balanced": "均衡", "relaxed": "轻松"}[v]),
    "walking_limit": ("步行上限", lambda v, n: f"{v['max_km']:g} 公里"),
    "free_days": ("自由活动日", lambda v, n: "、".join(v) or "无留空日"),
    "rest": ("固定休息", lambda v, n: ("；".join(f"{window_text(w)} 内休息 {w['duration_min']} 分钟" for w in v["windows"])
                                       or "需要休息，时段待补充") if v["needed"] else "不安排固定休息"),
    "play_eat_focus": ("玩与吃的侧重", lambda v, n: {"play": "游玩为主", "eat": "美食为主", "balanced": "均衡"}[v]),
    "spiciness": ("辣度上限", lambda v, n: {"none": "不辣", "mild": "微辣", "hot": "辣"}[v["max"]]),
    "taste_preferences": ("口味偏好", lambda v, n: "、".join(v) or "无偏好"),
    "dietary_exclusions": ("饮食禁忌", lambda v, n: "、".join(entry["text"] for entry in v) or "无禁忌"),
    "meal_authorizations": ("交给我们安排的餐次", meals_text),
    "budget": ("预算", budget_text),
    "crowd_preferences": ("客流偏好", lambda v, n: "、".join(
        text for key, text in (("avoid_crowds", "避开人多"), ("avoid_queues", "减少排队")) if v[key]) or "无偏好"),
    "visit_durations": ("停留时长", lambda v, n: "；".join(f"「{n(item)}」{entry['minutes']} 分钟" for item, entry in v.items()) or "未指定"),
    "entry_authorizations": ("为看节目入园或为吃菜到店", lambda v, n: "，".join(
        f"{entry['date']} 为「{n(entry['for_item_id'])}」前往「{n('place:' + entry['place_id'])}」" for entry in v) or "未同意"),
    "session_preferences": ("场次偏好", lambda v, n: "；".join(
        f"「{n(item)}」{entry['date'] or '游玩日期内'} {window_text(entry['window'])} 开始的场次"
        for item, entry in v.items()) or "未指定"),
    "day_assignments": ("指定游玩日", lambda v, n: "；".join(f"「{n(item)}」{day}" for item, day in v.items()) or "未指定"),
}


REASONS = {
    "scoped_walking_only": "本次少走路只适用于所选日期，整趟步行上限保持原值",
    "day_windows_outside_scope": "你只能修改所选日期的时间",
    "replan_changes_not_saved": "相关时间条件尚未保存，请先核对条件或接受对应提议",
    "no_itinerary": "还没有确认的行程",
    "invalid_scope": "日期范围须连续、在旅行内且不早于今天",
    "invalid_stay_extension": "只能延长进行中活动或下一项活动",
    "activity_not_grounded": "还不确定你要改哪一项活动，请告诉我活动名称",
    "invalid_evidence": "查询依据不足，请补充查询对象或日期",
    "quote_not_in_message": "还不确定你是否要这样改，请再说具体一点",
    "time_not_in_quote": "你没有说具体几点，我先不填每日时间",
    "malformed_item": "内容格式不符合要求",
    "unknown_field": "条件字段不受支持",
    "invalid_change": "修改内容格式有误",
    "invalid_value": "条件值不符合要求",
    "invalid_state": "条件状态不符合要求",
    "invalid_strength": "请检查你设置的条件",
    "invalid_provenance": "这项修改没能保存，请重新填写",
    "card_channel_reserved": "请通过对应卡片提交答案",
    "value_required": "请填写具体信息",
    "value_must_be_null": "清空或选了不限的条件，不能同时带具体内容",
    "unlimited_not_allowed": "该条件需要明确填写，不能选择不限",
    "invalid_date_range": "日期须为连续一至三天",
    "window_crosses_midnight": "结束时间须晚于开始时间，且不能跨日",
    "outside_dates": "条件日期不在本次游玩日期内",
    "needs_dates": "请先明确游玩日期",
    "overrides_need_dates": "请先明确游玩日期，再设置每日时间",
    "coordinates_need_pair": "位置的经纬度需要成对提供",
    "unknown_place": "未找到该地点",
    "party_breakdown_mismatch": "成人、儿童、老人加起来要等于总人数",
    "party_students_exceed": "学生人数不能超过成人和儿童的人数",
    "rest_windows_not_allowed": "不安排固定休息时不能指定休息时段",
    "substitution_needs_meal": "请先把要替换的那一餐交给我们安排",
    "invalid_snack_item": "未找到可用于代餐的菜品或门店",
    "invalid_program_item": "请先选择要看的节目，再选场次",
    "unsupported_currency": "目前只支持人民币预算",
    "field_not_in_question": "该条件不属于当前问题",
    "catalog_item_unavailable": "未找到可用的目录目标",
    "item_not_grounded": "还没找到你说的项目，可以先告诉我名字",
    "priority_required": "请选择必去或必吃、想去或想吃，或先放进候补",
    "not_backup": "这项目前不在候补里",
    "interest_not_found": "你选的项目里没有这一项",
    "invalid_group_reference": "有一项改动没看明白，这几项都还没改",
    "invalid_premise": "还不确定你要在什么情况下修改，这几项都还没改",
    "duplicate_group_reference": "同一项有多处改动，这几项都还没改",
    "group_item_rejected": "有一项改不了，这几项都还没改",
    "replan_question_stale": "这张追问卡已失效，请重新告诉小汴梁要怎样调整行程",
    "invalid_replan_answer": "补充的信息无法用于调整行程",
    "premise_failed": "你说的情况没有发生，这几项都还没改",
    "premise_pending": "暂时无法判断是否能改，请补充那天的节目场次或时间",
    "planning_prerequisites_failed": "请先确认想玩和想吃的项目，再补齐出行条件",
    "no_valid_changes": "没有可保存的有效修改",
    "question_not_open": "该问题已失效，请按当前卡片继续",
    "revision_conflict": "条件版本已变化，请刷新后重试",
}
STOP_REASONS = {"time_budget": "查询超时", "model_error": "小汴梁暂时不可用", "invalid_output": "暂时无法回答",
                "no_progress": "没有查到更多信息", "tool_budget": "暂时没有更多查询结果", "version_changed": "你的出行条件有变化"}


def field_text(field, condition, name=lambda item: item):
    label, render = FIELD_TEMPLATES[field]
    state = condition["state"]
    brief = {"unset": "未填写", "unlimited": OPEN_ENDPOINT_LABELS.get(field, "不限")}.get(state)
    if field == "meal_authorizations":
        brief = {"unset": "默认安排早、中、晚三餐", "unlimited": "你自己安排用餐"}.get(state)
    if state == "value":
        brief = render(condition["value"], name)
        brief += {"hard": "（必须满足）", "soft": "（偏好）"}.get(condition.get("strength"), "")
    return f"{label}：{brief}"


def free_periods_text(value, free_periods):
    parts = ["默认 " + window_text(value["default"])]
    for day, window in value["overrides"].items():
        edges = free_periods.get(day, [])
        label = proposal_day_text(day) if edges else day
        suffix = "".join("，之前自由活动" if edge == "start" else "，之后自由活动" for edge in sorted(edges, reverse=True))
        parts.append(f"{label} {window_text(window)}{suffix}")
    return "每日时间：" + "；".join(parts)


def priority_text(priority, item_id):
    eating = item_id.startswith(("food:", "vendor:"))
    return {"must": "必吃" if eating else "必去", "want": "想吃" if eating else "想去", "backup": "候补"}[priority]


def interest_timing_text(timing):
    start, end, label = (timing.get(key) for key in ("start", "end", "time_label"))
    when = timing.get("date_label") or ""
    if start and end:
        window = f"{start}–{end}"
        return when + (f"{label}（{window}）" if label and not re.fullmatch(r"\d{2}:\d{2}", label) else window)
    return when + (f"{start} 左右" if start else "")


def saved_interest_text(row, name):
    title = f"「{name(row['item_id'])}」"
    if row["action"] == "remove":
        return f"已从素材篮移除{title}"
    priority = priority_text(row["priority"], row["item_id"])
    if row.get("timing") and (when := interest_timing_text(row["timing"])):
        previous_priority = row["previous_priority"]
        if previous_priority == row["priority"]:
            text = f"已记下：{title}安排在{when}"
        else:
            verb = "改为" if previous_priority else "加入"
            text = f"已把{title}{verb}{priority}，安排在{when}"
        return f"{text}，排方案时会尽量照办"
    if row["action"] == "add":
        text = f"{title}已经在{priority}里了" if row["already_present"] else f"已把{title}加入{priority}"
    else:
        text = f"已把{title}改为{priority}"
    if row["rank"] is not None:
        text += f"，在同一等级里排第 {row['rank']} 位"
    return text


def nothing_changed_line(intents):
    # A turn must never come back blank; the model sometimes only tags an intent without any change.
    if any(intent.kind == "interest_change" for intent in intents):
        return {"kind": "not_applied", "text": "素材篮没有变化：没找到要改的项目，它可能不在素材篮里。", "action": "view_basket"}
    return {"kind": "not_applied", "text": "这条消息没有改动任何内容，可以换个说法再试一次。"}


def proposal_day_text(value):
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return f"{day.month}月{day.day}日"


def proposal_dates_text(payload):
    if payload.get("date"):
        return proposal_day_text(payload["date"])
    dates = payload.get("dates") or []
    first_day = proposal_day_text(dates[0]) if dates else None
    return f"{first_day}等 {len(dates)} 天" if first_day and len(dates) > 1 else first_day


def proposal_item_title(payload, name):
    item_id = payload.get("item_id")
    title = name(item_id) if item_id else None
    return title if title and title not in (UNKNOWN_ITEM_NAME, item_id) else None


def conflict_adjustment_text(payload, name):
    match payload.get("adjustment"):
        case "extend_window":
            day = proposal_dates_text(payload)
            start, end = payload.get("start"), payload.get("end")
            if day and start and end:
                return f"把 {day} 的游玩时间改为 {window_text(payload)}"
            if day and start:
                return f"把 {day} 的出发时间提前到 {start}"
            if day and end:
                return f"把 {day} 的结束时间推迟到 {end}"
            return "调整当日时间"
        case "move_to_other_day":
            day = proposal_dates_text(payload)
            title = proposal_item_title(payload, name) if day else None
            return f"把「{title}」改到 {day}" if title else "调整目标日期"
        case "add_day":
            day = proposal_dates_text(payload)
            if not day:
                return "增加一天"
            night = proposal_day_text(payload.get("needs_overnight"))
            description = f"增加一天（{day}）"
            return f"{description}，需要在 {night} 晚上住一晚" if night else description
        case "downgrade_must":
            item_id, priority = payload.get("item_id"), payload.get("priority")
            title = proposal_item_title(payload, name)
            if title and priority in ("want", "backup", "remove"):
                original = priority_text("must", item_id)
                if priority == "remove":
                    return f"把「{title}」从{original}中移除"
                return f"把「{title}」从{original}改为{priority_text(priority, item_id)}"
            return "把必去改为想去，或把必吃改为想吃"
        case "cancel_free_day":
            day = proposal_dates_text(payload)
            if not day:
                return "取消留空"
            multiple_days = not payload.get("date") and len(payload.get("dates") or []) > 1
            days = "这些天" if multiple_days else "这天"
            return f"取消 {day} 的留空，{days}也安排行程"
        case "shorten_stay":
            minutes = payload.get("minutes")
            if minutes is None:
                return "缩短停留时间"
            title = proposal_item_title(payload, name)
            return f"把「{title}」的停留时间缩短到 {minutes} 分钟" if title else "少停留一会儿"
        case "shorten_rest":
            minutes = payload.get("minutes")
            return f"把每段休息缩短到最多 {minutes} 分钟" if minutes is not None else "缩短休息时间"
        case "close_default_rest":
            return "关闭默认休息"
        case "relax_required_meal":
            return f"{payload['date']} 的{MEALS[payload['meal']]}改为尽量安排"
        case "relax_condition":
            field = FIELD_TEMPLATES.get(payload.get("field"))
            if field and payload.get("direction") == "increase_limit":
                return f"放宽「{field[0]}」的上限"
            return "调整必须满足的条件"
        case _:
            return "调整行程安排"


PROPOSAL_TEMPLATES = {
    "coverage_exception": lambda p, n: "本次只安排" + ("吃的" if p["group"] == "play" else "玩的") + "，保留原兴趣",
    "conflict_adjustment": conflict_adjustment_text,
    "add_interest": lambda p, n: f"把「{n(p['object'])}」加入{priority_text(p['to']['priority'], p['object'])}",
    "remove_interest": lambda p, n: f"移除「{n(p['object'])}」",
    "change_priority": lambda p, n: f"把「{n(p['object'])}」改为{priority_text(p['to']['priority'], p['object'])}",
    "adopt_backup": lambda p, n: f"把候补「{n(p['object'])}」改为{priority_text(p['to']['priority'], p['object'])}",
    "relax_requirement": lambda p, n: f"将{field_text(p['object'], p['from'], n)}改为{field_text(p['object'], p['to'], n)}",
}


def proposal_text(proposal, name):
    payload = proposal["payload"]
    description = PROPOSAL_TEMPLATES[proposal["kind"]](payload, name)
    change = payload.get("change", {})
    if proposal["kind"] != "relax_requirement" and change.get("rank") is not None:
        description += f"，在同一等级里排第 {change['rank']} 位"
    suffix = {"failed": "你说的情况没有发生，这几项都还没改", "pending": "还需要确认你说的情况，这几项都还没改"}.get(
        proposal["premise_status"], "需要你点击接受")
    source = f"。依据你之前说的‘{change['quote']}’。" if payload.get("quote_turn") == "history" else ""
    return f"提议：{description}——{suffix}{source}"


TOOL_NAMES = {"catalog_search": "目录搜索", "catalog_detail": "资料详情", "sessions_on_date": "节目场次",
              "food_suppliers": "美食供应", "weather": "天气", "route_estimate": "交通估时", "hotel_search": "酒店查询",
              "trip_state": "旅行状态", "candidate_detail": "候选详情", "conflict_report": "冲突报告", "job_status": "任务状态"}


def stopped_text(session, outcome):
    queries = []
    for row in outcome.tool_calls:
        args = row["arguments"] if isinstance(row["arguments"], dict) else {}
        objects = []
        for key in ("q", "item_id", "food_item_id", "place_id", "from_place_id", "to_place_id", "candidate_id", "report_id", "job_id", "date", "check_in", "check_out"):
            if key in args:
                identity = str(args[key])
                item = session.get(CatalogItem, identity if ":" in identity else "place:" + identity)
                if item:
                    objects.append(item.title)
                elif not key.endswith("_id"):
                    objects.append(identity)
        queries.append(TOOL_NAMES.get(row["name"], "其他查询") + ("（" + "、".join(objects) + "）" if objects else ""))
    if outcome.stop_reason == "model_unresponsive":
        return f"这次没能查到结论。已查询：{'、'.join(queries) or '暂无查询记录'}。请稍后再发一次。"
    next_step = "请稍后重试。" if outcome.stop_reason == "model_error" else "可以换个说法或指定日期再问。"
    return f"这次没能查到结论（{STOP_REASONS[outcome.stop_reason]}），已查询：{'；'.join(queries) or '暂无查询记录'}。{next_step}"


def outcome_lines(session, latest, applied, proposals, rejected, clarifications, *, final=True, intents=(), text=""):
    names = {}

    def name(item_id):
        if item_id not in names:
            item = session.get(CatalogItem, item_id)
            names[item_id] = item.title if item else UNKNOWN_ITEM_NAME
        return names[item_id]

    lines = []
    fields = (latest.get("requirements") or {}).get("fields", {})
    for row in applied:
        if row["kind"] in NOTE_EFFECTS:
            prefix = "已记下：" if row["kind"] == ADD_KIND else "已不再记："
            lines.append({"kind": row["kind"], "note_id": row["note_id"], "note_text": row["note_text"],
                          "text": prefix + row["note_text"]})
        elif row["kind"] == "requirement":
            field = row["field"]
            saved = (free_periods_text(fields[field]["value"], row["free_periods"]) if row.get("free_periods")
                     else field_text(field, fields[field], name))
            lines.append({"kind": "saved", "text": "已保存的条件：" + saved})
            if field == "budget" and fields[field].get("strength") == "hard" and (
                    quote := (fields[field].get("provenance") or {}).get("quote")):
                # 对话理解总纲 v1.4 第 7 节：按“不能超”记时说清依据和后果。
                lines.append({"kind": "saved", "text": f"预算按“不能超”记：你说了“{quote}”。超出就排不出方案；"
                                                       "想改成尽量不超，说一声“预算尽量不超”就行。"})
            if field == "dietary_exclusions" and any(entry.get("tag") == "allergy" for entry in fields[field].get("value") or []):
                lines.append({"kind": "saved", "text": ALLERGY_NOTE})
            lines.extend({"kind": "saved", "text": defaulted_window_text(entry, fields["day_windows"]["value"])}
                         for entry in row.get("defaulted_windows", []))
        elif row["kind"] in ("free_period_notice", "planning_held"):
            lines.append({"kind": "saved", "text": row["text"]})
        elif row["kind"] == "interest":
            lines.append({"kind": "saved", "text": saved_interest_text(row, name), "action": "view_basket"})
        elif row["kind"] == "job":
            lines.append({"kind": "saved", "text": "开始为你安排行程，完成后就能预览。" if row["created"] else "可以继续查看这次安排的进度。"})
        elif row["kind"] == "arrange_card":
            heard = " · ".join(row["heard"])
            prefix = f"我按你说的填好了「帮我安排」卡：{heard}。" if heard else ""
            if "date_unconfirmed" in row:
                date_quote = row["date_unconfirmed"]
                missing = f"你说的“{date_quote}”我没对上具体日期" if date_quote else "日期我没对上"
                receipt = (f"{missing}，请在卡上选好日期，再点「用这些生成行程」。" if heard else
                           f"{missing}，请先在「帮我安排」卡上选好日期，小汴梁会推荐一组玩和吃的。")
            else:
                receipt = ("核对后点「用这些生成行程」。" if heard else
                           "先在「帮我安排」卡上选好时间，小汴梁会推荐一组玩和吃的。")
            lines.append({"kind": "arrange_card", "text": prefix + receipt})
        elif row["kind"] == "replan" and not (row.get("global_change") or row.get("free_days")):
            start = date.fromisoformat(row["start_date"])
            labels = [f"{day.month} 月 {day.day} 日（第 {(day - start).days + 1} 天）" for day in map(date.fromisoformat, row["dates"])]
            lines.append({"kind": "replanning", "text": "已开始重新安排 " + "、".join(labels) + "，生成后请在预览页确认。"})
        elif row["kind"] in ("adjustment", "replan"):
            lines.append({"kind": "next_step", "text": row["text"]})
        if row["kind"] == "replan":
            lines.extend({"kind": "replanning", "text": notice} for notice in row.get("notices", []))
    lines.extend({"kind": "proposal", "text": proposal_text(row, name)} for row in proposals)
    for question in latest["questions"] if final else []:
        card = question["card"]
        if card.get("purpose") in ("replan_location", "replan_dates"):
            lines.append({"kind": "question", "text": card["title"]})
            continue
        if quote := card.get("walking_limit_quote"):
            lines.append({"kind": "question", "text": f"你提到‘{quote.strip().rstrip('。！？!?')}’，每天大概走多少合适？"})
            if question["fields"] == ["walking_limit"]:
                continue
        options = [str(option.get("label", option.get("text", option.get("value", "待选择"))))
                   if isinstance(option, dict) else str(option) for option in card.get("options") or []]
        question_fields = question["fields"]
        if not question_fields:
            continue
        labels = "、".join("出发日期" if field == "dates" else FIELD_TEMPLATES[field][0] for field in question_fields)
        prefix = "请补充："
        if card.get("missing_parts") and question["fields"] == ["budget"]:
            prefix, labels = "还需要你确认预算按", "、".join(BUDGET_PARTS[key] for key in card["missing_parts"])
        lines.append({"kind": "question", "text": prefix + labels + ("（" + " / ".join(options) + "）" if options else "")})
    lines.extend({"kind": "question", "text": "请澄清：" + entry.text} for entry in clarifications if final)
    explicit_agreement = bool(re.fullmatch(r"\s*(?:(?:好的?|行|嗯|可以)[，,\s]*)?(?:确认(?:这个方案)?|同意|就这样(?:吧)?|可以|好的?)[。！!\s]*", text))
    timed_items = {row["item_id"] for row in applied
                   if row["kind"] == "interest" and (row.get("timing") or {}).get("start")}
    shown_note_issues = set()
    for row in rejected:
        if row.get("kind") in NOTE_FIELDS:
            reason = row["reason"]
            if reason in SILENT_NOTE_ISSUES:
                continue
            if reason not in shown_note_issues:
                lines.append({"kind": "traveler_note_not_applied", "reason": reason,
                              "text": NOTE_REJECTION_TEXT.get(reason, "这条同行情况没有记下或删除。")})
                shown_note_issues.add(reason)
            continue
        if row.get("kind") == "auto_replan":
            continue
        if row.get("kind") == "rest_window":
            lines.append({"kind": "not_applied", "text": "休息时段未采用：原话里没有这个时间。"})
            continue
        if row.get("kind") == "interest_timing":
            has_time = row["item_id"] in timed_items
            if has_time and row["reason"] in ("period_not_in_quote", "clock_not_in_quote"):
                continue
            if row["reason"] == "date_unresolved":
                reason = "日期未采用：不在这次行程日期里或说法不明确。"
            elif has_time and row["reason"] == "date_not_in_quote":
                reason = "日期未采用：原话里没有这个日期。"
            else:
                reason = "时间未采用：原话里没有这个时间。"
            line = {"kind": "not_applied", "text": f"{name(row['item_id'])}的{reason}"}
            if line not in lines:
                lines.append(line)
            continue
        if defaults := row.get("defaulted_windows"):
            lines.extend({"kind": "not_applied", "text": defaulted_window_text(entry)} for entry in defaults)
            continue
        if (row.get("kind") == "planning_request" and row.get("detail") == "planning_prerequisites_failed"
                and (latest.get("trip") or {}).get("lifecycle") in BEFORE_DEPARTURE):
            codes = {reason["code"] for reason in row.get("reasons", [])}
            if codes and codes <= {"missing_key_requirements", "interests_not_confirmed"}:
                missing = latest["requirements"]["missing_key_requirements"]
                lines.append(planning_next_step(missing=missing).model_dump(exclude_none=True))
                continue
        field = row.get("field")
        label = FIELD_TEMPLATES[field][0] if field in FIELD_TEMPLATES else {"answer": "回答", "group": "关联修改", "planning_request": "规划请求"}.get(row.get("kind"), "修改")
        reason = REASONS.get(row.get("reason", row.get("detail")), "这项没有改成功，请检查你填写的内容")
        text = reason if row.get("reason") == "time_not_in_quote" else f"未采用的{label}：{reason}"
        lines.append({"kind": "not_applied", "text": f"{text}。"})
    if final and not applied and (explicit_agreement or any(intent.kind == "feedback" for intent in intents)):
        lines.append({"kind": "confirmation_required", "text":
            "这条消息没有确认任何内容。确认方案请点「确认这个方案」；接受提议请点对应按钮。"})
    return lines
