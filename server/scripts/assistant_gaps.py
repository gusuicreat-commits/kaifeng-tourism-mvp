"""Summarize unresolved visitor questions and history references from a read-only local database snapshot."""

import argparse
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from functools import cache
from itertools import groupby
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import aliased

from bianliang.content import repo
from bianliang.content.models import CatalogItem
from bianliang.planning.availability import available_prices
from bianliang.planning.facts import Facts, load_facts
from bianliang.workflow.models import AgentTurn, Message
from bianliang.workflow.state import RECENT_MESSAGE_LIMIT
from scripts.catalog_files import FACT_LABELS, ROUTE_DIR, SHANGHAI, business_date, read_json, readonly, write_json
from scripts.source_routes import Registry

EXCERPT_SIZE = 40
REDACTION = "[已隐去]"
PRIVATE = re.compile(
    r"(?:https?://|www\.)[^\s<>]+|[\w.+%-]+@[\w.-]+\.[^\W\d_]+"
    r"|\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b"
    r"|(?<!\d)(?:\d{17}[\dX]|\d{15})(?!\d)"
    r"|(?<!\d)(?:(?:\+?86|0086)[\s-]*)?1[3-9](?:[\s-]*\d){9}(?!\d)"
    r"|(?<!\d)(?:\(0\d{2,3}\)|0\d{2,3})[\s-]*\d{7,8}(?!\d)"
    r"|(?:姓名|住址|身份证号|手机号|微信号|账号|owner_ref)\s*[:：=]\s*[^\s，。；、,;]+",
    re.IGNORECASE,
)
CONTEXT_WORDS = re.compile(
    r"^(?:(?:开封市?(?=\s|$|晚上|夜间|晚间)|晚上|夜间|晚间|上午|下午)\s*)+"
    r"|(?:\s*(?:晚上|夜间|晚间|上午|下午))+$"
)
GENERIC = {"", "开封", "开封市", "景点", "演出", "节目", "夜景", "夜游", "美食", "餐厅", "门店", "活动", "好玩的"}
RECOMMENDATION = re.compile(r"有什么(?:好玩|好吃|好看|推荐|演出|景点|节目|活动)|推荐(?:一下)?(?:开封)?(?:的)?(?:景点|美食|夜游)")
OPENING_QUESTION = re.compile(r"(?P<name>[^\s，。！？?,]+?)(?:几点|什么时候)(?P<field>开门|关门|停止入园)[？?。]?")
OPENING_FIELDS = {"开门": "opens_at", "关门": "closes_at", "停止入园": "last_entry_at"}
PER_CAPITA_QUESTION = re.compile(r"(?P<name>[^\s，。！？?,]+?)人均(?:多少钱|多少|费用是多少)[？?。]?")
FACT_REASONS = {"no_sessions_for_date": "session", "no_rule_for_date": "opening",
                "price_rules_missing": "admission", "no_suppliers": "supply"}
REASONS = {
    "catalog_match": "不限类型或去掉泛词后命中已发布目录",
    "catalog_missing": "原词和核心词不限类型重搜均未命中",
    "no_sessions_for_date": "指定日期查无场次",
    "no_sessions_in_window": "当日有场次，指定时段内无场次",
    "no_rule_for_date": "指定日期查无所问的开放信息",
    "price_rules_missing": "查无适用的人均或票价规则",
    "no_suppliers": "已知菜品查无供应记录",
    "fact_found": "现库复查已能取得所问事实",
    "recommendation": "泛问推荐，缺少可核查的具体对象和事实",
    "answer_without_basis": "本轮标记为提问且作答无工具依据，未定位到公共资料缺口",
    "unresolved": "工具未返回完整结果，未定位到公共资料缺口",
}
HEADINGS = {"search_miss": "库里有命中或可复查事实", "data_gap": "资料待补", "vague": "泛问或待定位"}
RECALL_KEYWORDS = re.compile(r"之前|刚才|前面|上次|我说过|我刚说|还记得|忘了")
RECALL_QUOTE = re.compile(r'“([^”]+)”|「([^」]+)」|"([^"\n]+)"')
RECALL_CLAUSE = re.compile(r"我(?:(?:之前|刚才|前面|上次)?说过|(?:刚|刚才|之前|前面|上次)说)"
                           r"[：:，,\s]*([^，。！？；,!?;\n]+)")
WINDOW_LABELS = {"inside": "窗口内", "outside": "窗口外", "manual": "需人工看"}


