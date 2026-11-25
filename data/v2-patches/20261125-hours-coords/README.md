# D19 · 11 月 26 日以后营业时间与地点坐标

在 `bianliang_d19` 补上 **6/13 处常规营业参考、4/7 处坐标**。这 6 处三天均有规划窗，其中 4 处采用冬令时段，2 处仅补午段。**既有 54 条的冬季覆盖新增 0 条**。
仍缺营业时段 6 处、仍缺坐标 3 处，重叠 2 处，合计 **7 个地点有待补项**。爱思嘉按任务允许跳过，单列。
副本发布 **0 错误、0 警告**，陈列馆两日规划缺坐标路段 **2→0**。演示库仅 SELECT，保留验收副本。

表头验收日期为 2026 年，时刻按 `Asia/Shanghai`。本次新增营业规则只在 11-26 至 12-31 作参考，均为 `reference` / `unverified` / `internal_only`。有开放窗不表示逐日实测，末入无资料留空，`closed=false` 表示该行是时段规则而非闭馆规则，不等于已确认全年无休。两家分段门店没把晚段写成第二条同日规则，因为规划会对同日常规规则取交集。

## 地点总表与三日副本实测

三个日期用生产路径 `Facts.opening` → `opening_window` 计算。发布前 13 个目标在三个日期均无窗口。「—」表示该字段不在地点的任务核对范围内，「无」是本次副本不返回窗口，不表示现实闭馆。

