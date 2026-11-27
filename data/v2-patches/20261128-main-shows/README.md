# D27 首发主要演出资料包

目标窗口为 2026-11-28 至 2026-12-27（开封当地日期）。建议入选 15 个节目，名单待用户确认。11 个有官方节目表的开演时刻，但没有一条同时具备明确的适用星期和有效期，不能补成每天场次。

| 文件 | 用途 |
| --- | --- |
| [`regular_show_session.draft.json`](regular_show_session.draft.json) | 建议入选节目的舞台、表列时刻、时长、例外与票款说明。缺失字段保留空值，有两版的保留两版。**待 S35 合并后转成正式格式**，且须补齐适用规则，解决冲突后才可展开。 |
| [`source.json`](source.json) | 26 条符合现有导入格式的来源，保留 `unverified`。只在 `bianliang_d27` 验收。 |
| [`evidence.json`](evidence.json) | 入选和暂不入选理由、与库内 `schedule_text` 的对照、D26 的 14 条逐日票款与官方表对照。证据用 `source_id`、原档键和段落定位关联。 |
| [`raw/manifest.json`](raw/manifest.json) | 原始响应归档、采集时间、失败情况、解压正文和压缩文件的 SHA-256。复用原档注明 D24/D26 路径。 |

本轮没有新增可明确落到目标日期的停演、加场或普通成人票价，故没有 `show_session.json` 或 `price_rule.json`。日间购票权益仅按原来源及其适用范围保存。既有 D26 渠道场次与价格不复导，也不修改任何节目 `planning_status`。

## 复查命令

在仓库根目录执行以下命令。`check` 不连库，核验正文哈希、证据文本及 D26 的原始逐日响应。图片和 PDF 用原页位置人工核读，脚本核验原件哈希。`publish` 仅用于由 `bianliang_demo` 恢复、尚未发布 D27 的 `bianliang_d27`。当前保留的副本已发布，可直接用 `replay` 复验拒绝行为。

```sh
cd server
PYTHONPATH=. ../.venv/bin/python ../data/v2-patches/20261128-main-shows/verify.py check
PYTHONPATH=. ../.venv/bin/python ../data/v2-patches/20261128-main-shows/verify.py publish
PYTHONPATH=. ../.venv/bin/python ../data/v2-patches/20261128-main-shows/verify.py replay
```