def excerpt(value):
    parts, end = [], 0
    for match in PRIVATE.finditer(value):
        if match.start() >= EXCERPT_SIZE:
            break
        parts.extend((value[end:match.start()], REDACTION))
        end = match.end()
    parts.append(value[end:EXCERPT_SIZE])
    scrubbed = " ".join("".join(parts).split())
    for marker in re.finditer(re.escape(REDACTION), scrubbed):
        if marker.start() < EXCERPT_SIZE < marker.end():
            return scrubbed[: EXCERPT_SIZE - len(REDACTION)].rstrip() + REDACTION
    return scrubbed[:EXCERPT_SIZE]


def core_keyword(query):
    query = " ".join(query.split())
    return CONTEXT_WORDS.sub("", query).strip(" ，、:：")


def reference_window(content, prior):
    quotes = [next(part for part in match.groups() if part is not None) for match in RECALL_QUOTE.finditer(content)]
    references = quotes or RECALL_CLAUSE.findall(content)
    if len(references) != 1:
        return "manual"
    reference = re.sub(r"\s+", "", references[0]).strip("，。！？；,.!?;")
    if len(reference) < 4:
        return "manual"
    matches = [index for index, previous in enumerate(prior) if reference in re.sub(r"\s+", "", previous)]
    if len(matches) != 1:
        return "manual"
    return "inside" if len(prior) - matches[0] <= RECENT_MESSAGE_LIMIT else "outside"


def memory_followups(session, since, until):
    reply = aliased(Message)
    reply_text = (select(reply.content)
                  .where(reply.conversation_id == Message.conversation_id, reply.turn_id == Message.turn_id,
                         reply.role == "assistant")
                  .order_by(reply.created_at, reply.message_id).limit(1).scalar_subquery())
    candidates = session.execute(select(Message.message_id, Message.conversation_id, reply_text)
        .where(Message.role == "user", Message.created_at >= since, Message.created_at < until,
               Message.content.op("~")(RECALL_KEYWORDS.pattern))).all()
    if not candidates:
        return []
    answers = {identity: answer for identity, _, answer in candidates}
    conversation_ids = {conversation_id for _, conversation_id, _ in candidates}
    history = session.execute(select(Message.conversation_id, Message.message_id, Message.content, Message.created_at)
        .where(Message.conversation_id.in_(conversation_ids), Message.created_at < until)
        .order_by(Message.conversation_id, Message.created_at, Message.message_id))
    results = []
    for conversation_id, rows in groupby(history, key=lambda row: row.conversation_id):
        prior = []
        for _, identity, content, created in rows:
            if identity in answers:
                answer = answers[identity]
                results.append({"date": business_date(created).isoformat(), "conversation_id": str(conversation_id)[:8],
                                "text": excerpt(content), "message_count": len(prior) + 1,
                                "window": reference_window(content, prior),
                                "answer": excerpt(answer) if answer is not None else None})
            prior.append(content)
    return results


@dataclass(frozen=True)
class Target:
    item_id: str
    type: str
    id: str
    name: str


@dataclass(frozen=True)
class Finding:
    category: str
    reason: str
    keyword: str = ""
    objects: tuple[Target, ...] = ()
    fact_type: str = ""
    day: date | None = None

    def key(self):
        return self.category, tuple(item.item_id for item in self.objects) or self.keyword.casefold()


