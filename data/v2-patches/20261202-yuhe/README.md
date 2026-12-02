# 大宋御河与码头位置（2026-12-02，用户同意补资料）

- 新增景区 `pl_yh_dasong_yuhe`「大宋御河」（别名含 御河码头 / 汴河游船 / 各码头名），5 个码头作为入口：清园、七盛角、西司、包公祠、960。坐标取高德地点搜索（GCJ-02，POI 编号见 source.json）。
- 开放时间、票价：本地宝（2023、2024）、去哪儿、开封日报（2023 水上巴士）说法互相矛盾，**不建营业规则和价格规则**，只把各来源原话写进 `business_hours_text` / `price_band_text`，排程时按“营业时间未知”处理。
- 发布：在 `server/` 下 `PYTHONPATH=. ../.venv/bin/python ../data/v2-patches/20261202-yuhe/publish.py <库名> [--dry-run]`。第二步给自动生成的目录项补分类 `scenic` 与简介。
- 演示库发布前备份：`.runtime/backups/bianliang_demo-before-yuhe-20261202.dump`。先在副本 `bianliang_yh` 验证（已删除）。