| 地点 / ID | 11-26 窗口 | 12-01 窗口 | 12-20 窗口 | 副本坐标（纬度、经度，GCJ-02） | 结论、依据与取舍 |
| --- | --- | --- | --- | --- | --- |
| 宜生斋 `pl_wb_vendor_000028` | 无 | 无 | 无 | — | 未找到营业时段。商务部老字号页仅证实总店在南羊小区 1 号楼 1 层西头，高德代理没有营业字段，历史按日 07:30–20:00 不延用。 `raw/web-yisheng_official.txt`、`raw/poi-pl_wb_vendor_000028-1.json` |
| 益品虾皇（鼎立总店） `pl_wb_vendor_000031` | 无 | 无 | 无 | — | 未找到可用营业时段。状元榜检索能定位同店，但正文读取 403，高德代理无营业字段，历史按日 12:00–23:00 不延用。 `raw/web-yipin_ranking.txt`、`raw/poi-pl_wb_vendor_000031-1.json` |
| 禾源灌汤包子（金祥路直营店） `place_heyuan_jinxiang` | 10:00–14:30 | 10:00–14:30 | 10:00–14:30 | — | 携程同分店、同地址。保留午段供规划，晚段 17:00–21:30 只留原文，不跨午休。 `raw/web-heyuan_ctrip.txt` |
| 邢家锅贴老店（金明广场店） `place_xingjia_jinmingguangchang` | 11:00–14:30 | 11:00–14:30 | 11:00–14:30 | — | 十六番同名分店明确周一至周日。保留午段，晚段 17:00–21:30 只留原文。 `raw/web-xingjia_16fan.txt`、`raw/web-xingjia_trip.txt` |
| 兰考县文化交流中心 `lankaowenhua` | 08:30–17:00 | 08:30–17:00 | 08:30–17:00 | — | 2024-12-20 兰考县文旅局冬季口径。2019 年县政府介绍为 08:00 开门，取更新的景区口径，不套用到各内馆。 `raw/web-lankao_gov.txt`、`raw/web-lankao_center.txt` |
| 启封故园 `qifeng` | 09:00–17:30（末入 17:30） | 09:00–17:30（末入 17:30） | 09:00–17:30（末入 17:30） | — | 开封本地宝冬季窗口、票务商品和携程日期窗有冲突，取交集 09:00–17:30。票务页明确 17:30 停止入场，作为参考截止。 `raw/web-qifeng_local.txt`、`raw/web-qifeng_tickets.txt`、`raw/web-qifeng_ctrip.txt` |
| 岳飞庙 `yuefeimiao` | 08:30–17:00 | 08:30–17:00 | 08:30–17:00 | — | 携程朱仙镇岳飞庙景点页列冬季 08:30–17:00。去哪儿读取受限，未作采纳证据。不套用汤阴岳庙。 `raw/web-yuefei_ctrip.txt`、`raw/web-yuefei_qunar.txt` |
| 爱思嘉·农业嘉年华 `aisijia` | 无 | 无 | 无 | — | 按任务允许跳过，撤下的卡片不恢复。三日无规划营业窗。  |
| 焦裕禄纪念园 `jiaoyulu` | 08:30–17:00 | 08:30–17:00 | 08:30–17:00 | — | 县文旅局冬季口径，仅用纪念园景区时段，不推断独立体验收费项目的开放。 `raw/web-lankao_gov.txt` |
| 楼中楼酒店（汴梁小宋城店） `pl_wb_vendor_000004` | 无 | 无 | 无 | 34.802931, 114.310776 · `B0J2A57XU5` · 修订 6 | 高德同分店为「汴梁小宋城-楼中楼(暂停营业)」，大梁路西段 208 号汴梁小宋城。携程地址为同商业体一楼擂台东侧 6/7 号，虽有旧时段但与暂停营业提示冲突，只补位置。 `raw/poi-pl_wb_vendor_000004-1.json`、`raw/web-lzl_ctrip2.txt` |
| 开封市福兴斋清真食品厂（福兴斋品牌） `pl_wb_vendor_000027` | 无 | 无 | 无 | 空（修订 4） | 祥符区市场监管公示的目标是朱仙镇北关生产厂。高德的直销处和其他品牌门店均不替代厂址，零售时段也不适用。 `raw/web-manufacturer_gov.txt`、`raw/poi-pl_wb_vendor_000027-4.json` |
| 雨诺生态园 `yunuo` | 无 | 无 | 无 | 空（修订 4） | 通许县政府资料证实北孙营村的项目，未列开放时间。高德命中村委会、党群服务中心、园内民宿等，均未拿来代替园区主点。第三方暂停营业标签只作线索。 `raw/web-yunuo_gov.txt`、`raw/poi-yunuo-1.json`、`raw/web-yunuo_map_status.txt` |
| 余店乡村旅游度假区 `yudian` | 无 | 无 | 无 | — | 检索命中余店村历史试营业报道和景区名录，未给当前接待时段，相关正文读取未成功。不能把村庄可通行当作度假区开放。 `raw/search-yudian.txt`、`raw/web-yudian_city.txt`、`raw/web-yudian_cri.txt` |
| 刘少奇在开封陈列馆 `liushaoqi` | — | — | — | 34.797422, 114.360331 · `B017A007A4` · 修订 6 | 采用景区主点「刘少奇逝世处」，穆家桥街 113 号。党史方志明确逝世处被辟为陈列馆，旧址地址北土街 10 号保留。排除依赫副食，不声称已核对入口门牌。 `raw/poi-liushaoqi-1.json`、`raw/poi-liushaoqi-2.json`、`raw/web-museum_public.txt` |
| 黄家老店（鼓楼食坊店） `place_huangjia_gulou_shifang` | — | — | — | 空（修订 3） | 历史游记地址为徐府街 73 号。高德同街「黄家灌汤小笼包子」B0FFK59HE7 无门牌，未获能同时关联同分店和门牌的证据，不导入。 `raw/web-huangjia_qunar.txt`、`raw/poi-place_huangjia_gulou_shifang-5.json` |
| 开封北站 `kf_north_station` | — | — | — | 34.839203, 114.261641 · `B017A0N31O` · 修订 4 | 高铁站主点「开封北站」，四大街附近，与东京大道、四大街片区一致，不用出入口或停车点。 `raw/poi-kf_north_station-1.json` |
| 开封站 `kf_station` | — | — | — | 34.771811, 114.354785 · `B017A00TFZ` · 修订 4 | 普铁站主点「开封站」，中山路南段，不用出站口、广场或停车点。 `raw/poi-kf_station-1.json`、`raw/poi-kf_station-2.json` |