def analyze(session, route_index, as_of, *, days=7):
    if days < 1:
        raise ValueError("对话回看至少覆盖一天")
    start = as_of - timedelta(days=days)
    since, until = (datetime.combine(day, time.min, SHANGHAI) for day in (start, as_of))
    query = (select(AgentTurn.created_at, AgentTurn.tool_calls, AgentTurn.result["answer"]["basis"].as_string(),
                    AgentTurn.result["intents"], Message.conversation_id, Message.content)
             .join(Message, Message.message_id == AgentTurn.message_id)
             .where(AgentTurn.created_at >= since, AgentTurn.created_at < until, Message.role == "user")
             .order_by(AgentTurn.created_at.desc(), AgentTurn.turn_id))

    @cache
    def target(item_id):
        item = session.get(CatalogItem, item_id)
        if item and item.publish_status == "published":
            return Target(item.item_id, item.item_type, getattr(item, f"{item.item_type}_id"), item.title)

    @cache
    def search(query):
        matches = repo.list_catalog(session, None, query, 10, 0)["items"]
        return tuple(target(row["item_id"]) for row in matches)

    @cache
    def price_facts():
        return Facts(load_facts(session))

    @cache
    def fact_available(item, fact, day, field=None):
        if fact == "supply":
            return bool(repo.food_supplies(session, item.id))
        if not day:
            return False
        if fact == "session" and item.type in {"place", "program"}:
            lookup = repo.sessions_for_date if item.type == "program" else repo.sessions_at_place
            return bool(lookup(session, item.id, day)["items"])
        if fact == "opening":
            detail = repo.get_catalog_item(session, item.item_id, day) or {}
            rules = (detail.get("opening") or {}).get("items", [])
            return any(not field or rule["closed"] or rule.get(field) for rule in rules)
        if fact in {"per_capita", "admission"}:
            rules = available_prices(price_facts(), item.type, item.id, day)
            return any(rule["unit"] == "person" for rule in rules) if fact == "per_capita" else bool(rules)
        return False

    groups = {}
    turns = invalid = without_basis = 0
    for created, calls, basis, intents, conversation_id, content in session.execute(query):
        turns += 1
        invalid += sum(call["result"].get("status") == "invalid_args" for call in calls)
        question_without_basis = basis == "none" and any(intent.get("kind") == "question" for intent in (intents or []))
        without_basis += question_without_basis
        findings = [finding for call in calls if call["result"].get("status") in {"empty", "partial"}
                    for finding in classify_call(call, content, search, target, fact_available)]
        if question_without_basis and not findings:
            day = created.astimezone(SHANGHAI).date()
            findings.append(classify_answer(content, day, search, fact_available))
        sample = {"text": excerpt(content), "conversation_id": str(conversation_id)[:8]}
        seen = set()
        for finding in findings:
            key = finding.key()
            group = groups.setdefault(key, {"keyword": finding.keyword, "objects": [asdict(item) for item in finding.objects],
                                            "count": 0, "evidence": [], "examples": []})
            evidence = {"reason": finding.reason, "fact_type": finding.fact_type or None,
                        "date": finding.day.isoformat() if finding.day else None}
            if evidence not in group["evidence"]:
                group["evidence"].append(evidence)
            if key not in seen:
                group["count"] += 1
                if sample not in group["examples"] and len(group["examples"]) < 3:
                    group["examples"].append(sample)
                seen.add(key)

    categories = {category: [] for category in HEADINGS}
    for (category, _), group in groups.items():
        if category == "data_gap":
            facts = {row["fact_type"] for row in group["evidence"] if row["fact_type"]}
            group.update(route_index.find({(item["type"], item["id"], fact) for item in group["objects"]
                                           for fact in facts | ({"regular_session"} if "session" in facts else set())}))
        categories[category].append(group)
    counts = {category: len(rows) for category, rows in categories.items()}
    return {"start": start.isoformat(), "end_exclusive": as_of.isoformat(), "days": days, "turns": turns,
            "invalid_args": invalid, "questions_without_basis": without_basis, "counts": counts,
            "memory_followups": memory_followups(session, since, until), **categories}


def classify_call(call, content, search, target, fact_available):
    name, result = call["name"], call["result"]
    args = call.get("arguments") or {}
    if name == "catalog_search" and result["status"] == "empty":
        return [classify_search(args.get("q", ""), content, search)]

    gaps = result.get("gaps") or []
    identity = {"catalog_detail": args.get("item_id"), "sessions_on_date": args.get("item_id"),
                "food_suppliers": args.get("food_item_id")}.get(name)
    item = target(identity) if identity else None
    if not item:
        return [Finding("vague", "unresolved", excerpt(content))]
    if name == "food_suppliers" and result["status"] == "empty":
        gaps = [{"reason": "no_suppliers"}]
    findings = []
    for gap in gaps:
        reason = gap.get("reason")
        day = business_date(gap.get("date") or (result.get("scope") or {}).get("date") or args.get("date"))
        if reason == "no_sessions_in_window":
            findings.append(Finding("vague", reason, objects=(item,), day=day))
        elif fact := FACT_REASONS.get(reason):
            fact = "per_capita" if fact == "admission" and item.type == "vendor" else fact
            category, reason = ("search_miss", "fact_found") if fact_available(item, fact, day) else ("data_gap", reason)
            findings.append(Finding(category, reason, objects=(item,), fact_type=fact, day=day))
    return findings or [Finding("vague", "unresolved", excerpt(content), (item,))]


def classify_search(raw_query, content, search):
    query = raw_query.strip()
    core = core_keyword(query)
    if RECOMMENDATION.search(content) or core in GENERIC:
        return Finding("vague", "recommendation")
    matches = {item.item_id: item for term in dict.fromkeys((query, core)) if term and term not in GENERIC
               for item in search(term)}
    keyword = excerpt(core)
    if matches:
        return Finding("search_miss", "catalog_match", keyword, tuple(matches[key] for key in sorted(matches)))
    if not keyword or PRIVATE.search(core) or re.search(r"[？?]|(?:哪里|怎么|多少|推荐|附近)", core):
        return Finding("vague", "unresolved", excerpt(content))
    return Finding("data_gap", "catalog_missing", keyword)


