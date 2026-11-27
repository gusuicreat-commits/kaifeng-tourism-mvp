# D26 剩余资料复查包

此目录只补规划参考，未核验的资料保持 `unverified`。只在 `bianliang_d26` 副本验收，未发布到演示库。入口、营业、供货或价格缺失时不填猜测值。

- `source.json`、`price_rule.json`、`show_session.json`、`ticket_product.json`、`ticket_coverage.json` 分别是维护接口的对象文件。演出票价只关联渠道明示的指定日期与座区，赠票权益与普通入园票分开。
- `raw/manifest.json` 索引原响应、采集时间、请求或来源 URL、正文与压缩归档的 SHA-256。搜索响应只用于定位来源。`prior_archive` 表示重新引用历史原档，采集时间不改写。
- `evidence.json` 给出每条事实的原文定位、各日票款与冲突取舍。渠道的指定日期票款和官网不带具体日期的资料不是同一种证据。
- `verify.py` 读取归档与维护包，用生产维护函数和规划函数验收。`publish` 只在首次发布使用，`inspect` 只读，`replay` 复导并回滚。脚本固定使用 `bianliang_d26`。

在仓库的 `server/` 运行：

```sh
PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1 ../.venv/bin/python ../data/v2-patches/20261127-gaps-round2/verify.py inspect
```
