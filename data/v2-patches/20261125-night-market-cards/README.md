# D13 夜市与汴梁小宋城卡片补图

鼓楼夜市、老河大夜市、西司夜市、汴梁小宋城各补 2 张图。`catalog_item.json` 按演示库当前版本 `1` 更新 4 张已发布卡片的 `media`，并用 `source_ids` 挂接 3 条来源。图片编号为 `media_000201` 至 `media_000208`。

| 目录项 | 地点 | 图片内容 | 发布来源 |
| --- | --- | --- | --- |
| `place:pl_wb_000013` | 鼓楼夜市 | 鼓楼与摊位全景、城楼下用餐区 | 河南省文化和旅游厅、顺河回族区人民政府网站 |
| `place:pl_wb_000014` | 老河大夜市 | 明伦校区西门外的摊位、带地名字幕的夜市俯瞰 | 顺河回族区人民政府网站 |
| `place:pl_wb_000015` | 西司夜市 | 带地名字幕的街巷夜景、摊位沿街照 | 顺河回族区人民政府网站 |
| `place:pl_wb_000016` | 汴梁小宋城 | 室内仿宋街巷与水道、主入口夜景 | 河南省文化和旅游厅、大河网 |

老河大夜市和老河大西门夜市沿用同一个目录项。省文旅厅和顺河区政府两篇网页均标注来源为开封市文化广电和旅游局。汴梁小宋城入口图发表于 2019 年，街巷图发表于 2023 年。大河网报道的旧标识调整属于商标使用变化，现有目录使用全称。`media.notes` 记录画面正脸、水印或地点字幕。图片均为校内课程演示候选，标记 `public_view_only`、`restricted` 和 `candidate`。

`source.json` 的 `locator` 从图片编号指向原网页、对应小节或图注和图片 URL。`raw/manifest.json` 记录原始 HTML、检索响应、网页读取证据和失败响应的 SHA-256，并记录每个图片 URL 的首检和发布后复测。`path` 用原站直链。

## 在副本执行

从仓库根目录新建并恢复副本。已验收的 `bianliang_d13` 已保留，复现时使用一个新库名，并同步替换以下命令中的库名。

```sh
PG16=/opt/homebrew/opt/postgresql@16/bin
"$PG16/createdb" -h 127.0.0.1 -p 5433 -U bianliang bianliang_d13
"$PG16/pg_restore" -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_d13 --no-owner --exit-on-error \
  .runtime/backups/bianliang_demo-20261124-pre-d11.dump
```

使用 [D11 README 的 Python 导入段](../20261125-place-cards/README.md#在副本执行)将 D11 发布到该副本，设置 `BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d13`。恢复点已包含 D11 前的撤卡操作。随后在仓库根目录运行：

```sh
cd server
BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d13 \
  PYTHONDONTWRITEBYTECODE=1 ../.venv/bin/python - <<'PY'
from collections import Counter
from pathlib import Path

from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.db import SessionLocal

directory = Path('../data/v2-patches/20261125-night-market-cards')
records = [record for path in sorted(directory.glob('*.json'))
           for record in parse_file(path.read_bytes(), path.stem)]
with SessionLocal.begin() as session:
    change_set = create_change_set(session, records, title='D13 四处景区卡片补图',
                                   source_note='公开网页原始配图及校内演示用途标记')
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    issues = {level: [(row.object_type, row.object_id, issue)
                      for row in changes for issue in row.validation[level]]
              for level in ('errors', 'warnings')}
    print(issues)
    if issues['errors']:
        raise SystemExit(1)
    published, events = publish(session, change_set.change_set_id)
    print(published.status, published.change_set_id, Counter(event['object_type'] for event in events))
PY
```

## 副本结果

- D11 先在副本发布，变更集 `3b3b633a-828c-4c01-a56a-05ae6bd7ae95`，87 条记录，0 错误、0 警告。对比 D11 在副本与演示库发布时的 87 条对象修订快照，排除创建及更新时间后均一致。四处目标卡片及其地点记录在 D13 发布前也与演示库逐字段一致。
- D13 变更集 `3effb9ea-51aa-4f9e-a566-0212c9b20c5e` 发布成功，0 错误、0 警告。四张卡片仍为 `published`，版本从 `1` 升到 `2`，各有 2 张图。比对前后快照，目录业务字段只有 `media` 变化，地点行完整一致，6 条来源关联已发布。
- 逐一 GET 副本中存储的 8 个 `media.path`，全部为 HTTP `200`，`Content-Type` 均为 `image/jpeg` 或 `image/png`，两次请求的图片 SHA-256 一致。
- 整包重导在校验阶段因 3 条来源已存在而被拒。只重放 4 条卡片更新，发布返回 `409 revision_conflict`，四条均为 `base_revision=1`、当前 `revision=2`。两次重放都回滚。
- `bianliang_d13` 已保留。`bianliang_demo` 只执行 SELECT，四张目标卡片仍为版本 `1`、媒体为空。