## 副本验收

- 用 PostgreSQL 16 从指定 dump 恢复 `bianliang_d19`。恢复后先读出 54 条常规规则作为底表，演示库仅 SELECT。没有修改 `bianliang_dev`，没有向演示库发布。
- 三个 JSON 同一变更集，依次运行 `create_change_set` → `validate_change_set` → `publish`。已发布 `18ddfea8-5a72-4595-be8f-02f5a51049d3`，4 条地点更新、6 条常规规则新增、13 条来源新增，0 错误、0 警告，无警告明细。既有 54 条原规则保留。
- 读副本并回算三日窗口和七个坐标，结果见总表。四条地点更新只改变坐标、坐标系、POI ID、`planning_note` 及系统管理的修订号和更新时间，原地址等字段未改。
- 两日规划使用 11-26 陈列馆、11-27 大相国寺，均为必去，各停留 60 分钟。包公祠附近作为测试端点及自定义过夜位置。用真实 `AmapTransferProvider` 的坐标检查、20 分钟本地步行替身，不调用外部交通。发布前陈列馆往返两条边报 `coordinate_unavailable`，结果 `need_facts`。发布后陈列馆边缺口 `0`，`solve=feasible`，`review.confirmable=true`、复核问题 `[]`，两站均按指定日排入。测试请求未填成员细分，前后均另有非阻塞 `party_breakdown_needed`，不作票价核验。
- 重导相同整包时，19 条新增项报 `object_already_exists`，变更集留在 `draft`，试发布被 `409 change_set_not_validated` 拒绝。为单独覆盖坐标修订门禁，再只重导原 `place.json`，校验通过但试发布报 `409 revision_conflict`，四条 `base_revision` 分别落后 1。两次试导都回滚，未产生第二份发布或修订。
- 全量后端回归 `cd server && ../.venv/bin/python -m pytest -q -p no:cacheprovider`，**2286 passed, 1 warning in 210.56s**。唯一警告是 Starlette 测试客户端的 httpx 弃用提示。
- 144 份抓取结果均逐文件重算了 SHA-256，来源可用 `raw/manifest.json` 的 `source_id` 回指 `source.json`。另外用只读查询对比了演示库与副本，54 条既有规则字段全部相同，副本中只有一份已发布的 D19 变更集。

完整的 54 条核对、失败检索词及抓取失败明细见任务报告 `~/worktrees/kaifeng-tasks/D19.report.md`。本包只供应维护变更集，不导入旧系统，不包含媒体。

## 执行命令

以下是在空验收库上的首次恢复命令。当前 `bianliang_d19` 已保留，不要对现有副本再次恢复或重复发布。若需要重放，使用另一个空副本，并同步改连接地址与下面的数据库名断言。

