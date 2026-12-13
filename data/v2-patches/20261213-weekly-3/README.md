# D36 · 每周保鲜与开封府夜游暂停（2026-12-13）

## 本轮取证和变更

- `source.json` 新增 4 条来源。清明上河园演艺部 12-13 版、开封府首页及 12-12 公告和原图、去哪儿产品 2085865884 均已归档。原文、抓取时刻和 SHA-256 见 `raw/manifest.json`，压缩文件按归档字节计算。旧入口 service.php 实测 HTTP 300，响应归档省略 Cookie。复查结果见 `route_attempts.json`。
- `regular_show_session.json` 更新 19 条，新增 2 条历史记录。清园 8 剧 14 场、开封府铡美案和铡赵王各 1 场、《闸口盘车案》剧场版 11:00 和 14:30 均沿用原编号，按取页日起含首尾 14 天续至 **2026-12-26**。首页仍列 17:30 场，与冬季闭园时间冲突，自 12-13 暂缓安排。11-27 至 12-12 的三场保留原时间及 D35 来源，前两场历史编号改用 regshow_d36_past_zkpc_*。
- `program_ticket_inclusion.json` 更新清园 8 条至 12-26 23:59:59（东八区）。三日票费用排除项仅列《大宋·东京梦华》，17:30 后其演出区域清场，其他区域可游览至 22:00。保留历史证据和原票种范围，5 条限三日票，3 条原通用归属触发多票种提示。未新增其他景区归属。
- `regular_opening_rule.json` 更新夜场旧规则至 12-13，新增 12-14 至 12-31 第 2 段暂停规则。开封府公告确认《南衙千秋月》因设备升级暂停，已预订夜游演出期票可按原渠道退票。12-31 是本轮规则边界，恢复时间另行通知。日场仍为 07:30–17:30。
- 待补带日期的万岁山官方节目单截图（三打祝家庄、打铁花、城北枪声，H5 入口响应未提供排期）、《大宋·东京梦华》逐日排期、开封府 17:30 场入场说明及夜游恢复公告。下一轮保鲜窗口为 **2026-12-20 至 2026-12-26**。

## 副本验收和发布命令

临时副本干跑与发布均为 35 条、0 错误、3 条通用票提示，缺口重检 2 项、解除 0 项。只读验收核对归档、来源、历史三场及 12-13 至 12-26 逐日场次、门票和分段开放。以下为后续正式发布步骤，本轮只试发副本。先确认目标库已迁移至 0031 或更高版本。命令从仓库根目录执行，备份失败即停止。

### 本机演示库

```sh
p=../data/v2-patches/20261213-weekly-3 &&
  (cd server && ../.venv/bin/python "$p/publish.py" bianliang_demo) &&
  mkdir -p .runtime/backups && f=.runtime/backups/bianliang_demo-pre-d36-$(date +%Y%m%d-%H%M%S).dump &&
  pg_dump -Fc -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_demo -f $f && echo 备份 $f &&
  (cd server && ../.venv/bin/python "$p/publish.py" bianliang_demo --apply && ../.venv/bin/python "$p/verify.py" bianliang_demo)
```

### 公网服务器

```sh
rsync -a data/v2-patches/20261213-weekly-3/ bianliang-server:/tmp/d36/ &&
ssh bianliang-server 'sudo -u bianliang bash -ec "set -a; . /etc/bianliang/server.env; cd /srv/bianliang/current/server && /srv/bianliang/venv/bin/python /tmp/d36/publish.py \"\$BL_DATABASE_URL\"" &&
  f=/var/backups/bianliang/before-d36-$(date +%Y%m%d-%H%M%S).dump &&
  sudo -u bianliang pg_dump -Fc -d bianliang -f $f && echo 备份 $f &&
  sudo -u bianliang bash -ec "set -a; . /etc/bianliang/server.env; cd /srv/bianliang/current/server && /srv/bianliang/venv/bin/python /tmp/d36/publish.py \"\$BL_DATABASE_URL\" --apply && /srv/bianliang/venv/bin/python /tmp/d36/verify.py \"\$BL_DATABASE_URL\""'
```