def classify_answer(content, day, search, fact_available):
    question = OPENING_QUESTION.fullmatch(content.strip())
    if question:
        finding = check_named_fact(question["name"], day, {"place", "vendor"}, "opening", "no_rule_for_date",
                                   search, fact_available, field=OPENING_FIELDS[question["field"]])
        if finding:
            return finding
    question = PER_CAPITA_QUESTION.fullmatch(content.strip())
    if question:
        finding = check_named_fact(question["name"], day, {"vendor"}, "per_capita", "price_rules_missing",
                                   search, fact_available)
        if finding:
            return finding
    if RECOMMENDATION.search(content):
        return Finding("vague", "recommendation")
    return Finding("vague", "answer_without_basis", excerpt(content))


def check_named_fact(name, day, kinds, fact, reason, search, fact_available, *, field=None):
    targets = [item for item in search(name) if item.type in kinds and item.name == name]
    if len(targets) == 1:
        item, = targets
        category, reason = ("search_miss", "fact_found") if fact_available(item, fact, day, field) else ("data_gap", reason)
        return Finding(category, reason, objects=(item,), fact_type=fact, day=day)


def markdown(report):
    def safe(value):
        return re.sub(r"([\\`*_\[\]<>!|])", r"\\\1", value)

    lines = [f"## 游客问到但查不到（近 {report['days']} 天）", "",
             f"- 对话日期 {report['start']} 至 {report['end_exclusive']}（不含报告日），读取 {report['turns']} 轮。"
             f"无工具依据的提问 {report['questions_without_basis']} 轮，参数无效 {report['invalid_args']} 次。",
             "- 各类条数按对象或关键词归并。同一轮重复查询同一组只计一次。", ""]
    for category, title in HEADINGS.items():
        groups = report[category]
        lines.extend([f"### {title}（`{category}`，{len(groups)} 条）", ""])
        for row in groups:
            label = "、".join(f"{safe(item['name'])} `{item['item_id']}`" for item in row["objects"])
            if not label:
                label = ("泛问推荐" if not row["keyword"] else "未定位具体资料") if category == "vague" else safe(row["keyword"])
            reasons = "、".join(dict.fromkeys(
                " ".join(part for part in (item["date"], REASONS[item["reason"]]) if part) for item in row["evidence"]))
            lines.append(f"- {label}（{row['count']} 轮）{reasons}。")
            if category == "data_gap":
                route = f"已有复查路线 `{row['route_ids'][0]}`" if row["route_ids"] else "需要新找来源"
                facts = "、".join(dict.fromkeys(FACT_LABELS[item["fact_type"]] for item in row["evidence"] if item["fact_type"]))
                lines.append(f"  - {'缺' + facts + '。' if facts else ''}{route}。")
            lines.extend(f"  - 示例「{safe(item['text'])}」（会话 `{item['conversation_id']}`）"
                         for item in row["examples"])
        if not groups:
            lines.append("无。")
        lines.append("")
    followups = report.get("memory_followups", [])
    lines.extend([f"## 疑似接不上前文（近 {report['days']} 天，{len(followups)} 轮）", "",
                  f"- 关键词初筛，按当时的消息顺序回算当前消息之前 {RECENT_MESSAGE_LIMIT} 条。"
                  "会话消息数含本条，不含其回复。仅供人工判断，不代表助手答错。", ""])
    for row in followups:
        answer = row["answer"]
        shown_reply = f"「{safe(answer)}」" if answer else ("未存回复" if answer is None else "空回复")
        lines.append(f"- {row['date']} 会话 `{row['conversation_id']}`，当时 {row['message_count']} 条消息，"
                     f"{WINDOW_LABELS[row['window']]}。游客「{safe(row['text'])}」，回答 {shown_reply}。")
    if not followups:
        lines.append("无。")
    lines.append("")
    return "\n".join(lines)


def main():
    from scripts.weekly_freshness import RouteIndex

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="bianliang_demo")
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(SHANGHAI).date())
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--routes", type=Path, default=ROUTE_DIR / "routes.json")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be positive")
    routes = RouteIndex(Registry.model_validate(read_json(args.routes)))
    with readonly(args.database) as session:
        report = analyze(session, routes, args.as_of, days=args.days)
    if args.json:
        write_json(args.json, report)
    print(markdown(report), end="")


if __name__ == "__main__":
    main()
