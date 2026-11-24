# D11 景区卡片补资料

12 处均补了卡片简介、地点介绍和图片。按简介、介绍、地址、常规时段、明确票务和图片六项统计，张庄补齐，其余 11 处部分补齐。爱思嘉补到 X013 路口地址、两张主题馆图片，以及开放时间和票价的参考文字，目录项已在 `bianliang_d11` 恢复为 `published`。

## 改动范围

| 地点 | 地址处理 | 开放时间 | 票务 | 图片 | 营业状态 |
| --- | --- | --- | --- | ---: | --- |
| 爱思嘉·农业嘉年华 | 开港大道与 X013 路口东南 920 米路南 | 08:30、09:00 两种开门口径 | 成人 60 元及平台起价保留原文 | 2 | 现有状态 |
| 皇宋大观 | 晋安路 26 号 | 园区通行与平台参观时段分列 | 缺统一散客票价 | 1 | 现有状态 |
| 焦裕禄纪念园 | 裕禄大道，暂省略有冲突的门牌 | 17:00 与 17:30 两种冬季闭门口径 | 新增纪念园免票参考 | 1 | 现有状态 |
| 兰考县文化交流中心 | 文体路与焦桐路交叉口西北处 | 两版区间及内设展览馆原文 | 新增交流中心免票参考 | 1 | 现有状态 |
| 刘少奇在开封陈列馆 | 北土街 10 号 | 管理处旧公告与平台原文并列 | 补免票原文，已有免票记录 | 2 | 现有状态 |
| 书店街夜市 | 鼓楼北侧书店街 | 街道全天通行和摊位时间分列 | 缺统一入场票务资料 | 1 | 现有状态 |
| 启封故园 | 朱仙镇运粮河西岸 | 三种时段及末入时间分列 | 新增 30 元优待票观察记录，成人多种报价保留原文 | 2 | 现有状态 |
| 余店乡村旅游度假区 | 仙人庄街道余店村 | 缺统一现行时段 | 缺现行票价 | 1 | `unknown` |
| 岳飞庙 | 朱仙镇岳庙大街 | 08:00、08:30 两种开门口径 | 30 元历史报价保留原文 | 2 | 现有状态 |
| 雨诺生态园 | 通许县孙营乡北孙营村 | 缺可靠现行时段 | 缺可靠现行票价 | 1 | `unknown` |
| 禹王台景区 | 繁塔东一街 38 号 | 运营公告和平台时段分列 | 补免票原文，已有免票记录 | 2 | 现有状态 |
| 张庄 | 兰考县东坝头镇张庄村 | 新增冬季 08:30–17:00 参考规则 | 新增梦里张庄免票参考 | 2 | 现有状态 |

张庄冬季规则从 2026-11-25 到 2026-12-31，适用对象为县政府介绍中的梦里张庄景区。免票有来源，是否需要领取免费入场凭证仍未知。四组新票务均为公开来源参考，启封故园优待票价格只记录 11 月 24 日的商品页观察。两处经营状态存疑。余店有探访者记录的部分设施停运、商铺上锁；雨诺的暂停营业标签来自地址分类也有出入的第三方 POI 页。两处均等待管理方发布明确状态。

50 条来源的字段摘录见 `source.json`，原始响应及 SHA-256 见 `raw/manifest.json`。两份 10 月档案沿用原采集日。图片为 18 个校内课程演示候选，编号 `media_000109` 至 `media_000126`。清单为每张图保存首检和发布后复测的请求结果。12 个地点原有坐标、POI 编号和规划状态经 SQL 核对一致。

## 在副本执行

以下命令针对从指定备份新恢复、尚未导入 D11 的副本。从仓库根目录运行。

```sh
PG16=/opt/homebrew/opt/postgresql@16/bin
"$PG16/createdb" -h 127.0.0.1 -p 5433 -U bianliang bianliang_d11
"$PG16/pg_restore" -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_d11 --no-owner \
  .runtime/backups/bianliang_demo-20261124-pre-aisijia.dump
.venv/bin/python data/v2-patches/20261124-withdraw-aisijia-card/withdraw.py \
  postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d11

cd server
BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d11 \
  PYTHONDONTWRITEBYTECODE=1 ../.venv/bin/python - <<'PY'
from collections import Counter
from pathlib import Path

from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.db import SessionLocal

directory = Path('../data/v2-patches/20261125-place-cards')
records = [record for path in sorted(directory.glob('*.json'))
           for record in parse_file(path.read_bytes(), path.stem)]
with SessionLocal.begin() as session:
    change_set = create_change_set(session, records, title='D11 景区卡片补资料',
                                   source_note='2026-11-24 公开资料摘录及图片候选')
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    for level in ('errors', 'warnings'):
        issues = [(row.object_type, row.object_id, issue)
                  for row in changes for issue in row.validation[level]]
        print(level, issues)
        if level == 'errors' and issues:
            raise SystemExit(1)
    published, _ = publish(session, change_set.change_set_id)
    print(published.status, published.change_set_id, Counter(kind for kind, _ in records))
PY
```

## 副本验收

- 恢复备份后用原撤卡脚本发布 `1cf070d9-dd89-4cbb-8786-72e43371fbe2`。随后比对演示库与副本的 12 处地点和卡片记录，业务字段及版本一致。
- 变更集 `82b8c1c6-dd48-42ad-9521-59551fb2c3e0` 发布成功。87 条记录，校验 0 错误、0 警告。
- 发布后 SELECT 核对全部 12 条简介、介绍、媒体数量及来源关联，并核对 1 条新常规规则、4 个票种、4 条价格、4 条覆盖关系。爱思嘉目录版本 2 → 3，已发布地点卡总数 27 → 28。
- 对 18 张图重新 GET，最终 HTTP 状态均为 200，媒体类型均为 `image/*`，其中两张陈列馆图片由 HTTP 跳转至 HTTPS。
- 原包重导时，63 个创建对象在校验阶段报 `object_already_exists`。单独重放原包 24 个更新对象，发布报 `409 revision_conflict`，涉及全部 24 个对象。两次重放事务均回滚。副本留供验收，演示库操作为只读查询。
- 复核张庄免票原文后，最终包将 `ticket_required` 留空。副本通过维护变更集 `9b48a336-deb9-446f-80d3-aa011d926dd6` 校对该字段，校验 0 错误、0 警告，规则版本 1 → 2。
