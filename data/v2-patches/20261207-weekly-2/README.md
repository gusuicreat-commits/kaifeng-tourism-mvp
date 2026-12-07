# D35 · 每周保鲜（2026-12-07 取证）

## 本周结果

- `regular_show_session.json`：19 条更新、11 条新增（清明上河园 8 剧、开封府 3 剧），续至 2026-12-20（取页日起含首尾 14 天）。
- 清明上河园官网 2026-12-07 换版，6 条开演时间改动：东京保卫战 17:00→16:40，小梁王 15:50→15:30，王员外招婿 15:20→17:15，杨门女将 14:50→14:30，郾城大捷 21:00→20:40，打铁花之盛世大宋 20:40→21:20。涉及的 6 个节目整张换版：改时间的旧记录保留原时刻和来源、有效期截到 12-06，另建 12-07 起的新记录（6 条）；时刻没变的场次沿用原编号续到新版（5 条，已确认的行程不会误报改期），另建 `regshow_d35_past_*` 保存 12-06 及以前（5 条）。过去日期查到的仍是当时的时刻和来源（检查：`server/tests/test_data_patch_guard.py`、维护校验 `session_slot_reissued`）。
- 其余 5 剧时刻未变，原记录续期并换本轮来源。同一节目同一天的场次须出自同一版时间表，否则校验按来源冲突拒绝。
- 开封府首页节目单与 11-27 取页内容一致，按既定规则续期。
- 万岁山三打祝家庄、打铁花、城北枪声：原节目单页面已不存在，改版后的站内未找到节目单，**未续期**，现有记录 2026-12-10 到期。有景区节目单截图（带日期）即可按常规场次流程补。
- 《大宋·东京梦华》：现有逐日场次到 12-13，另有 12-27。渠道页对 12-14 之后的选日显示“非当日可售”，不新增、不据此判停演。官网仍写以景区公示为准。
- `source.json`：2 条。原文与哈希见 `raw/manifest.json`；渠道复查结果见 `route_attempts.json`。

## 验收与发布

先在演示库副本发布（0 错误、0 提示），`verify.py` 32 条与当前值一致。主要演出有场次的数量，续期前 12-11 为 1/15、12-14 起 0/15，续期后 12-11 为 12/15、12-14 至 12-20 为 11/15；11-27 至 12-06 各天的开演时刻与续期前相同；12-07 至 12-10 时间没变的场次编号不变。代价：沿用原编号的 5 个场次在 12-06 及以前换成 `regshow_d35_past_*`，只影响日期已经过去的行程。

本机演示库和公网服务器是两份库，都要发布。`deploy/deploy.sh` 不上传资料包。默认只校验，写入须带 `--apply`；发布前先备份。

```sh
# 本机演示库（在仓库根目录；任一步失败就停，不会没有备份就写入）
mkdir -p .runtime/backups && f=.runtime/backups/bianliang_demo-pre-d35-$(date +%Y%m%d-%H%M%S).dump &&
  pg_dump -Fc -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_demo -f $f && echo 备份 $f &&
  (cd server && ../.venv/bin/python ../data/v2-patches/20261207-weekly-2/publish.py bianliang_demo --apply)

# 公网服务器：上传资料包，用服务器自己的 BL_DATABASE_URL
rsync -a data/v2-patches/20261207-weekly-2/ bianliang-server:/tmp/d35/
ssh bianliang-server 'f=/var/backups/bianliang/before-d35-$(date +%Y%m%d-%H%M%S).dump && sudo -u bianliang pg_dump -Fc -d bianliang -f $f && echo 备份 $f &&
  sudo -u bianliang bash -c "set -a; . /etc/bianliang/server.env; cd /srv/bianliang/current/server && exec /srv/bianliang/venv/bin/python /tmp/d35/publish.py \"\$BL_DATABASE_URL\" --apply"'
```

备份文件名带时间，重跑命令不会盖掉旧备份；要回滚时用本次最早的那一份。

发布后在网站上选 12-14 打开清明上河园，核对节目有场次且时间为新版。下一轮保鲜须在 **12-14 至 12-20** 之间完成。
