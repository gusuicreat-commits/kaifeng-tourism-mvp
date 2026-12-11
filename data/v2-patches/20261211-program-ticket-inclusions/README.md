# 首批演出门票归属 · 2026-12-11

12 条关系、5 条新来源。只登记是否随票包含，不新增票价、场次、预约名额或覆盖关系。所有时间均为上海时间。原页和辅助核验材料均在 [raw/manifest.json](raw/manifest.json) 登记 URL、抓取时刻和 SHA-256。

| 节目 | 结论和票种 | 本包采信期 | 核验依据 |
| --- | --- | --- | --- |
| 王员外招婿、岳飞枪挑小梁王、大宋·东京保卫战 | 随有效入园票含，`ticket_product_id=null` | 12-11 至 12-24（14 天滚动） | 官网 `softid=3777` 对《东京梦华》演出票逐项点名免费，`4245`、现行节目单与三日票购票条款交叉核验。12-11 库内生效的两类入园产品是实名三日票与包含入园的当日《东京梦华》演出票；按 `DATA_PLAN.md §10` 14 天滚动口径暂定至 12-24。 |
| 五鼠闹东京、大宋·杨门女将、梁山好汉劫囚车 | 随 `tkt_d8_qms_day` 含 | 12-11 至 12-24（14 天滚动） | 官网 `4245` 将常规好戏列为免费，12-11 节目单逐项核对，12-11 核对的三日票产品费用排除《东京梦华》本身。杨门女将在其主舞台的 11:50、14:30 演出，早于 17:30 清场。未见这三项各自随其他票种的明文，不泛化；按 14 天滚动口径暂定至 12-24。 |
| 岳飞·郾城大捷、打铁花之盛世大宋 | 随 `tkt_d8_qms_day` 含 | 12-11 至 12-24（14 天滚动） | 官网 `4245` 列作免费好戏，`4246` 确认郾城大捷属晚间节目；12-11 节目单仅列 20:40 校场、21:20 九龙桥西南水面。三日票须知明示 17:30 后仅《东京梦华》演出区域清场，其余区域可玩至 22:00。未外推到其他夜游票或套票；按 14 天滚动口径暂定至 12-24。 |
| 大宋·东京梦华 | `tkt_d8_qms_day` 不含，另购 | 自 12-11 起，原文未标截止 | 去哪儿游览三日票费用不包含项和使用说明均明确排除，官网另售演出票并赠入园。库中该日演出票覆盖对应场次和入园，未修改。 |
| 万岁山打铁花、三打祝家庄 | 随 `tkt_f16_wss_pass` 含，入园后免费实名预约 | 自 12-11 起，原文未标截止 | 腾讯转载视频页只从标题确认“热门演出”免费实名预约，节目名称另由景区官方城寨沙场预约指南点名，现行官网须知限定持实名制门票才可预约。未套用于纸票、免票，不保证有名额。 |
| 微梦大梁门 | `tkt_f16_wss_pass` 不含，现场另购 | 12-11 至 12-31 23:59:59 | 万岁山官网确认通票附赠开封城墙入园，去哪儿城墙须知明确联票不含观影，原提示有效期 2026-06-08 至 2026-12-31。维护期不做回填。库内节目仍为 candidate，本包不改其规划状态。 |

清园常规演出的八条按 `docs/DATA_PLAN.md §10` 官方无截止节目表“取页日起 14 天、每周复查”口径定为 12-11 至 12-24，不承诺永久有效，随下周保鲜一起复查。无截止的三条只代表复核时仍公示且未给截止日，不保证永久有效。QMS 现行去哪儿商品列表另列《东京梦华》及其组合、宋宴、茶会、XR 等，未把单独挂牌的体验或球幕、五个游乐项目、未经核实的小演出写入本包。节目单关于临时调整和停演以当日广播为准。

继续留 `unknown` 并不入包：万岁山《城北枪声》没有足够的实名免费预约或无需预约明文，三项核查不代表全库节目；开封府旧票 11-26 已到期且缺日夜分票明文；龙亭、铁塔、小宋城《千回大宋》、无挂靠景区节目未核实。历史重复项 `program_qm_088` 在本机原库已撤回，不重复处理。

## 验收与发布

目标库必须已迁移到 `0031_program_ticket_inclusions` 或更新版本，发布脚本不迁移数据库。本机原库当前是 `0029_traveler_notes`，直接干跑在前置检查退出，没有写入。使用其临时副本迁移后干跑、发布、验收，完成后删除副本。公网本轮未连接，线上来源 ID 和修订冲突由部署目标干跑检查。三条通用记录在库存在多种入园票时可能产生覆盖范围提示，见上表限定的证据日期。

```sh
# 本机（仓库根目录，先确保目标已迁移且干跑成功）
p=../data/v2-patches/20261211-program-ticket-inclusions
(cd server && ../.venv/bin/python "$p/publish.py" bianliang_demo)
mkdir -p .runtime/backups && f=.runtime/backups/bianliang_demo-pre-pti-$(date +%Y%m%d-%H%M%S).dump &&
  pg_dump -Fc -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_demo -f "$f" && echo 备份 $f &&
  (cd server && ../.venv/bin/python "$p/publish.py" bianliang_demo && ../.venv/bin/python "$p/publish.py" bianliang_demo --apply)
(cd server && ../.venv/bin/python "$p/verify.py" bianliang_demo)

# 公网（独立备份、校验及发布，使用服务端自己的 BL_DATABASE_URL）
rsync -a data/v2-patches/20261211-program-ticket-inclusions/ bianliang-server:/tmp/pti-20261211/
ssh bianliang-server 'f=/var/backups/bianliang/before-pti-$(date +%Y%m%d-%H%M%S).dump && sudo -u bianliang pg_dump -Fc -d bianliang -f "$f" && echo 备份 $f &&
  sudo -u bianliang bash -c "set -a; . /etc/bianliang/server.env; cd /srv/bianliang/current/server && /srv/bianliang/venv/bin/python /tmp/pti-20261211/publish.py \"\$BL_DATABASE_URL\" && exec /srv/bianliang/venv/bin/python /tmp/pti-20261211/publish.py \"\$BL_DATABASE_URL\" --apply"'
ssh bianliang-server 'sudo -u bianliang bash -c "set -a; . /etc/bianliang/server.env; cd /srv/bianliang/current/server && exec /srv/bianliang/venv/bin/python /tmp/pti-20261211/verify.py \"\$BL_DATABASE_URL\""'
```

`verify.py` 用目标库验证落库记录、来源、归档哈希、目录 HTTP 路由和真实费用试算逻辑，不会发布或修改数据。微梦大梁门现场另购，当前库未录该项价格，所以试算应为待确认而不是 0 元。