```sh
/opt/homebrew/opt/postgresql@16/bin/createdb -h 127.0.0.1 -p 5433 -U bianliang bianliang_d19
/opt/homebrew/opt/postgresql@16/bin/pg_restore -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_d19 --no-owner ~/worktrees/kaifeng-tasks/baseline/archive/checkpoint-20261125/bianliang_demo.dump
cd ~/worktrees/kaifeng/D19/server
BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d19 PYTHONDONTWRITEBYTECODE=1 ../.venv/bin/python - <<'PY'
from collections import Counter
from datetime import date, time
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import text

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.db import SessionLocal
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.availability import opening_window
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.prepare import prepare
from bianliang.planning.review import review
from bianliang.providers.amap import AmapTransferProvider
from tests.planning_helpers import document, entries
from tests.test_multiday import overnight

directory = Path('../data/v2-patches/20261125-hours-coords')
days = [date(2026, 11, 26), date(2026, 12, 1), date(2026, 12, 20)]
hours_ids = ['pl_wb_vendor_000028', 'pl_wb_vendor_000031', 'place_heyuan_jinxiang',
             'place_xingjia_jinmingguangchang', 'lankaowenhua', 'qifeng', 'yuefeimiao', 'aisijia',
             'jiaoyulu', 'pl_wb_vendor_000004', 'pl_wb_vendor_000027', 'yunuo', 'yudian']
coordinate_ids = ['liushaoqi', 'yunuo', 'pl_wb_vendor_000004', 'pl_wb_vendor_000027',
                  'place_huangjia_gulou_shifang', 'kf_north_station', 'kf_station']
records = [item for path in sorted(directory.glob('*.json')) for item in parse_file(path.read_bytes(), path.stem)]
manifest = json.loads((directory / 'raw/manifest.json').read_text())['captures']
assert all(sha256((directory / 'raw' / row['path']).read_bytes()).hexdigest() == row['sha256'] for row in manifest)
print('manifest', len(manifest), Counter(row['outcome'] for row in manifest), flush=True)


class SyntheticRoutes:
    def route(self, origin, destination, mode, day, departure, **kwargs):
        if origin is None or destination is None:
            return SimpleNamespace(status='empty', snapshot_id=uuid4())
        return SimpleNamespace(status='ok', snapshot_id=uuid4(), data={'modes': {mode: {'minutes': 20, 'distance_m': 1200}}})


def route(session, rows):
    first = str(days[0])
    second = '2026-11-27'
    museum = 'place:liushaoqi'
    temple = 'place:pl_wb_000005'
    endpoint = {'place_id': 'pl_wb_000008', 'label': '包公祠附近', 'coordinate_system': 'unknown'}
    request = document(dates={'start_date': first, 'end_date': second}, start_point=endpoint, end_point=endpoint,
                       day_assignments={museum: first, temple: second},
                       visit_durations={museum: {'minutes': 60}, temple: {'minutes': 60}})
    selected = entries(session, [(museum, 'must'), (temple, 'must')])
    provider = AmapTransferProvider(SyntheticRoutes(), departure_time=time(9))
    snapshot = prepare(str(uuid4()), selected, request, ['play'], days[0], rows, provider,
                       lodging={'overnights': [overnight(days[0], place='pl_wb_000008')], 'commitments': []})
    gaps = [gap for gap in snapshot['gaps'] if gap['reason'] == 'coordinate_unavailable' and
            'liushaoqi' in gap.get('object_id', '')]
    result = solve(PlannerInput.model_validate(snapshot['planner_input'])) if snapshot['planner_input'] else None
    check = review(snapshot, result.schedule) if result and result.status == 'feasible' else None
    return {'museum_coordinate_gaps': len(gaps), 'museum_edges': [gap['object_id'] for gap in gaps],
            'other_gaps': [(gap['reason'], gap.get('object_id')) for gap in snapshot['gaps'] if gap not in gaps],
            'business_result': snapshot['business_result'], 'solve': result.status if result else None,
            'activities': [f'{row.date} {row.activity_id}' for row in result.schedule] if result else [],
            'confirmable': check['confirmable'] if check else False, 'review_issues': check['issues'] if check else []}


def availability(rows):
    facts = Facts(rows)
    return {place: [[{'basis': rule['basis'], 'window': opening_window(facts, rule, day)}
                     for rule in facts.opening(place, day)] for day in days] for place in hours_ids}


def changes(session, title):
    change = create_change_set(session, records, title=title, source_note='D19 公开资料参考，限定副本发布')
    validate_change_set(session, change.change_set_id)
    rows = changes_for(session, change.change_set_id)
    status = {severity: [(row.object_type, row.object_id, issue) for row in rows
                         for issue in row.validation[severity]] for severity in ('errors', 'warnings')}
    return change, status


with SessionLocal() as session:
    assert session.scalar(text('select current_database()')) == 'bianliang_d19'
    before = load_facts(session)
    assert len(before['regular_opening_rule']) == 54
    baseline = route(session, before)
    print('before', json.dumps(baseline, ensure_ascii=False), flush=True)
    print('baseline hours', json.dumps(availability(before), ensure_ascii=False), flush=True)
    assert baseline['museum_coordinate_gaps'] > 0, baseline

with SessionLocal.begin() as session:
    change, status = changes(session, 'D19 营业和坐标参考')
    print('validation', json.dumps(status, ensure_ascii=False), flush=True)
    assert not status['errors'], status
    published, _ = publish(session, change.change_set_id)
    print('published', published.status, published.change_set_id, Counter(kind for kind, _ in records), flush=True)

with SessionLocal() as session:
    after = load_facts(session)
    check_hours = availability(after)
    check_coords = {}
    for identity in coordinate_ids:
        row = after['place'][identity]
        check_coords[identity] = {field: row[field] for field in
                                  ('latitude', 'longitude', 'coordinate_system', 'external_poi_id', 'revision')}
    after_route = route(session, after)
    print('hours', json.dumps(check_hours, ensure_ascii=False), flush=True)
    print('coords', json.dumps(check_coords, ensure_ascii=False), flush=True)
    print('after', json.dumps(after_route, ensure_ascii=False), flush=True)
    assert after_route['museum_coordinate_gaps'] == 0 and after_route['confirmable'], after_route
    assert any('place:liushaoqi' in value for value in after_route['activities'])
    for _, payload in (record for record in records if record[0] == 'place'):
        identity = payload['place_id']
        old, new = before['place'][identity], after['place'][identity]
        assert new['revision'] == payload['base_revision'] + 1
        assert {field for field in old if old[field] != new[field]} == {
            'latitude', 'longitude', 'coordinate_system', 'external_poi_id', 'revision', 'updated_at', 'planning_note'}
        assert all(new[field] == payload[field] for field in ('latitude', 'longitude', 'coordinate_system', 'external_poi_id'))
    for _, payload in (record for record in records if record[0] == 'regular_opening_rule'):
        assert all(day[0]['window'] and day[0]['basis'] == 'regular' for day in check_hours[payload['place_id']])

with SessionLocal() as session:
    duplicate, status = changes(session, 'D19 重复导入验证（回滚）')
    counts = Counter(issue['code'] for _, _, issue in status['errors'])
    print('duplicate validation', duplicate.status, counts, 'warnings', status['warnings'], flush=True)
    assert counts == {'object_already_exists': sum(kind != 'place' for kind, _ in records)}
    try:
        publish(session, duplicate.change_set_id)
    except MaintenanceError as error:
        print('duplicate publication', error.status_code, error.body, flush=True)
        assert error.status_code == 409
    else:
        raise AssertionError('duplicate publication succeeded')
    session.rollback()
PY
```

坐标修订冲突检查在首次发布后运行，数据库连接和工作目录同上。此检查只打开事务，结果回滚。

```sh
BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d19 PYTHONDONTWRITEBYTECODE=1 ../.venv/bin/python - <<'PY'
from pathlib import Path
from sqlalchemy import text

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.db import SessionLocal

with SessionLocal() as session:
    assert session.scalar(text('select current_database()')) == 'bianliang_d19'
    path = Path('../data/v2-patches/20261125-hours-coords/place.json')
    change = create_change_set(session, parse_file(path.read_bytes(), 'place'),
                               title='D19 重复坐标修订检查（回滚）', source_note='仅检验修订冲突')
    validate_change_set(session, change.change_set_id)
    assert change.status == 'validated' and all(not row.validation['errors'] for row in changes_for(session, change.change_set_id))
    try:
        publish(session, change.change_set_id)
    except MaintenanceError as error:
        print('duplicate place publication', error.status_code, error.body)
        assert error.status_code == 409 and error.body['detail'] == 'revision_conflict'
        assert len(error.body['objects']) == 4
    else:
        raise AssertionError('duplicate coordinates published')
    session.rollback()
PY
```
