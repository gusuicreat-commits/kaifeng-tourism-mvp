# 新后端（S1–S13）

日常开发从仓库根目录运行 `./start.sh`，在 macOS 上一起启动 API、规划 worker 和前端。后端依赖清单为 `server/requirements.txt`，使用 Python 3.13。以下独立维护命令从仓库根目录进入 `server/` 后执行。

```sh
cd server

# 本地 PostgreSQL 16（已初始化，端口 5433）
/opt/homebrew/opt/postgresql@16/bin/pg_ctl -D ../.runtime/pgdata -l ../.runtime/pg.log -o "-p 5433 -k ../.runtime/pgsock -c listen_addresses=127.0.0.1" start
# 停止数据库
/opt/homebrew/opt/postgresql@16/bin/pg_ctl -D ../.runtime/pgdata stop

# 默认连接 bianliang_dev；其他库通过 BL_DATABASE_URL 指定
../.venv/bin/python -m alembic upgrade head

# 默认只读检查旧库与媒体索引，不连接目标数据库
../.venv/bin/python -m bianliang.content.legacy_import
# 明确写入目标库：单事务、按主键重复导入
../.venv/bin/python -m bianliang.content.legacy_import --sqlite ../data/tourism.sqlite3 --frontend-data ../data/legacy-import --apply --report /tmp/bianliang-import.json

BL_AUTH_ENV=development ../.venv/bin/python -m uvicorn bianliang.main:app --port 8027
../.venv/bin/python -m pytest -q -p no:cacheprovider
```

接口为 `GET /api/v2/health`、`GET /api/v2/catalog?type=place&q=&limit=50&offset=0` 和 `GET /api/v2/catalog/place:<place_id>?date=YYYY-MM-DD`。节目、菜品、门店分别使用 `program:`、`food:`、`vendor:`。目录详情在顶层返回对象字段及 `status`、`sources`；日期默认上海当天，时间使用 `+08:00`。未发布目录项不开放浏览。
美食依次展示多店覆盖热区、多店未覆盖热区、单店在热区、单店未覆盖热区、无店供应的菜品。同档先按 `content/popularity.py` 美食名单顺序，名单外靠后，再按热区门店数、总门店数降序，最后按 `sort_order`、`item_id` 升序。仅统计已发布供应关系对应的已发布门店，按门店去重。热区指清明上河园—龙亭—万岁山、鼓楼—开封府、铁塔三个中心点各 1500 米内的范围，仅以已发布地点的 GCJ-02 坐标判断，缺少有效定位仍计入总数。

全部列表中，名单景点与第一档名单美食按各自名次交错置顶，同名次景点在前。其后依次为其余景点、其余美食、节目、门店。暂无评分和客流数据，不显示热度数字。

目录列表、节目与门店详情及菜品供应关系中的 `place` 引用含 `longitude`、`latitude`、`coordinate_system` 和 `address`。缺失的经纬度和地址为 `null`。门店详情地图直接使用此引用，关联地点无需单独发布 `place:` 目录项。

`GET /api/v2/catalog/{item_id}/stages` 按舞台列出该地点及其下级地点有场次记录的已发布节目。`seen_on` 取该舞台与节目的逐日场次业务日期、常规场次上海观察日期中的较晚日期，同日取逐日场次。只有缺少观察时间的常规场次时，`seen_on` 为 `null`。`basis` 用 `dated` 或 `regular` 标出记录类型。

测试自动创建随机后缀的 `bianliang_test_*` 临时 PostgreSQL 库，通过迁移建表，逐测试回滚，结束删除临时库。完整测试包括 `realdata`；只有本地旧库不存在时才跳过该项。测试不修改 `bianliang_dev`、旧 SQLite 或媒体文件。

## 验收

从仓库根目录执行：

```sh
cd server
# 全部测试（含 acceptance），并显示最慢的 10 项
../.venv/bin/python -m pytest -q -p no:cacheprovider --durations=10
# 只跑故障、并发与场景清单校验
../.venv/bin/python -m pytest -q -p no:cacheprovider tests/acceptance
```

草案 §10 的逐行对照位于 [tests/acceptance/scenarios.md](tests/acceptance/scenarios.md)，引用既有专项测试及新增验收测试。当前草案实际有 **54 行**（任务说明写作 52 行）；清单测试按原文、顺序和 pytest 实际收集到的函数逐项校验，不省略末尾的资料发布与继续生成场景。`partial` 的未覆盖范围和原因写在对应行。

验收只连接本机 PostgreSQL 临时库，从空库执行 Alembic 迁移；子进程退出、连接释放后删除临时库。进程测试启动真实 uvicorn 与 worker，发送 SIGKILL 后检查恢复、租约接手和幂等回执。业务资料、交通与模型使用测试替身；外部故障使用 `httpx.MockTransport`，飞猪通过 CLI runner 替身传递上游故障。测试不调用真实模型或外部服务，模型理解质量另由 Claude 用真实模型留出验证。

导入保留原始资料快照、历史修订、核验状态、未知值和缺失引用；跳过的资料也保留快照。普通营业文字和排期不展开成日期事实。媒体只保存能确定对应关系的索引，不检查文件是否存在；旧前端展示绑定优先于同地点的提供方 POI 绑定，其余未挂接绑定列入报告。门店名称取关联地点名称，缺少名称时仅用原始 ID 显示。旧示意路网标为 `is_simulated=true`、`is_demo=true`、`candidate/unverified`，模拟客流不导入。

门店餐段在导入时将早餐、午餐、晚餐、夜宵分别规范为 `breakfast`、`lunch`、`dinner`、`late_night`；已有英文枚举保持原值。未知标签原样保存在 `meal_periods_raw`，导入报告的 `unmapped_meal_periods` 按原值统计出现次数，不推断对应餐次。条件授权仍只接受前三餐。已有导入库需先执行迁移 `0007_vendor_meal_periods`，再重新导入旧资料以更新餐段；迁移本身只新增列。

媒体先按原编号匹配，再尝试 `pl_` → `pl_wb_`、`hl_` → `hl_wb_`。地点媒体归到本地点或最近的目录上级，后者保留 `attached_via=parent_place` 和原始模板编号 `original_target`；看点媒体存入 `place_highlights.media`，在景区详情的 `highlights[].media` 返回。媒体和列表封面完整保留版权、发布、核验状态、用途限制及来源等字段；按整数 `order`（空值在后）、`media_id` 排序。未挂接索引逐条报告 `unmatched_target` 或 `missing_path`。

`possible_duplicates` 按类型、规范化标题、事实记录中的 `place_id` 分组，每组列出 `item_id` 和各自的 `source_ids`；只报告，不合并或删除。标题去首尾空白、将全角 ASCII 和空格转为半角、去掉《》；另将同类型标题去掉全角/半角括号及其中内容后相同的条目列为疑似。地点缺失不推断为已知地点，不从菜品供应关系推断所属地点。导入报告与维护查询共用分组规则；命令行打印总组数及各类型组数。

## 旅行工作区（S2）

AC1 通过服务端 Cookie 识别账号与试排游客。公共目录无需身份。首次使用私人入口可领取游客 Cookie，登录后本机试排旅行、对话和关联任务在同一事务内转入账号。不存在的旅行与其他归属的旅行统一返回 `404 {"detail":"trip_not_found"}`。

### 账号与会话（AC1）

- `POST /api/v2/auth/register` 接收 `email`、`password`、`agreed:true` 和 `agreement_version`。`resend-verification` 与 `forgot-password` 接收 `email`。三个入口均返回 202 `{"status":"accepted"}`，邮箱匹配结果和发信故障都不改变此响应。
- 前端从邮件页面 `/auth/verify-email#token=…` 或 `/auth/reset-password#token=…` 读取片段，再 POST 到同名 `/api/v2/auth/…` 接口。验证提交 `token`，重设提交 `token` 和 `new_password`，成功均返回 204。验证链接 24 小时有效，重设链接 30 分钟有效。同用途重发后使用新链接。
- `POST /api/v2/auth/login` 接收 `email`、`password`，验证成功返回 `{account_id,email}`。`GET /api/v2/auth/me` 返回同一结构或 `null`。`POST /api/v2/auth/logout` 本机退出。`change-password` 接收 `current_password`、`new_password`，保留本机会话。两者成功均返回 204，客户端应直接处理空响应。邮件重设使所有会话失效。
- 私人接口使用同源请求和浏览器 Cookie。写请求（含注册、登录）发送 `X-BL-CSRF: 1`。浏览器发送的 `Origin` 须匹配 `BL_PUBLIC_BASE_URL`（前端源，含非默认端口）。生产为 `BL_AUTH_ENV=production`（默认），使用 HTTPS 和 `__Host-bl_session`、`__Host-bl_guest`。本地 HTTP 开发设 `BL_AUTH_ENV=development`，使用 `bl_session`、`bl_guest`。全部 Cookie 为 HttpOnly、SameSite=Lax。`BL_SESSION_DAYS` 默认 30。
- `GET /api/v2/me/trips` 返回按更新时间倒序的行程摘要数组，`GET /api/v2/me/trips/current` 返回最近更新的未结束行程或 `null`。两者均限当前身份。结束使用现有 `/trips/{trip_id}/lifecycle`。
- 小汴梁每个北京时间自然日默认允许每个游客 6 条、每个账号 40 条新消息（`BL_GUEST_DAILY_TURNS`、`BL_ACCOUNT_DAILY_TURNS`）。同一事件重放返回原回执。超额返回 429，`detail` 为 `assistant_daily_limit`，`message` 为中文提示。队友测试账号不计次数：`python -m bianliang.accounts.team add <登录名>` 新建账号并打印初始密码（注册关闭时也可用；已注册时拒绝），`reset` 重设队友账号的密码，`list` 列出这些账号。登录名必须是保留域名（`.test`、`.invalid`、`.example`）下的邮箱格式，归属无从核实、邮件投递不到；「忘记密码」对队友账号也不发重设链接。
- 旧自动化使用 `BL_AUTH_ENV=test BL_TEST_OWNER_HEADER=1` 显式启用 `X-BL-Owner`。该模式仅在没有身份 Cookie 时接收测试身份，`acct:` 和 `guest:` 为保留前缀。生产忽略该头。回归见[账号与身份测试](tests/test_accounts.py)。

#### 账号邮件（AC3）

| 环境变量 | 用法 |
| --- | --- |
| `BL_MAIL_BACKEND` | `outbox` 或 `smtp`。开发和测试默认 `outbox`。`BL_AUTH_ENV=production` 必须显式设为 `smtp`。 |
| `BL_SMTP_HOST` | SMTP 主机名，`smtp` 模式必填。 |
| `BL_SMTP_PORT` | SMTP 端口，默认 `465`。使用 `starttls` 时按服务商配置相应端口。 |
| `BL_SMTP_SECURITY` | `ssl`（默认，连接即加密）或 `starttls`（先升级 TLS 再认证）。两种都校验服务端证书和主机名。 |
| `BL_SMTP_USERNAME` | SMTP 用户名，`smtp` 模式必填，通常是完整发件邮箱地址。 |
| `BL_SMTP_PASSWORD` | SMTP 授权码或独立 SMTP 密码，`smtp` 模式必填。 |
| `BL_MAIL_FROM` | 单个发件邮箱地址，`smtp` 模式必填，通常与 SMTP 用户名相同。 |
| `BL_MAIL_FROM_NAME` | 发件人显示名，默认 `汴梁智游`。 |
| `BL_SMTP_TIMEOUT` | 单次套接字操作超时秒数，默认 `10`，须大于零。 |

| 服务商 | 主机 | 端口 | 加密 | 凭据 |
| --- | --- | --- | --- | --- |
| QQ 邮箱 | `smtp.qq.com` | `465` | `ssl` | 启用 SMTP，用户名填完整 QQ 邮箱，密码填生成的 SMTP 授权码。 |
| 网易 163 邮箱 | `smtp.163.com` | `465` | `ssl` | 启用 SMTP，用户名填完整 `@163.com` 地址，密码填客户端授权码。 |
| 阿里云邮件推送 | `smtpdm.aliyun.com`（中国站常用，其他地域用控制台给出的主机） | `465` | `ssl` | 用户名和发件地址填控制台配置的发信地址，密码填为该地址设置的 SMTP 密码。 |

SMTP 授权码或独立 SMTP 密码与邮箱、云账号的网页登录密码分开。启动时校验发信配置。在 `server/` 下用已配置的进程环境运行 `../.venv/bin/python -m bianliang.accounts.mail_check --to recipient@example.com`。命令发送一封自检邮件，SMTP 接受后打印“已发送”，失败时给出分类并返回非零退出码。

验证和重设邮件提供中文纯文本与 HTML，两版链接都从 `BL_PUBLIC_BASE_URL` 构造。演示可设为 `http://127.0.0.1:5178`，这种链接只有运行演示前端的本机能打开。部署时填写用户可访问的前端 HTTPS 源。令牌保存在 URL 片段，前端按原有方式兑换。

令牌提交成功且 HTTP 响应发送后，由处理请求的 API 进程在线程池发信。每个 API worker 独立执行自己的后台任务；任务在内存中，进程退出可能丢失尚未完成的发信。连接失败和临时 SMTP 4xx 最多重试两次，间隔 1 秒、2 秒。认证失败、证书错误及永久 SMTP 5xx 直接结束。最终失败日志仅记录用途、分类和可用的 SMTP 状态码。

`outbox` 继续在 `.runtime/outbox/` 写入含 `to`、`subject`、`body`、`link` 的 JSON，可用 `BL_MAIL_OUTBOX` 改目录。账号注销清理该收件人的开发信箱文件。SMTP 模式只向邮件服务器发信，注销时无法撤回已发出的邮件。回归见[SMTP 与发信时序测试](tests/test_account_mail.py)。

### 删除行程与账号（AC2）

| 方法与路径（前缀 `/api/v2`） | 请求与响应 |
| --- | --- |
| `GET /trips/{trip_id}/deletion-preview` | 返回 `trip_id`、`lifecycle`、`expected_version` 和整数计数 `route_count`、`candidate_count`、`expense_count`、`progress_count`、`message_count`、`personal_point_count`、`private_query_count`、`job_count`。路线按正式版本计，对话按双方消息计，`private_query_count` 只数本行程名下的私有查询。个人选点按各次条件修订的起终点及已选住宿地点的不同地点对象计。 |
| `DELETE /trips/{trip_id}?expected_version=…` | 用户核对预览后原样回传版本。成功 204。旅行已删除或归属不符为 404，预览已变化为 409 `deletion_preview_changed`，此时重新预览并确认。 |
| `POST /auth/me/deletion-preview` | JSON `{"current_password":"…"}`。成功返回 `trip_count`、`confirmation_token` 和 `expires_at`。凭据绑定当前设备会话，有效期 5 分钟。 |
| `DELETE /auth/me` | JSON `{"confirmation_token":"…"}`。成功 204，清除账号、旅行、未挂旅行的对话和全部设备会话。密码错误或未登录为 401，确认凭据无效为 403，待删旅行集合已变化为 409。 |

旅行选点用 `GET /api/v2/trips/{trip_id}/providers/poi?keywords=…` 和 `GET /api/v2/trips/{trip_id}/providers/regeo?lon=…&lat=…`。两者沿用 `ProviderResult`，查询快照随旅行删除。原 `/api/v2/providers/poi`、`/regeo` 仍可无旅行调用，这类请求即时返回结果，不保存搜索词和选点坐标。

在 `server/` 下以目标库的 `BL_DATABASE_URL` 运行 `../.venv/bin/python -m bianliang.accounts.cleanup_guests`，按 `BL_GUEST_RETENTION_DAYS` 清理未使用的试排身份，默认 30 天。部署时将此命令加入每日调度。游客使用私人入口后刷新保留期，转入账号的旅行按账号规则保留。

所有路径均以 `/api/v2` 开头：

| 方法与路径 | 请求与用途 |
| --- | --- |
| `POST /trips` | `{}` 或 `{"city":"kaifeng"}`；创建 draft 旅行，返回 201 |
| `GET /trips/{trip_id}` | 读取两组素材、当前快照摘要、未确认变化和 open 缺口数量 |
| `PUT /trips/{trip_id}/basket/items/{item_id}` | `{expected_revision, priority?, rank?, note?, expression?}`；加入或修改 |
| `DELETE /trips/{trip_id}/basket/items/{item_id}?expected_revision=n` | 软删除；再次加入会创建新的素材行 |
| `POST /trips/{trip_id}/interests/confirm` | `{expected_revision}`；生成不可变兴趣快照，同版本重复确认返回同一份 |
| `GET /trips/{trip_id}/interests/snapshots/{snapshot_id}` | 读取本旅行的历史快照；快照不存在或属于其他旅行时返回 404 |

客户端传入 `interest_group` 等未声明字段返回 422。分组只由目录类型推导：place/program 属于 play，food/vendor 属于 eat。默认 priority 为 want；改级时未同时给 rank 则清空顺位，同级重传不清空。rank 可以并列或为空，展示按 rank（空值在后）、added_revision 排序，不自动补排名。省略的字段保持原值，显式 `rank:null`、`note:null` 或 `expression:{}` 可清空对应值；没有实际变化的 PUT 不增加修订。表达依据支持 `channel: card/text/voice` 与可选 `quote`，未提供时保存 `{}`。

素材写入及兴趣确认在同一事务内锁定旅行行并校验 expected_revision。冲突返回 `409 {"detail":"revision_conflict","current_revision":n}`。仅含候补或空篮不能确认；快照仍保存候补，但只有含 must/want 的组列入 participating_groups。确认兴趣不生成行程，后续改素材也不改历史快照。迁移 `0002_workspace` 用数据库触发器禁止更新、删除兴趣快照。

事实缺口只提供内部函数，位于 `bianliang.workspace.fact_gaps`：`record_gap(session, trip_id, *, object_type, object_id, field, reason, requirement, job_ref=None, input_ref=None, target_date=None)`、`resolve_gap(session, trip_id, gap_id, *, status="resolved", resolution=None)`、`list_open_gaps(session, trip_id)`。resolve 状态只接受 resolved/not_applicable；没有解决依据时保留空值。服务只 flush，由调用方提交或回滚事务；不会改素材版本、启动规划或创建正式行程。

## 帮我安排（SM1）

「帮我安排」与「自己细选」共用同一个 `trip_id`、素材篮、条件修订、兴趣快照和首次规划任务。入口位于 `/api/v2/trips/{trip_id}/arrange`。接口沿用行程的归属检查、Cookie 和 CSRF 约定，响应带 `Cache-Control: private, no-store`。

出发前还没有正式行程、素材篮也没有必去或想去目标时，对话要求安排会返回一张待核对的卡。`POST /api/v2/assistant/messages` 响应的 `applied[]` 中，`kind: "arrange_card"` 的条目包含可传给 `/card/preview` 的 `inputs`（作为 `base_inputs`）及中文预填摘要 `heard`。人数和起点从已保存的条件读取。游客核对后点「用这些生成行程」，由 `/submit` 创建任务。

安排卡日期按[对话理解总纲 §7.1–7.2](../docs/DIALOG_RULES.md#71-日期说法表改-v17全项目只留这一份)处理。模型用 `arrange_request.date_quote` 摘录日期原话，系统只在能确定唯一可用日期时预填 `inputs.date`。同一轮已按同一段原话保存了出行日期时（如“12.29到12.30”），卡片沿用已存日期，预填 `date` 和 `return_date`。其余有日期但未确认时，`arrange_card` 同级返回 `date_unconfirmed`（原话，或者旧输出没摘原话时的空字符串），客户端检查字段是否存在并让游客先选日期。原话未提日期或明确现在出发时，不返回该字段。

是否弹卡按本轮生效后的素材篮判断。弹卡时，对话预填的时间只留在卡上，点「用这些生成行程」时才随卡保存（点「自己细选」时按下面的范围带过去），不提前改整趟旅行的每日时间。若模型把钟点填进本轮被丢弃的每日时间，卡片只用原话能核对的钟点来补缺，不覆盖模型已填的卡片钟点。人数、起点和日期等其他有效条件仍照常保存。

| 方法和后缀 | 调用约定 |
| --- | --- |
| `GET /card` | 读取已有条件、待确认的素材变化、建议和采纳预览。`ready` 时可直接提交。`needs_input` 时以 `can_submit` 判断条件和素材是否足够。 |
| `POST /card/preview` | 用 `base_inputs` 传上一张卡的 `inputs`，用 `inputs` 传本次修改。响应为重算后的整张卡，`days[]` 按天给出时段、推荐组合和排不下的原因。`date` 是出发那天，`return_date` 是返程那天（缺省时沿用已填日期或当天往返，最多连续 3 天；对话里说的那天落在已填的多天行程里时整趟日期不变，说的 `start`、`end`、`duration` 只管那一天（对话里说的日期在已填多天行程里时会带上 `time_date`，第一天也一样），回显为 `time_date`，卡片上改每天的时间后不再单管那一天；只改日期时照旧，那天移出日期范围时它的时间一起作废）。`duration`（`half_day`、`day`、`custom`，对话里说“两小时”仍可传 `2h`）和 `start`、`end` 是每天的时长和钟点，“全天”玩到 21:30、开始得晚时至少 2 小时；`arrive_by` 只管返程那天。“现在出发”的卡回显 `depart_at`；多天时卡片起点下的“第一天几点开始玩”（到得晚时填到达时间）也传 `depart_at`，只改第一天，采用后存为第一天的 `day_windows.overrides`；条件页起点卡下的同名输入直接改这一项。之后改别的条件（多天时包括“第 2 天起几点开始”）时出发那天的开始时间不变。卡上改“每天 / 第 2 天起”的开始、结束、时长时，单独定过时间的那几天不跟着变：多天且第一天单独定了开始时带上 `day_ends`（第一天现在的结束）；对话里单说的那天（`time_date`）改开始时带上它的结束（自选时长下）、改结束或时长时带上它的开始（`day_starts`），那天说的时间不再铺到每一天。没带 `day_starts` / `day_ends` 的时间修改（如对话里改）照常管每一天。自选时长下第 2 天起各天结束本来不同时，改开始时间不带 `end`，各天结束各自保留。改日期或时间会重新推荐，游客换过地点的那天保留。 |
| `POST /alternatives` | 同样传入当前输入，再传要换的 `item_id` 和它所在的 `date`。最多返回五项，不含别的天已推荐的地点。把选中项的 `set_id` 和 `replacements` 按日期放进 `inputs.picks` 传给预览接口，游客看过更新后的整组再提交。 |
| `POST /submit` | 传最终卡的 `card_id`、完整 `inputs` 和客户端生成的 UUID `submission_id`。返回 `job`、`added_items`、`requirement_revision`。丢包重试保留这三个请求字段。`409 arrange_card_stale` 的 `card` 供重新核对。 |

卡片的 `revisions` 给出它依据的每项条件版本（没填过的是 0）。游客从卡片点「自己细选」时，客户端只把游客在卡上改过（或对话预填）的日期、每天时间、人数和已选定的起终点，按自动保存（`autosave: true`）存进条件，每项附上游客头一回改它时那张卡的版本作为 `base_revision`。用餐安排和预算不带；没定过日期时不单独带时间；会去掉已存的某天单独时间、顺带删改分日安排或别处已改过的条件时不硬存，提示到出行条件页核对。

前三个接口只读。首次采纳在一个事务中保存游客接受的条件和推荐，确认兴趣，调用 `jobs.service.create_job(kind="initial")` 并登记幂等收据。`ready` 直通只创建或复用任务并登记收据。详细模式读素材条目的 `source` 即可区分手选 `user` 和推荐 `assistant_recommended`；推荐按 `want` 接在已有素材之后。正式行程仍经原候选确认流程保存。

`arrange/starter_sets.json` 维护 22 组人工初稿。多天时每天各推荐一组，按天依次挑，前几天推荐过的地点不再推荐；采纳后这些地点按天写进 `day_assignments`；之后改日期时落在新日期外的分日安排作废，素材和优先级不变（清空日期时留着）。留作自由活动（`free_days`）的那天不推荐地点。中间几天从前一晚的住处出发、回到当晚住处，还没定住处时不核对往返住处的这两段，首日从整趟起点、最后一天到整趟终点（不固定时同样不算这一段）；只认新日期范围里还要过夜的住处，规划任务也只带这几晚。每次按日期、完整往返、营业和入园时限、演出场次与停留时长筛选，缺营业或必要路段估算时跳过对应组合。钉住的组合（`picks[日期].set_id`）排不下时按顺序换下一组，`skip_sets` 是“换一组”时已看过的组合。起点至首站、相邻项目和末站至终点每段均加 10 分钟，同地点也留余量。恰好在时限抵达可推荐。`focus` 支持 `none`、`show`、`food`。某天没有可推荐组合时，那天的 `recommendation` 为 `null`，`note` 说明原因。共用引擎负责整趟求解、分组覆盖和冲突处理。

## 条件、问题卡片与费用（S3）

归属由服务端 Cookie 提供。其他归属的旅行返回 `trip_not_found`，其他归属的问题返回 `question_not_found`。所有入口位于 `/api/v2`：

| 方法与路径 | 请求与用途 |
| --- | --- |
| `GET /trips/{trip_id}/requirements` | 全部注册字段、当前修订、关键条件缺口、open 问题、待复查字段和 `pending_free_periods` |
| `GET /trips/{trip_id}/requirements/revisions/{revision_no}` | 不可变修订全文，包含 document、changes 和 rejected |
| `PATCH /trips/{trip_id}/requirements` | `{expected_revision, changes:[{field,state,value?,strength?,provenance:{channel,quote?},base_revision?}], remove_pending_free_periods?:[日期], autosave?:bool}`；`base_revision` 是这一项依据的版本（该项 `updated_revision`），这项已在别处改成别的值时整笔返回 409 `field_changed_elsewhere` 和 `fields`。返回的 `adjusted_fields` 列出发来但存下时被后端改过内容的项（如把待生效时段合进 `day_windows`）。`autosave` 为真（条件页自动保存）时：已有正式行程返回 409 `itinerary_already_confirmed`；会删掉分日安排或已选自由活动日、或要处理待生效时段的日期改动，以及任何剩余预算改动，返回 409 `needs_manual_save` 和 `fields`，等游客点保存 |
| `GET /trips/{trip_id}/questions?status=open` | `{questions:[…]}`；也可查询 answered/superseded/cancelled |
| `POST /questions/{question_id}/answers` | `{expected_revision, answers:[{field,state,value?,strength?}]}`；服务端写 card 依据 |
| `POST /trips/{trip_id}/expenses` | `{expected_expense_revision,kind,amount_minor,currency,category,…,provenance}`；返回记录、费用版本和预算汇总 |
| `GET /trips/{trip_id}/expenses` | 全部追加记录，按费用版本递增；payment 另附更正后金额、累计退款与净已付 |
| `GET /trips/{trip_id}/budget-summary` | 当前预算口径、累计已付、范围外费用、尚欠、剩余额和未知项 |

没填日期时，仅将对话中通过原话核对且日期唯一的单日留空记为待生效。待生效状态随条件修订保存，但不算已填每日时间、不进入引擎条件。对话、PATCH、问题卡和「帮我安排」统一在保存日期时处理，范围内回填当时的完整时段，同日新写入的时间优先，范围外不采用。日期保存结果用 `free_period_notices` 说明采用或越界未采用。删除可用空的 `changes` 加 `remove_pending_free_periods`，仍检查 `expected_revision`。

条件注册表为 `bianliang.requirements.fields.FIELD_REGISTRY`，每项用 Pydantic 模型校验。三态为 unset（未设置）、unlimited（明确不限）和 value；前六项关键条件不允许 unlimited。`meal_authorizations.state=unlimited` 表示“一顿都不用系统安排”，不表示任意授权补餐。人数没有明细时 `breakdown=null`，不推断成人票；“轻松”只写 pace。固定软偏好在 value 状态保存 `strength=soft`，其他无强度字段及所有 unset/unlimited 状态的强度为 null；可硬可软的字段可明确给 hard/soft，未表达时保持 null。

PATCH 对最终同名项逐项校验，先采用 dates，再校验依赖日期的条件；有效项写入一份完整修订，无效项在 rejected 返回原因。全部被拒时 422 且不写；全部无变化时 200 且不增加版本，原字段依据和 updated_revision 保留。日期变动不删除旧 overrides 或餐次，越界字段列入 needs_recheck 和关键条件缺口。PATCH 的 card 渠道保留给答案入口。内部 `ask_question(session, trip_id, fields, card)` 返回 Question 或 AlreadyAnswered，不问已答字段，同一组 open 问题复用；服务只 flush，由调用方管理事务。答案与 PATCH 共用修订逻辑，其他来源补齐旧问题后将其标记为 superseded。

所有金额以人民币分计，默认预算类别是 tickets/food/local_transport/lodging。总额 cap 按人均、每日口径乘人数及天数；缺必要条件时 cap 和 remaining 为 null。total 模式从 cap 扣计入范围的净已付及已知尚欠；remaining 模式按任务约定从用户报告的 amount_minor 扣基准版本之后的净支出和新增尚欠，cap 仍单独展示口径乘数。基准由服务端写入，忽略客户端值；只在 budget 金额、口径或 mode 改变时重取，改变强度或其他字段不重置。基准之前的已付仍展示；其后更正或退款只影响相对基准的差额，不把原支付重复扣一遍。尚欠的统计同样只计预算范围内的类别。

更正直接指向原 payment，后续更正继续指向该 payment，以最大费用版本为准；省略的覆盖对象、日期、支付范围及尚欠沿用最近有效值，显式 null 可清除可空值。退款必须另写记录且累计不能超过更正后的支付额；更正也不能使支付额低于累计退款。退款按对应 payment 的有效类别核算，避免退款记录的类别造成漏扣。条件改变、删站或跳过均不推断退款。迁移 `0003_requirements_expenses` 用触发器禁止修改和删除条件修订及费用记录。

未指定候选时，estimated_pending 为 unknown/no_candidate。S9 增加可选 candidate_id，以当前有效候选核算待支付估价、缺价与全程预计金额；complete 需要计入类别无缺价且没有未知尚欠，预算完整且未超额才能声明在预算内。已记录支出不代表完整的历史消费。

## 持久规划任务（S4）

迁移 `0004_jobs` 增加 `planning_input_snapshots`、`planning_jobs`、`job_events`。输入冻结完整条件文档及兴趣、条件、费用版本，记录当时的正式版本指针；进度版本尚未接入，保存 null。数据库禁止更新、删除输入快照，只允许将空的 `fact_snapshot` 一次填为非空对象；事件只能追加。任务状态全部通过 `bianliang.jobs.state.transition` 修改并追加事件，业务结果仅在 succeeded 时发布。

迁移 `0020_planning_job_progress` 增加可空的 `planning_jobs.progress`。准备资料期间，任务详情返回当前查路程的日期序号、总天数、本日已查和待查总段数及开始时间。每日开始和完成 10 段或超过 5 秒后，通过任务心跳保存进度，缓存命中也计一段。为挑住宿先按没住宿的行程查路程时，进度带 `for_lodging: true`；查住宿和为住宿试排时为 `stage: "solve"`。进入计算时先清除，正式排行程开始时写入带开始时刻和本次求解上限秒数的 `stage: "solve"`；为了回退版本后旧版仍读得出，进度只用 routes 和 solve 两种阶段，新信息只加可选字段（`tests/test_route_progress.py` 守着）。途中为换店补查路程时会再出现查路程进度。离开计算后清除进度。等待页按这些阶段显示进度清单，不显示阶段以外的估计。

所有路径以 `/api/v2` 开头，按当前身份核对任务所属旅行：

| 方法与路径 | 请求与用途 |
| --- | --- |
| `POST /trips/{trip_id}/planning-jobs` | `{kind:"initial", idempotency_key, scope?, objective?}`；新建返回 `201 {job}`，同键或当前输入相同的进行中任务返回 `200 {job}`；S11 增加 `resume_after_facts`，见下文；其他 kind 返回 `422 kind_not_supported_yet` |
| `GET /planning-jobs/{job_id}` | 直接返回任务视图，含冻结版本、is_current_input 和按时间顺序排列的最近 20 条事件；查询不生成任务 |
| `POST /planning-jobs/{job_id}/cancel` | 返回 `{job}`；queued 直接取消，已领取的设置取消请求并返回 202，终态原样返回 200 |
| `POST /planning-jobs/{job_id}/retry` | `{idempotency_key}`；仅 failed/cancelled/invalidated 可重试，重新核对并冻结当前输入，保留 retry_of_job_id；进行中或 succeeded 返回 409 |

创建前同时返回所有前置缺口：`422 {detail:"planning_prerequisites_failed", reasons:[{code:"interests_not_confirmed"}, {code:"missing_key_requirements", fields:[…]}]}`，只包含实际存在的原因。不存在或归属不符的任务统一为 `404 job_not_found`。旅行视图增加 `latest_job` 摘要；终态保留历史结果，输入改变后 is_current_input 为 false。兴趣确认产生新快照、条件产生新修订及费用写入，在各自事务内联动旧任务失效；素材篮尚未确认的改动不使原确认兴趣失效。取消不撤销条件或改写正式行程。

已有正式行程的旅行在待出发时可以新建 `initial` 任务。旅行出发后新建 `initial` 返回 `409 trip_in_progress_use_replan`，结束后返回 `409 trip_finished`。

从 `server/` 启动独立 worker（数据库仍通过现有 `BL_DATABASE_URL` 配置）：

```sh
../.venv/bin/python -m bianliang.jobs.worker --worker-id local-1 --lease-seconds 60 --poll-seconds 1
../.venv/bin/python -m bianliang.jobs.worker --once
```

worker 用 `FOR UPDATE SKIP LOCKED` 领取，到期任务先追加 lease_expired 再排队、领取；每次领取增加 attempt，超过 max_attempts 明确失败。可重试异常先排队，`not_before` 至少延后 `2^attempt` 秒。提交时按 trips → planning_jobs 加锁，重新检查领取者、attempt 和租约期限，再检查取消和冻结版本；已被接管的执行者不写任何结果或事件，取消、失效结果只在事件的 discarded_result 留档。异常只保存固定的安全文案，不保存异常原文。worker 进程日志只记警告以上（避免打出带密钥的请求地址），失败时只记异常类型和出错的代码行，不记异常原文和 SQL 参数（可能带游客的地点或接口密钥）；规划输入被拒时附求解器的固定原因码。数据库连接设了 `hide_parameters`，报错文本不带 SQL 参数。SIGTERM/SIGINT 停止领取，正在执行的任务保留原状态，等待租约到期恢复。

处理器通过 `bianliang.jobs.handlers.registry.register("plan", handler)` 注册，kind 映射到 plan；同步 `handler(ctx) -> HandlerOutcome` 使用 `ctx.job`、`ctx.input_snapshot`、`ctx.advance("preparing"/"solving"/"reviewing")`、`ctx.heartbeat()`、`ctx.should_stop()`。领取时已进入 preparing，相同阶段 advance 仅续租，完成前必须顺序经过 solving、reviewing。处理器运行期间不持有数据库事务，推进与心跳各自开短事务；耗时操作须主动续租并检查停止请求。`HandlerOutcome` 包含 business_result 和可空 result_ref；`RetryableJobError` 触发有界自动重试。S5 已接入正式 initial 处理器；显式传入空注册表时仍明确失败为 handler_not_registered。

## 单日规划（S5）

规划先用本地资料核对必去目标与预约的可选日期。周休、临时闭园、门店营业段完全错开或指定场次取消均须有有效来源。全部允许日期都无法安排时，任务返回 `proven_conflict` 和逐日原因，保留兴趣与原行程；不查询交通、天气、酒店，不启动求解或自动试算。若可能的日期缺少营业或场次依据，则指出待补资料。能换到允许的日期或同一道菜的其他可用门店时继续规划。途中只检查剩余目标。[规则](../docs/PLANNING_RULES.md#3-资料准入什么资料能用来排) · [回归用例](tests/test_required_openings.py)

迁移 `0005_planning` 增加候选和冲突报告。worker 默认注册 `initial` 处理器，S11 开放 `resume_after_facts`；S9 支持连续 1–3 天。`GET /api/v2/candidates/{candidate_id}` 和 `GET /api/v2/conflict-reports/{report_id}` 核对旅行归属，归属不符与不存在统一返回 404。候选的 `confirmable` 同时核对保存状态、复核结果和 `is_current_input`，读取不修改历史复核。

条件新增非关键字段 `visit_durations`（按 item_id 保存用户确认的 10–600 分钟）及 `entry_authorizations`（place_id、date、for_item_id 三者匹配）。缺少确认时长、必要进入授权或补餐参数时不采用猜测值。资料缺口与用户信息缺口均经 S2 保存；阻塞用户信息优先返回 `need_user_info`，同时附资料缺口，不制造草案。want 的缺口不阻止其他目标排程，候补不自动使用。

独立 `planner/` 只接受 `PlannerInput` 并返回 `PlannerResult`，契约版本为 `1`。园内场次间隔为 15 分钟估计缓冲，进出园缓冲为 20 分钟，均属版本化策略，不是路网事实或排队实测。景区时长至少为用户时长与场次跨度加缓冲的较大值，节目不重复累加；较早的最后入场时间可能要求延长园内停留。独立复核重新检查必选、日期时间、进入授权、交通、餐次、饮食和各参与组最低兴趣覆盖。硬预算范围内有未知费用时不能确认。求解和复核均按每日已知步行距离之和检查硬上限，存在未知路段时保留距离未能完整核验的提示。

每个排入活动的 `meal_need_id` 记录它实际计入的唯一饭顿，`null` 表示未计入。饭点重叠时使用通用求解器决定归属。复核独立检查该顿的资格，候选展示、确认和途中重排沿用这项归属。缺少此字段的旧冻结结果取符合条件的最早饭点，窗口同时开始时按早、午、晚排序。[回归用例](tests/test_meal_assignment.py)

`s19-v2` 沿用 `s19-v1` 对明确偏好和想去、想吃的取舍顺序。先确定这些活动，再尝试安排高温日的午休。之后最大化有兴趣安排的天数，再按交通、等待和步行代价优化路线。已冻结的 `s19-v1` 输入按原策略计算。兴趣不足时，剩余日期可以留白，满足条件的空档照常提供可选建议。

分层引擎 `cpsat-wb1-1` 默认使用单线程和 25 秒预算，大小行程统一给 8 个工作量（总纲第 10 节）。休息就地接在前一站之后、不算路线上的一站（总纲第 10 节）。对于可按天拆分的稠密行程，引擎逐日枚举，再合并跨天互斥的兴趣组合，由原 CP-SAT 模型核对选取、时刻、费用、覆盖天数和餐饮重复层。跨天票价、园内嵌套活动等条件走通用求解。`stage_report.best_bound` 按该层原始计分单位记录已证明的界。通用搜索按确定性工作量停止。墙钟先到时，对应层标记 `wall_limit_reached`，已有完整可行解则送交复核，尚无解才返回 `not_found_yet`。双路径对照及 HTTP 场景分别见 `server/scripts/s29_compare.py` 和 `server/scripts/s29_http.py`。

`s18-v2` 沿用原有加权评分。等待每分钟罚 1 分，交通每分钟罚 2 分，`empty_interest_day_weight` 取 1，每个可安排兴趣却无兴趣的日期扣 `1 + 2 × 全程可用分钟数`。已冻结的 `s18-v1` 求解输入沿用该版本的原评分。

非关键条件 `session_preferences` 按节目 item_id 保存 `{date:"YYYY-MM-DD"|null,window:{start:"HH:MM",end:"HH:MM"}}`，支持 hard/soft；目标须为已存在的节目，日期已确定时须落在旅行日期内，未确定时可先保存。hard 仅生成开始时间落在窗口内（含 start、不含 end）的场次选项；无选项沿用缺资料/冲突分支。soft 保留窗口外选项并加 `session_window_miss` 罚分，权重 `POLICY.session_window_miss_penalty=500`，独立复核另查硬窗口。有前提的同节目换场使用 `session_exists` 组与一条条件变更提议；前提满足且用户接受后才写条件修订，不改节目兴趣。

时间窗 end 支持 `24:00`，表示当天结束，规划转换为 1440 分钟；start 仍只接受 `00:00`–`23:59`。此规则也适用于关联前提的 window_end。

未配置高德密钥时默认 `UnavailableTransferProvider`，配置后使用下述 S8 高德适配器。`FixtureTransferProvider` 只供合成测试。路程缺口按当天活动判断。必去、必吃和必排承诺之间，以及从起点出发到这些活动或终点、从这些活动到终点的缺口返回 `need_facts`。想去、想吃和系统补餐可使用其他已有估时的路段。已排路线中有可放入该兴趣的时段，但衔接路程缺失时，兴趣去向显示「到这里的路线暂时查不到，这次没有安排」。S9 按票种覆盖、价格人群、交通计价单位和住宿报价核算；无规则或缺价仍为 unknown，详见下文。清明上河园 2026-10-27 真实库用例缺用户确认时长、节目结束时间和转场估时，按上述优先级返回 `need_user_info`，不代表真实路线通过验收。

资料与查询依据一次写入 `fact_snapshot`；租约重试复用它。`ctx.checkpoint(write)` 在租约检查后保存准备结果，`ctx.save_on_success(write)` 将候选或报告保存推迟到最终输入及租约复核事务，取消、失效和迟到结果不会发布业务行。候选内容不可改删，仅 status 可变；冲突报告不可改删。新候选取代旧 draft/confirmable。替代引擎错误遗漏 must 时保存 draft、追加 review_rejected 事件，该项去向也用 `review_rejected / engine_omitted_must`，以免将未证明的错误称为冲突或软偏好取舍。

### 用餐与省钱候选（S30、S32）

`result_ref.candidate_id` 指向默认候选。默认候选可确认时，正式引擎共享原有求解预算的余量，按用餐、省钱的顺序用同一份冻结资料试算。某天有明说且已命中的日期或时段偏好，同时缺少授权饭顿时，用餐候选固定去处，把用餐放在时段偏好之前求解。全程多吃上至少一顿并通过独立复核时才提供选项。省钱候选保留相同的景点、演出、篮子里的吃的和用餐顿数，不增加重复。它只使用冻结的交通报价，已知费用至少少 20 元且没有新增未知费用时展示，交通、等候与步行差异按实说明。

`GET /api/v2/candidates/{candidate_id}` 给本人当前可确认的非试算候选返回 `variant` 和 `tradeoff_options[]`，每项含 `kind`、`candidate_id`、`summary`、`action_label`。默认页先列 `meal` 再列 `money`，替代页通过 `default` 切回。读取目标候选即可预览，`stage_report` 对应该方案。用目标 `candidate_id` 调用 `POST /api/v2/trips/{trip_id}/itinerary/confirm` 后发布，其他候选失效。

`PATCH /api/v2/trips/{trip_id}/requirements` 的 `meal_authorizations.value.meals[]` 可带布尔值 `required`。省略或传 `false` 表示尽量安排，`true` 指定该日期的该顿必须吃上。不可行时，冲突报告在 `explanation_facts.required_meals[]` 给出涉及的日期、饭顿、`need_id` 和说明，`relax_required_meal` 调整可将这一顿恢复为尽量安排，沿用原有试算与确认接口。新字段存入现有 JSON 文档，候选复用迁移 `0022_candidate_variants` 的文本列与唯一约束。

迁移 `0022_candidate_variants` 支持从空库建表和从原结构增量升级。既有候选默认为 `default`，没有切换入口。同一任务的不同候选按 `job_id` 与 `variant` 唯一，候选内容仍不可变。已有双候选或其他新版候选数据时，迁移拒绝有损降级。S30 不包含时段偏好与吃饭冲突的替代方案。参见[行程规划规则总纲 §5.1 与 §5.3](../docs/PLANNING_RULES.md)。

## 多日、住宿与预算（S9）

迁移 `0011_multiday` 接 `0009_assistant`，增加 `overnight_choices`、`trip_commitments` 和 `lodging_revision`；创建任务时冻结住宿、承诺内容及修订号。住宿或承诺写入、删除均增加修订，并使依赖旧输入的任务和候选失效。旅行读取返回 `overnights`、`commitments`；确认也重新校验该版本。

全部入口沿用 `/api/v2` 和当前旅行归属：

| 方法与路径 | 请求与结果 |
| --- | --- |
| `GET /trips/{id}/hotel-options?night=YYYY-MM-DD&adults=2&max_price=200` | S8 飞猪候选与快照；最后一天和越界夜晚返回 422；早于北京时间今天的夜晚返回 422 `night_in_past`，不调用飞猪；今天可查。候选逐条 `booked=false`，不写选择 |
| `PUT /trips/{id}/overnights/{night}` | `{expected_lodging_revision,kind,place,quote?,provider_snapshot_id?,check_in_time?,check_out_time?,provenance}`；kind 为 hotel_candidate/user_booked/custom_location；仅 user_booked 保存 booked=true |
| `DELETE /trips/{id}/overnights/{night}?expected_lodging_revision=n` | 删除该晚选择，递增修订 |
| `PUT /trips/{id}/commitments/{commitment_id}` | `{expected_lodging_revision,kind,item_id,date,session_id?,ticket_product_id?,provenance}`；预约场次须与实际日期、节目相符，票种必须存在 |
| `DELETE /trips/{id}/commitments/{commitment_id}?expected_lodging_revision=n` | 删除承诺，递增修订 |
| `GET /trips/{id}/budget-summary?candidate_id=uuid` | 候选须属于本旅行且输入有效；返回 estimated_pending 的已知额、未知项及 estimated_total_minor |

2 天需要 1 晚、3 天需要 2 晚。缺住宿时先尝试[自动推荐](#多日住宿推荐s15)，仍缺住宿时返回 `need_user_info`，在 `result_ref.needs` 中列出 `field="overnights"`、`reason="overnights_required"` 和缺住宿的日期 `nights`。每日起终点从相邻住宿推导，首日/末日仍用旅行起终点，时间窗按日 overrides 优先。开放、场次、餐次和休息均按实际日期生成。所有日期在同一个 CP-SAT 模型中求解，每天一条 AddCircuit，must 整趟恰好一次、want 至多一次；预约锁定具体日期与场次。只有联合模型 INFEASIBLE 才返回 proven_conflict，限时没有结果为 not_found_yet，不增加第 4 天。

候选增加 `days` 和逐日 `weather`；`day` 保留首日兼容。正式版本保存全部日期，行程页和进度入口覆盖这些活动。雨雪或恶劣天气日使用 S8 的逐日预报，在算价前将 500 米及以上、已有打车估时的步行候选段改为打车，排程加入 5 分钟等车。雨雪、恶劣天气和高温日倾向少走路，硬步行上限继续生效。最高气温达到 35℃ 且用户未设置休息时，轻松节奏把默认休息的优先时段收窄至 12:00–15:00，其他节奏在这个时段尽量安排 60 分钟。天气及调整按日期展示，暴雨等恶劣天气提供改日期入口，候选仍可确认。缺天气或超出预报范围会显示原因。

`costs` 返回 `{items,known_total_minor,unknown_count,by_category}`。票种按所选场次覆盖数、已知价格排序；已持票覆盖对象为零并标明“已持票”，通票包含的节目用 covered_by 记录，另售票单列，同一日同票种不重复收费。价格使用有来源且覆盖游览日期的 `price_rules`。地点活动优先使用所选开放时段的票价，例如开封府的日场和夜游分别计价。普通入园可使用地点或有效票种的价格。常规票价说明放在景点详情，只有适用的结构化价格才进入行程估算。未填人群构成时按全价估算并标明依据。人群构成 `adult`、`child`、`senior` 按年龄分、之和等于人数，`student` 是其中的学生（不超过成人加儿童）；学生按学生票和自己年龄票里便宜的算，没有学生票时按年龄票；不知道学生是成人还是儿童，先算在学生票省得少的那组（宁高勿低，省得一样先算成人）；已填写的年龄缺少票价时保留未知。步行的市内交通费计为已知 0 元，公交按人、打车按车每段一次。住宿按单间夜核算，飞猪展示价以 `price_basis: "display_reference"` 计入估计费用。

费用记录按 covered_item_id 或住宿 covered_dates/category 冲抵估价，标 covered_by_expense_id。LP1（用户 2026-12-19 同意）住宿付款另记 `covered_stays`（入住日期 → 付款时那晚定的住宿，由后端记账时按 `overnight_choices` 填，键见 `planning/costs.py:stay_key`），只冲抵费用项 `stay` 相同的那晚（`stay` 记成 `{place_id, label, point}`：两边都有 place_id 比编号；两边都有位置时位置和名字都要一样；一边只有 place_id、另一边只有位置时不抵；一边只有名字时同名即同一家）；换了别家旧付款照算已花、新住宿另算待付；那晚付款时还没定住宿的记成 `{"unchosen": true}`，照旧按日期冲抵；`covered_stays` 为空或缺那晚的（旧版程序记的）不冲抵。没记 `stay` 的旧版本费用项按那版正式行程各天的 `overnight` 补上，没有时看那版快照的 `overnights`（`with_stays`），补不上的不冲抵。记住宿付款须带 `expected_lodging_revision`，新记的晚上（含那晚住宿已删）与当前住宿版本不符时返回 409 `lodging_revision_conflict`；更正时原来那几晚沿用原来的归属（没记的照样不记），新加的晚上按当时的住宿记。迁移 0032 按记账先后把旧付款补成付款时那晚的住宿；那晚住宿在付款后改过、删过或付款后才定的记成 `{"unknown": true}`，对不上任何住宿；补过归属的行程 `expense_revision` 加一，升级前冻结的任务和候选随之过期；有住宿付款记了归属时不许降级（JSON null 不算）。已付金额与明确尚欠只计一次，删站不退款。预算汇总和独立复核共用 calculation：total 核算已付、尚欠和预计待付，remaining 持续使用服务端保存的费用基准。计入类别缺价或尚欠未知时硬预算保留草案；已知金额超额为 budget_exceeded。此阶段仅做离线适配器替身与临时 PostgreSQL 验证，不代表真实多日旅游资料已验收。

F3 接入：正式行程读取增加 `source_candidate_id`，供预算汇总引用。当前正式版本的来源候选在兴趣、条件、费用和住宿修订仍一致时可继续读取预算；确认及进度变化本身不使冻结估价失效，跳过不推断退款。任一上述输入变更、或候选已不是当前正式版本来源，仍拒绝旧预算；此规则仅用于费用读取，不放宽候选确认。前端以 `days` 展示每日时间轴、天气和住宿端点，以 `costs.items` 与分类小计展示全程费用。住宿选择与已付费用分别保存。

正式行程和候选预览使用同一排日期切换天气、地图、时间轴和当晚住宿。旅行中打开当前版本时优先显示当天。手机上的地图按需展开，点击站点可回到时间轴。正式行程页的版本历史、出行条件与结束旅行位于「行程管理」。费用按类别列出未计价的项目，逐项日期和原因可在「费用明细」查看。预算按计入范围展示余额，有缺价时注明余额只扣除了已知费用。[日期、地图和时间轴回归](../frontend/tests/v2/map.spec.ts) · [多日行程回归](../frontend/tests/v2/multiday.spec.ts)

F3 离线验收在 `frontend/` 执行 `BL_TEST_FRONTEND_PORT=5189 npm run test:v2:unit`（单元、SSR、临时库 API 集成，不启动浏览器）。桌面与手机用例：`BL_TEST_FRONTEND_PORT=5189 PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' npm run test:e2e:v2 -- multiday.spec.ts`。测试启动器从空临时库迁移，合成事实只写带随机后缀的 `bianliang_v2_e2e_*` 库，交通、天气、酒店用显式测试替身，结束删库；截图写 `frontend/test-results/v2-screens/{desktop,mobile}-f3-{preview,lodging,costs}.png`，浏览器未执行不代表已有截图或视觉验收通过。

## 正式行程与进度（S6）

迁移 `0008_itinerary` 新增不可改删的正式版本、确认回执及只追加的进度事件。任务输入开始冻结正式基准与 `progress_version`，两者参与候选和任务的时效判断。历史未冻结进度的旧任务不视为当前输入。

以下入口核对旅行归属，路径前缀为 `/api/v2`：

| 方法与路径 | 请求与结果 |
| --- | --- |
| `POST /trips/{trip_id}/itinerary/confirm` | `{candidate_id, idempotency_key, expected_base_itinerary_version_id, expected_progress_version}`；首次返回 201 `{receipt,itinerary_version}`，相同请求重放返回相同结果及 200，同键异参返回 409 `idempotency_key_reused` |
| `GET /trips/{trip_id}/itinerary` | 当前正式版本、活动进度、受影响片段及历史版本摘要；无正式版返回 404 `itinerary_not_found` |
| `GET /trips/{trip_id}/itinerary/versions/{version_no}` | 历史安排仍按稳定 `activity_id` 叠加最新实际进度 |
| `POST /trips/{trip_id}/lifecycle` | `{action:"start"|"finish",idempotency_key}`；仅 confirmed → in_progress → finished，返回操作对应的 `{lifecycle}`；旅行保存两次操作的键，重复操作不再次推进状态 |
| `POST /trips/{trip_id}/progress-events` | `{activity_id,kind,occurred_at,expected_progress_version,idempotency_key,provenance,corrects_event_id?,corrected_kind?,location?,note?}`；新增返回事件及 201，重复键返回原事件及 200 |
| `GET /trips/{trip_id}/progress-events` | 按 `recorded_at` 排列的事件数组 |

确认先在不持旅行行锁的预检中重跑冻结事实复核，并检查事实对象的 revision；变化返回 `facts_changed`，不会刷新后静默提交。写入事务锁旅行行、再次核对兴趣/条件/费用/住宿承诺修订、正式基准及进度；对应冲突为 `inputs_changed`、`base_version_conflict`、`progress_changed`，均附 `kind:"version_conflict"`。该事务保存完整候选内容、原引擎/策略/契约版本及事实引用，推进正式版本、写回执并使旧任务失效。其他写入口及模型文案均不能发布正式版本。

结束后的旅行发起新确认返回 `409 trip_finished`。首次规划候选的安排日期全部早于北京时间当天时，返回 `409 candidate_dates_passed`。途中重排可以保留已过去的日期和实际进度，沿用版本与进度校验。起点不固定、没有当前位置的首日重排方案，确认时首日已经过去，或首日当天已出发、已过出发时刻的，返回 `409 replan_departed`，要按当前位置重排。

进度只接受进行中的旅行和历史正式版出现过的活动；状态按 pending < arrived < in_progress < completed 严格前进，允许跳过中间步骤，started 事件对应 in_progress。pending、arrived、in_progress 均可 skipped；completed/skipped 后只接受 correction，同状态重复或倒退返回 422 `progress_transition_invalid`。直接 completed 的状态时间取该事件的 occurred_at，不补写 arrived/started 事件。correction 引用同旅行同活动的原事件，用 corrected_kind 替换有效动作，`void` 作废；重算后的完整序列仍须合法，原事件保留。发生时间须携带时区，记录顺序由服务端时间确定。进度成功使 progress_version 加一并失效旧任务，不自动出发/结束，不修改素材和兴趣。

读取按实际进度和时间标注跳过、错过与延误。同一天内，有效 arrived/completed 事件取最晚 occurred_at；该活动之后仍为 pending、且计划开始早于该时刻的所有活动均标 previous_ran_late，可跨过已跳过的活动，已跳过的活动不标延误。更正或 void 后按有效事件重新计算。当前时间可通过 `itinerary.view.current_time` 依赖替换；不修改正式内容，也不进行 S10 重排。

当前正式版本会一次批量查询待进行活动引用的资料。场次撤回、替代或明确取消时标 `session_withdrawn`。景点、门店、菜品的目录项下架或对应资料撤回时标 `item_withdrawn`。历史版本沿用原有进度和时间标注。

## 途中重排与冲突协商（S10）

`POST /api/v2/trips/{id}/planning-jobs` 支持 `replan` 和 `alternative`。重排须已有正式版本，`scope.dates` 为旅行内不早于今天的连续日期；包含今天时必须提供 `scope.anchor.time` 和地点 ID 或带坐标系的经纬度。只为范围内剩余目标准备资料，保留完成、跳过、进行中记录、预约、住宿边界和范围外日期；跳过必去仍需另排，新实例使用 `#r<n>`。一个已确认的活动在新资料里可能对应多个候选（景点每段营业时间各一个，园内演出随每段入园各一份，菜和门店按门店、营业规则、餐段各一个），重排时每天只由最相近的一个沿用原编号：编号本来就相同的优先，其次是所在园区相同，再按门店、营业规则、餐段相同的多少；某个候选本来就带着的编号不会再给别的候选。已约活动的原时间与编号无关：范围内未完成的已约活动，原行程里那一项的开始和结束时间锁在同日同项目的候选上；演出场次不改自己的时间，只留原行程里那一场（同一场次编号，开演和结束时间也都没变），同一时段的其他场次（如别的舞台）不算；有门店的（菜、门店）只留原行程里实际选中的那家店的候选（按原行程那一项记下的门店，不从编号反推）。一个都不剩时报 `committed_activity_unavailable`（need_facts）。排不进就报冲突，不挪动；复核和确认时也核对已约活动的开始、结束时间、门店和场次没变；游客要求多待一会时，结束时间随之后延。已约场次和首次规划一样，按日期和场次排。候选 `diff` 返回新增、移除、跨日、时间、费用和软目标取舍。确认沿用正式确认接口，进度、输入或锚点变化后拒绝旧候选。

改期时，移出旅行范围的日期只保留有有效到达、开始、完成或跳过记录的活动及原排程时段。其余活动按新日期重排，旧日期原计划的转场、过夜和相应估价从候选移除，已支付费用仍按原记录核算。明确修改休息条件后，未发生的休息按新条件生成，已记录进度的休息继续保留。

LD2（用户 2026-12-19 同意）途中修改或改条件触发 `replan` 时，只在入住日和次日都属于新行程且都在 `scope.dates` 内时补推荐。游客已选、已订或上次确认的系统推荐住宿直接沿用，不再查酒店。试排和正式排程在准备快照的 `scope.overnight_nights` 中纳入本次待推荐的晚次，保持任务原始范围和范围外日期不变。试排预算计入沿用的费用，去掉同晚旧估价，也不计试排时暂用旅行起终点、之后会被住宿替换的两段转场。按入住日期记过住宿付款的晚上不另挑酒店，提示游客选择或填写已订的那家。补齐资料后继续或换方案的任务只要带着重排范围，也按同样的范围处理。选定后用新住宿衔接当天终点与次日起点，新报价只计一次。上一版行程没有、这次重新纳入的已有住宿（例如缩短后又延长）同样计入费用。

LR1（用户 2026-12-19 同意）`freeze_context` 记下与范围校验同源的 `today`。`changed_stays` 找出现在住处和当前正式版本里位置不同（以各天 `overnight` 为准，那天没有时看准备快照）（按地点 ID，否则按换算到 GCJ-02 的坐标，再否则按名称；或原来没有这晚）的晚上：范围内的日子在这些晚上不再强制沿用原起终点，改用现在的住处，`merge_days` 也换上现在的住宿。加上 `priced=True` 时报价或预订状态变化也算，这些晚上的住宿费按现在的报价重算并计入 `diff` 的费用变化，范围外保留的那天也由 `kept_day` 换上现在的住宿卡（`check_preserved` 按同样的结果比较）。范围外、不早于 `today` 的未退出日期，如果当晚或（不是今天时）前一晚换过住处，`lodging_mismatch` 报 `protected_day_lodging_mismatch`：候选复核和确认时不能确认，冲突试算不标 `verified_feasible`，界面提示游客说出现在的位置或把那天一起重排。没有 `base_preparation` 或 `today` 的旧上下文不做这项判断。

已证明冲突时，`GET /api/v2/conflict-reports/{id}` 返回确定性调整提议和验证状态。策略默认每类最多 3 条、合计最多 10 条，每份报告最多 6 个隔离 `trial` 任务；试算复用冻结事实和交通依据，沿用引擎时限，不修改条件、素材或兴趣快照。试算候选始终为 `draft`，不可确认；缺硬预算费用时只能标为缺资料。试算不会覆盖工作区的实际规划任务。

接受仍走提议确认接口，可携带 `combine_with`；组合返回“组合未单独验证”。业务服务核对报告的输入、进度、住宿、事实和锚点后，原子应用明确差异并自动创建新的规划任务，正式路线仍需另行确认。增加一天后先尝试推荐新增一晚的住宿，无法推荐时请游客补选，已有三天不提供增加第四天。引擎通过 `planner.capabilities()` 声明支持能力，缺少本次模式或硬条件时以 `capability_not_supported` 失败。

## 对话重排与覆盖例外（S13）

方案页用 `POST /api/v2/trips/{trip_id}/adjustments` 调整素材篮中的一站，沿用旅行鉴权和 CSRF。`remove` 只传 `item_id` 和 `expected_revision`，`period` 另传 `morning`、`afternoon` 或 `evening`，可附行程内 `date`。这两项的 `expected_revision` 取 `basket_revision`。`free_time` 用于空闲时段推荐的“加入并重新安排”：传行程内 `date` 和那段空闲的 `start`、`end`（`HH:MM`，`end` 可为 `24:00`），不在素材篮的目标以想去加入，已在篮中的保留原等级和顺位，并存为当天这段时间开始的时段偏好；取 `basket_revision`，正式行程同样自动确认兴趣后只重排受影响日期；已过去的时段返回 422。调整不会顺带确认素材篮里没确认的改动：除删站时要删的项外，素材篮还有没确认的改动就返回 409 `basket_unconfirmed`，请游客先去素材篮确认兴趣。`move_day` 传目标 `date`，`duration` 传停留总分钟数 `minutes`（10–600），这两项取 `requirement_revision`。版本过期返回 409 和 `current_revision`。

例如 `{"op":"duration","item_id":"place:park","minutes":90,"expected_revision":4}` 返回 `{"applied":"已把龙亭的停留时长改为90分钟，正在重新安排。","job_id":"cf02a7e0-e6a1-4179-a35a-45fd60276a7f"}`（示意）。预览阶段生成整份新候选，正式行程只重排受影响的剩余日期，改时段按软偏好处理。删站同时清理该站的挪天和时长条件。若删光预览的参与目标或今天仍缺当前位置，回执说明下一步，未建任务时 `job_id` 为 `null`。[页面与对话对照用例](tests/test_stop_adjustments.py)

AgentResult 的 `replan_request` 支持 `dates` 或 `day_refs`（`today` / `tomorrow` / `day:N`）、`stay_extension` 和 `walking="reduce"`，均须当前原话依据。Workflow 按上海时区与旅行日期换算范围，以服务器时钟和进行中活动地点、最新进度位置确定今天的锚点；缺位置只发问题卡。首日已确认、尚未到出发时刻且起点不固定时，今天的重排不要锚点，仍从当天出发时刻、首个景点开始，不发问题卡。卡片回答只补重排范围或锚点，不覆盖旅行日期或总起点。时间修改须先保存所选日期的 `day_windows.overrides`，再按 turn_id 幂等创建任务。`stay_extensions` 冻结在任务输入 `context.replan`；少走路只优化所选日期，距离未知时保留未知，公里数变化见 `candidate.diff.walking_change`。

`POST /api/v2/trips/{id}/coverage-exceptions` 接受 `{group, interest_snapshot_id, source_job_id, idempotency_key, provenance}`。来源任务须明确报告该组未覆盖，兴趣快照须为当前版本；仍有 must 时返回 `422 must_items_remain` 和 `blocking_must_items`。成功只记录例外，不启动任务；相同键返回原记录。任务冻结 active 且匹配当前兴趣的例外，独立复核只跳过对应组的最低覆盖，所有 must 仍须满足。兴趣变动后旧例外不再适用；覆盖修订变化会使旧任务、候选和确认请求失效。

候选与任务结果附 `coverage_exception_offer` / `coverage_exception_offers`；前端明确接受后显示“已记录，可重新生成”，再点击生成新任务。小汴梁的 `coverage_exception` 只形成提议，接受仍走提议按钮；“可以”不接受提议或确认候选。迁移为 `0013_scoped_replan`，新浏览器用例 `frontend/tests/v2/coverage-exception.spec.ts` 留给 Claude 本机执行。

## 外部查询（S8）

仅从进程环境读取配置，不加载 `.env`：`AMAP_WEB_SERVICE_KEY`、`QWEATHER_API_KEY`、`QWEATHER_API_HOST`（主机名或 `https://主机名/`，不接受 HTTP、路径、端口及用户信息）、`QWEATHER_ENABLED`、`FLYAI_API_KEY`、`FLYAI_ENABLED`、`FLYAI_CLI_PATH`（相对路径按仓库根目录解析，绝对路径原样使用）。两个 enabled 开关默认关闭；`BL_AMAP_QPS` 默认 3，`BL_PROVIDER_TIMEOUT_SECONDS` 默认 8 秒。FlyAI 固定 12 秒超时，运行环境只显式传入 PATH 和 FLYAI_API_KEY，系统可能自行补充平台环境变量。

以下查询均返回 `ProviderResult`，只追加外部快照，不写公共资料、旅行条件或预订：

| 路径（GET，前缀 `/api/v2/providers`） | 参数 |
| --- | --- |
| `/route` | `from_place_id`、`to_place_id`、`mode=walk/drive/taxi/transit`、`date=YYYY-MM-DD`、`time=HH:MM` |
| `/poi` | `keywords`；固定开封，最多 10 个候选 |
| `/regeo` | GCJ-02 的 `lon`、`lat`；`data` 含 `formatted_address` 和可用的 `nearest_poi`（`name`、`poi_id`） |
| `/weather` | `place_id`、`date=YYYY-MM-DD` |
| `/hotels` | `check_in`、`check_out`、`adults`、可选 `max_price`（人民币元） |

迁移 `0006_provider_snapshots` 新建快照表，`0014_amap_regeo` 增加逆地理编码能力。数据库触发器禁止修改快照，只允许在清理对应行程时删除其私有记录。仅复用同缓存键、未过期的 ok/empty；命中返回原 snapshot_id、获取时间及 `from_cache=true`，不追加。规划、省力模式和 `/providers/route` 可跨行程复用两端均为共用地点的路段（`/providers/route` 只接受目录地点）。共用地点是目录地点，以及行程起点、终点或某晚住处选的高德车站“开封北站”（B017A0N31O）、“开封站”（B017A00TFZ）：来源须为高德地点，编号和坐标都与代码里固定的值完全一致；出站口等其他高德地点和地图选点仍归本行程。规划会把同一坐标的地点当成同一处，所以同一行程里（起终点、各晚住处，途中重排时还有原行程和当前位置）只要另有地点落在车站坐标上，这个行程里该车站就不共用；规划和省力模式按同一份整趟行程判断。共用路段按有方向的地点对和方式查找，取公共及本行程可见记录中最新一条。公共快照不保存游客日期和出发分钟，删除行程后保留。共用路段步行缓存 30 天，驾车和打车缓存 7 天；本行程私有路段步行缓存 7 天，驾车和打车缓存 1 天。`cd server && ../.venv/bin/python -m scripts.prefill_routes` 可提前补查已发布资料地点和这两个车站点之间的有向路段（资料库里本来就有这两个车站地点、坐标相同：已发布地点里只要有坐标按 6 位小数与车站点相同的，就不再另加这个车站点，免得地点重复计数、多查车站到自己的路程）：全部查 taxi，直线距离不超过 3 公里的再查 walk；距到期超过 1 天的有效公共快照跳过；先查从未查过的，再按上次查询先后刷新。撤回和草稿地点的坐标不发给高德。有游客在规划时先让路，等待后每次发送前（含重试）再核对两端资料地点仍已发布、坐标未变（车站点固定，不核对）、期间无人查好，否则跳过。停止条件：当天高德总查询（按快照表计数，含游客规划，另加本次未落库的失败请求；让路后和每 200 次重新计数）到 `--daily-budget`（默认 15000，11-30 单日 21,506 次未触发配额）、当地时间到 `--stop-at`（默认 17:00，让路等待中也检查）时暂停，剩下的下次再查；从未查过的路段每天换一种顺序，免得一处总失败的地点每次都挡在最前；`--max-queries`（默认 12000，含限流重试）、日配额错误、连续 20 次失败或实际发出的请求没有一次成功时以非零退出。服务器上的 `bianliang-routes.timer` 每天北京时间 14:30 执行，错过不补跑，避开早晚高峰；打车耗时由查询时刻的路况决定。

共用路段的公交按白天常规（06:00 起至 19:00 前）和晚间（其余时间）分别缓存 7 天。只在请求高德时使用东八区当天的 10:00 或 20:00。公交耗时按常规时段估算，发车以现场为准。涉及游客坐标、地图选点或其他高德 POI（含车站出站口、进站口和公交站）的路段仅归本行程，私用公交按出行日期和向下取整的半小时时刻缓存 1 天。规划查询失败记录也归本行程，随行程删除。无行程的公开路程查询（步行、驾车、打车、公交）失败不落库。POI 和逆地理编码缓存 1 天，天气 3 小时，酒店 3 分钟。路线和逆地理查询坐标保留 6 位，天气坐标保留 2 位。

路线 `data.modes` 保存各方式分钟、米数、计价单位和快照引用，含“参考估计”说明。缺价保留 null/known=false。无可用坐标返回 empty/coordinate_unavailable，S5 中记录对应 transfer 缺口；不以直线距离代替交通。坐标系标签去除首尾空白且不区分大小写；WGS84 本地转 GCJ02，其他坐标系不查询。旧资料导入统一写小写，未知标签写 unknown 并将原值保存在 unresolved_refs 和原始快照中。公交按人、打车按车计价，驾车的完整费用仍未知。

S5 以当日时间窗起点作为各地点对的参考出发时刻（`source_ref.departure_basis=day_window_start`），保留估时及失败引用，选最快的可用方式。用时相同时优先步行，其他方式打平时按游客填写顺序选择。直线距离超过 3 公里且允许打车或驾车时先省去步行查询，低于 1 公里且允许步行时先省去公交查询。保留的方式均无估时时补查一次省去的方式，两次都无估时才记缺口。仅作为同一个餐次的系统补餐候选的两个地点之间不查路程，不生成缺口。两个地点上的活动都只是同一项（如同一道菜的不同门店）的候选时，最多只会选其中一处，彼此之间也不查路程。篮子里的一道菜当天能去的店多于 `POLICY.basket_dish_vendor_limit`（5）家时，首轮只保留插进当天锚点（固定的起终点、篮子里的景点和店，通过分日安排或预约锁定在别的日子的项目不算；一个锚点都没有时用鼓楼一带参考点 `KAIFENG_CENTER_GCJ02`）之间多绕直线距离最少的几家，并在 assumptions 中记 `basket_dish_vendors_pruned`。途中重排时原行程里这道菜所在的店一定保留。筛过店后结果不是可确认的行程时（要游客补住宿等信息、缺资料、某顿饭找不到能用的店、求解器已证明排不出或复核不过；还没找到方案的除外），不筛店重排一次，结果和不筛店时一样（最顺路的几家可能都超预算、走得太远、和已订场次撞上、配上推荐酒店超预算，或选中的店缺价碰上硬预算），系统推荐的住宿也按全部门店重挑，按第二轮输入冻结并复核（总纲第 6 节，VP1）。打车按高德估时加 5 分钟等车参与比较和排程，选中时记录 `source_ref.taxi_wait_min`，时间线据此显示等车时间。打车和自驾段另记 `peak_extra_min`（车程的一半，向上取整）：出发时刻（上一站或其后休息结束）在 17:00–19:00 时，求解、逐日枚举和复核都多留 `min(peak_extra_min, 19:00 − 出发时刻)` 分钟，评分里的路程仍按原分钟数，多留部分只体现为更晚到达；行程每天 `transfers` 的 `estimate.minutes` 含多留，并带 `peak_added_min`，时间线显示“晚高峰多留 N 分钟”。没有这个字段的旧冻结输入不多留（总纲第 4 节，PK1）。高德快照、资料问答和车费沿用原值。drive/taxi 共用一次请求。联网查高德前检查取消并续租，限流重试时继续检查；命中缓存时由路段进度上报检查取消并续租（每 10 段或超过 5 秒）；同一 park_visit 内不查询外部交通。补餐每顿最多 5 家，按与已选景区/门店及固定起终点的最小直线距离排序（没有锚点时按鼓楼一带参考点）、无坐标在后、vendor_id 破同序；只作候选筛选，并在 assumptions 中说明。起终点反向地点对不查，缺口按五字段去重。

天气缺字段保留 null，不推断停演。酒店 `data.hotels` 保留展示起价、可解析的人民币分、经纬度和评分；`booked=false`、`occupancy_verified=false`。人数进入查询依据和缓存键，当前官方 CLI 参数不证明人数适配，也不锁定库存。

由 Claude 在配置真实凭据、迁移目标库后执行联调（当前实现仅用 MockTransport 和假 CLI 验证）：

```sh
cd server
../.venv/bin/python -m bianliang.providers.live_check
../.venv/bin/python -m bianliang.providers.live_check --skip-hotels
```

命令读取库中“清明上河园”和“开封府”的实际坐标，分别查询步行、公交、开封北站 POI、今日天气及明日入住/后日离店/2 人酒店。只打印 provider、capability、status、from_cache、数字摘要和 reason（优先 error.code，其次 data.reason，无原因时为 `-`）；未配置的项继续下一项。无坐标明确返回缺口，不补造测试坐标。真实密钥权限、上游当前响应及真实业务适用性仍须本命令联调验收。

### 多日住宿推荐（S15）

首次规划和重排都按缺住宿的夜晚只读查询飞猪，试排后按当日末站和次日首站的位置推荐，再用推荐的住宿重新排程。候选须有市区可用坐标及 `price_minor`。未标注坐标系的飞猪坐标按 `gcj02` 使用，`coordinate_basis` 为“飞猪坐标与高德 POI 实测一致（2026-11-18，偏差 ≤12 米）”。

预算计入住宿时，先扣除已知待付费用，再为后续待推荐的每晚预留最低报价。若当晚所有可用酒店均超预算，停止推荐该晚并返回 `need_user_info`，不放宽预算。`GET /api/v2/planning-jobs/{job_id}` 的 `result_ref.gaps` 和 `result_ref.needs` 在该晚的 `overnights_required` 缺口中返回 `lodging_reason="hotel_over_budget"`、`cheapest_minor`（最低每晚报价，分）、`shortfall_minor`（最低报价减去当晚可用金额，向上取整到元后换回分）和 `message`。可用金额为负时仍按原值相减。两项金额在提示中都向上取整到元。试排没有排出结果（费用里缺门票等必付项）时只说明超预算，不带这两项金额。没有接入酒店查询（`hotels=None`）时仍按原流程列出缺住宿的日期。[住宿与重排回归用例](tests/test_system_lodging.py)

可解析的展示价按单间夜作为参考估计计入预算，候选 `quote.price_basis` 为 `display_reference`，住宿卡显示“参考价 ¥154 / 晚（飞猪展示价，以预订页为准）”。预算汇总在待付估计含此类住宿费用时说明来源。无价格不参与选取。同行人数进入查询参数及快照，房型容量和最终成交价以预订页为准。确认方案后保存住宿选择、价格依据及快照引用，预订状态保持未预订。

Claude 可在已迁移的隔离库及现有飞猪进程环境中执行以下探针。省略 `--night` 时查明晚，也可传入未来日期。输出包含快照 ID、可采用候选数及降级原因。

```sh
cd server
../.venv/bin/python -m bianliang.providers.live_check --hotels-only --adults 2
```

可用候选大于零时，用同夜、双日行程验证预览的住宿卡、跨日接续、改选后重新生成和确认后的未预订状态。前端合成用例可用 `cd frontend && npm run test:e2e:v2 -- multiday.spec.ts -g S15` 运行，包含 390px 视口。

## 地点确认（F5）

`GET /api/v2/maps/config` 返回 JS API 2.0 的公开浏览器 Key 和同站 `service_host`。进程环境中的 `AMAP_JS_KEY` 与 `AMAP_JS_SECURITY_CODE` 须为 32 位十六进制字符串，JS Key 须与 `AMAP_WEB_SERVICE_KEY` 不同。`GET /api/v2/maps/_AMapService/{path}` 仅转发白名单路径，在服务端追加安全密钥，校验同站请求，按进程与客户端 IP 每分钟限 120 次。未配置时，有 GCJ-02 坐标的地点可在高德地图中打开确认。

起终点和住宿 `Endpoint` 支持可选 `address`、`poi_id`、`source`。`catalog` 需要 `place_id`，`amap_poi` 需要 `poi_id` 和 GCJ-02 经纬度，`map_pick` 需要 GCJ-02 经纬度。旧值可省略这三个字段。起点、终点也可以存 `state="unlimited"`：起点不固定即从首个景点开始游玩，终点不固定即在最后一个景点结束；规划用零分钟、不查高德、不计费的内部端点代替，每天视图里对应的 `start`/`end` 为 null，也不列这一段；`unset` 仍算缺项（总纲 v1.16，SP1）。只有名字、既没有 `place_id` 也没有经纬度的起终点（如对话里说的“从开封站出发”）照常保存，但仍计入 `missing_key_requirements`，不能开始规划；条件页、对话卡片和省力模式卡片把这个名字填进搜索框、先列目录地点，用户点“搜索高德地点”或改了搜索词（输入法组词完成后才算）才查高德，选定位置后才算填好；对话卡片里没选定位置的起终点不算答案，只有它时“保存答案”不可点。省力模式卡片不沿用这类起终点，也不自动改成从第一站出发或回到起点：卡片 `inputs.start_point`、`inputs.end_point` 传选定的地点，或明确传 `"first_stop"`（从首个景点开始游玩）、`"same"`，否则 `can_submit` 为 false。`"first_stop"` 提交为起点 `state="unlimited"`；`"same"` 在起点是具体地点时回到起点，起点不固定时提交为终点 `state="unlimited"`（在最后一个景点结束）；起点是具体地点时也可传 `"last_stop"`，终点提交为 `unlimited`。`"same"` 可以和 `arrive_by` 一起传，但只在起点是具体地点时；起点不固定时页面不传 `"same"`，要另选终点。卡片响应里不固定的一端 `start_point`/`end_point` 为 null，`start_label`/`end_label` 给出对应说法。页面勾了“赶时间回去”而卡片还没有最晚到达，或刚改的条件预览失败（输入框已是新值、卡片仍是旧的）时，不能生成；这次修改会带进下一次预览，改好并预览成功后恢复。多日行程前几天的终点是当晚住处，`arrive_by` 只能设在行程最后一天，否则报 `arrive_by_last_day_only`。地点提示与逆地理地址用于位置确认，不构成公共资料核验。

## 资料维护与补齐续接（S11）

在仓库根目录执行 `PYTHONPATH=server .venv/bin/python server/scripts/catalog_coverage.py`，可按 `BL_DATABASE_URL` 只读检查未来 31 天。也可以在命令末尾指定多个 `YYYY-MM-DD`。输出统计可估普通入园费的地点、有营业时段和人均价的门店、有供应依据的菜品及有明确起止和舞台的节目。每个检查日列出已知闭馆的地点、开放时段待核的地点、缺门票估价的开放地点，以及缺供应或餐费依据的菜品。相邻检查日期间失去覆盖的对象列出名称，便于在规则到期前复核。

游客在景点或节目详情切换日期时，`dated_ticket_notes` 显示有已发布来源且只适用于该日的票价说明。`display_only` 用于展示渠道的分区报价，预算只读取 `reference` 价格。演出的日期与起止时刻由 `show_sessions` 提供。[本轮采集与复测](../data/v2-patches/20261126-tourist-facts/verification.json)

维护入口使用独立的 `X-BL-Maintainer` 请求头，与进程环境中的 `BL_MAINTAINER_TOKEN` 做常量时间比较。未配置或空值返回 `503 maintenance_disabled`，缺头或不匹配返回 `401 maintainer_required`。账号登录和维护授权相互独立。令牌不写入变更集、响应或日志，`created_by` 固定记录 `development-maintainer`。

以下路径均带 `/api/v2/admin/catalog` 前缀：

| 方法与路径 | 用途 |
| --- | --- |
| `POST /imports` | 上传一个或多个按对象类型分开的 CSV/JSON 文件，返回 draft 变更集 |
| `GET /change-sets`、`GET /change-sets/{id}` | 查询变更集；详情含每条 validation 和 diff |
| `POST /change-sets/{id}/validate` | 保存逐条错误及警告；存在错误保持 draft，仅警告或无问题为 validated |
| `POST /revisions/{change_set_id}/publish` | 只发布 validated；所有内容与修订在同一事务写入，提交后单独重检缺口 |
| `GET /possible-duplicates` | 返回疑似重复分组，不修改资料 |
| `POST /merge` | `{keep: item_id, retire: [item_id], note}`，生成 draft 停用变更集，仍须 validate/publish |

上传支持原始请求体：`Content-Type: text/csv` 或 `application/json`，同时传查询参数 `object_type`，可选 `title`、`source_note`。JSON 是记录数组，或 `{records:[...]}`。多文件用 `multipart/form-data` 的 `files`（单文件也支持 `file`），文件名为对象类型或表名，例如 `places.csv`、`show_session.json`；单类型也可用表单/查询参数 `object_type`。编码为 UTF-8，可带 BOM。CSV 的数组、JSON 对象用 JSON 文本，布尔值用 `true/false`，空单元格或 `null` 保留为空值，数值按对应表字段解析。

支持 `place/program/show_session/opening_rule/regular_opening_rule/regular_show_session/food/vendor/food_supply/price_rule/ticket_product/ticket_coverage/program_ticket_inclusion/place_entrance/catalog_item/source/fact_evidence`。记录字段与表列对应；`program_ticket_inclusion` 须带来源，其中 `ticket_product_id` 为空时对该景区任意有效入园票都生效（如开封府分日间票/夜游票须显式填写适用 `ticket_product_id`，多票种景区录通用记录会给出警告），且同一 `ticket_product_id` 不能同时在 `ticket_coverage` 覆盖某节目又在 `program_ticket_inclusion` 标为 `separate_ticket`。create/update 都是完整记录的语义，必填字段须提供，允许后补的字段留 null 或默认值，update 不采用局部 PATCH 语义。`revision/publish_status/created_at/updated_at` 由发布服务管理，不靠输入推进版本。每条事实可用附加字段 `source_ids:[source_id]`，也可引用已有或同批新增的 `fact_evidence`；来源必须存在或同批新建。source 本身不嵌套引用来源，fact_evidence 自带 source_id，目录项可沿用目标的来源。发布自动建立缺少的来源关联和目录项，不将 unverified 改成 verified。

`regular_show_session` 记录一份来源时间表中的一场，维护契约见[常规场次 schema](../docs/contracts/review-bundle-v2-regular-show.schema.json)。`source_id` 指向发布该时间表的来源，同来源可以登记多个时刻。`starts_time`、`admission_time` 使用北京时间，精确到分钟。星期、有效期及跨年季节与常规营业规则相同。省略 `duration_min` 时沿用节目时长估算链。当天有已发布逐日记录时以逐日为准。整日停演可发布一条 `business_status=cancelled`、三个时刻均空的逐日记录。闭园或来源时间表有冲突时不生成常规场次。可选场次及活动含 `schedule_basis`，常规活动的 `schedule_note` 为“按常规场次安排，出发前核实”。已确认行程保留原时刻，待进行活动在资料变化后可返回 `regular_show_schedule_changed`。

园内普通餐饮设施的人均参考价用 `price_rule` 的 `object_type: facility` 指向现有 `place_facilities.facility_id`，单位为 `person`。不导入餐秀套票为设施人均。候选费用明细用 `in_park_dining` 保留人均范围、设施及价格规则 ID，预计金额取上限乘人数。无可用人均仍为未知。清明上河园样例资料包在 `data/v2-patches/20261128-in-park-dining/`，复用已发布的孙羊正店携程来源 `src_20261126_dining_ctrip_sunyang`。

`regular_opening_rule` 从 `valid_from` 起适用，`valid_to` 为空时长期有效。`weekdays` 按周一到周日使用 1–7，省略时适用全周。可用 `MM-DD` 表示每年重复的季节区间，时刻采用北京时间。跨午夜用 `closes_next_day` 和 `last_entry_next_day` 表示，整段归属开门日。已发布的逐日规则优先，覆盖当天全部常规时段。

2026-11-26 营业资料整理覆盖目录内全部景点、夜游地点与门店。两份盘点按对象保留来源冲突、分餐段和适用期限。平台常规营业作为参考，只有明确休息或取消才登记关闭。[景点与夜游](../data/v2-patches/20261126-scenic-recurring/audit.json) · [餐饮地点与分店](../data/v2-patches/20261126-vendor-recurring/audit.json)

午市和晚市各用一条记录，显式填写不同的正整数 `segment`，例如午市为 1，晚市为 2。省略段号时默认为 1，旧数据和旧快照沿用原义。同一营业日、同一段的来源取保守交集；任一来源标记 `closed: true` 会关闭本段。不同段分别提供可用窗口，校验与发布会拒绝实际重叠的窗口，允许一段关门时另一段开门。整天临时停业可使用逐日停业规则。目录按开门时间返回每段的 `segment`、时刻和来源规则 ID，关闭或时刻待核实的段列在末尾。规划和确认分别核对所用段的完整时窗与来源。[常规营业规则维护包结构](../docs/contracts/review-bundle-v2-regular-opening.schema.json)

每条记录可加 `operation:create|update|withdraw`（默认 create）与 `base_revision`；也可用 `{operation, object_id, base_revision, payload:{...}}`。update/withdraw 必须提供对象当前 base_revision，否则不能发布；发生冲突返回 `409 revision_conflict` 与 objects，整批回滚。withdraw 的 payload 通常为 `{}`，地点合并可含 `superseded_by`；它只停用，不删除。ticket_coverage 的 object_id 是三项主键的紧凑 JSON 数组字符串，例如 `["ticket","program","show"]`；普通记录可自动由主键计算。fact_evidence 的 object_id 是 evidence_id 的十进制字符串。

迁移链为 `0008_itinerary` → `0010_maintenance` → `0009_assistant`。`0010_maintenance` 新增草稿表，补齐目录项、票务覆盖及证据行的 revision/publish_status，并让 `content_revisions` 以 `origin=maintenance` 保存 before_snapshot、发布后 snapshot 及 change_set_id。停用目标会停用对应目录项；旧候选/正式版本的冻结依据保留，历史修订可通过内容服务读取，旧候选确认会因 revision 变化返回 facts_changed。

发布提交后的重检检查对象、日期与字段相关的 open 缺口。重放同一发布时，也会复查上次由它标记 resolved 的缺口。重检只读公共资料，不调用外部服务或创建规划任务。营业时段按缺口指定的门店和日期核对。同一道菜有其他门店可选时，原店缺时段仍可作为提示保留。场次、营业时段、供应关系的判断与 S5 共用，必须有可用来源。场次有当天带来源的开演时间后，缺失的散场时间按规划时长规则处理。未满足时在 resolution 记录 checked、原因及发布对象版本，满足时记 resolved。价格缺口仍要求非空金额、币种、计价单位和有效来源，票务与预算核算见 S9。

旅行视图增加 `facts_resume:{state,resolved,open_blocking,job_id}`，仅统计最新一个 need_facts 任务的缺口；部分解决为 partial，全部阻塞项解决为 ready，界面可显示“资料已补齐，可继续生成”。点击时提交 `POST /api/v2/trips/{id}/planning-jobs`，body 为 `{kind:"resume_after_facts",idempotency_key,resume_of_job_id}`。服务核对最新兴趣、条件、正式基准与进度，仍缺阻塞性用户决定返回 422 及 reasons，否则新建输入快照和任务并通过 retry_of_job_id 保留关系。票价的人群构成提示可跳过，未选住宿按首次规划流程查询。执行时重新冻结有效事实；旧任务中已不适用的缺口标为 not_applicable，旧候选不恢复。仍需预览和明确确认才能发布正式行程。

## v2 前端（F1）

前端入口位于 `frontend/src/v2/`。在 `frontend/` 下运行 `npm run dev`，默认使用 5178 端口并将 `/api/v2` 代理至本地 8027 端口。构建和浏览器测试命令如下。

```sh
npm run build
npm run test:e2e
```

v2 验收会创建独立临时 PostgreSQL 库、执行全部迁移并导入已有资料，结束后删除该库。仅验证非浏览器用例时，在测试命令后追加 `-- core.spec.ts render.spec.ts api.spec.ts`。

本机 Playwright 自带浏览器版本不匹配时，用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` 指向系统 Chrome，例如 macOS：

```sh
PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" npm run test:e2e
```
## 小汴梁与业务 Workflow（S7、A1）

A1 按规划前提使用的缺口清单依次补时间和人数、出发与交通、吃饭和预算，其余必填字段进入兜底组。模型上下文含 `missing_key_requirements` 和 `next_gap_group`。出发前答完对话卡片，`POST /questions/{question_id}/answers` 返回待答的 `next_question`，或条件齐全后的 `next_step` 与持久化消息 ID `follow_up_message_id`。`next_step.action` 为 `confirm_interests` 或 `generate_plan`，对应素材篮和现有规划接口。规划前提只差兴趣或必填条件时，对话用 `next_step` 提示操作，诊断仍保留结构化原因。纯页面填写沿用条件接口，途中重排沿用专用卡片。

迁移 `0009_assistant` 保存会话、消息、运行状态、只追加的 Agent 轮次及兴趣/条件提议；问题通过 UUID 外键关联会话。`assistant/agent.py` 仅依赖结构化契约、模型客户端和有界只读循环，写入由 `workflow/` 核对后调用 S2–S6 服务。每条消息和返回前都重读业务状态，插问期间任务完成会直接返回最新候选或缺口。

初始模型上下文的 `basket` 读取当前有效素材篮的游客手写备注，空备注省略 `note`，超出 200 字只传前 200 字及省略号。备注不写进兴趣快照、`trip_state` 工具结果或输入审计摘要，素材篮接口继续返回原文；游客确认备注里的时段后，写入的是时段偏好而不是备注（见 NT1）。`recent_messages` 是同会话当前消息之前的最近 16 条，按时间正序发送，当前消息单独在 `current_message` 中。D30 的 `scripts.assistant_gaps` 及资料周报附上疑似引用前文的轮次，按该窗口回算位置，两端摘录沿用脱敏。无法唯一定位被引用消息时标为需人工看，不评判回答对错。

M1c 在应用本轮修改前取当前有效素材篮的备注。模型输出（兴趣对象、对象键条件、关联组前提）、本轮工具的 `item_id`、当前消息中的目录名称任一命中时，工作流可在 `outcome_lines` 末尾附加提示，同步计入 `display_text`，不改变业务写入。可见回答已有关键片段时不再附加，同会话已附加过的对象和原备注不再附加，每轮最多两条，按素材篮顺序。`agent_turns.applied.basket_note_reminders` 记录实际附加的对象、原因与备注指纹，不另外保存一份原文。

条件修改的原话优先核对当前消息。仅命中上述窗口内的游客原话时，合规的 `requirement_changes` 进入待接受提议，不直接保存。提议沿用 `relax_requirement` 的条件确认路径，`payload.quote_turn="history"` 和 `payload.message_id` 标记最近一条命中的游客消息，回执展示引用片段。接受时沿用版本检查。同一轮有当前原话支持的普通条件仍可直接保存。助手消息、窗口外消息不作条件依据，兴趣动作、预算口径卡片、对话重排请求和重排卡片作答、覆盖例外都不使用这种历史引用。

M2 的步行上限在保存或生成历史提议前核对游客原话。没有明确的数字加距离单位时（步数不算），不保存数值也不生成提议，复用 S3 问题卡给出 2 / 3 / 5 公里和不限，有同字段待答卡时沿用。卡片回执引用顾虑，作答有值按 `soft` 保存，不限保存为 `state="unlimited"`（无数值、无强度）。游客直接说出距离时，有明确硬性表达才采用 `hard`，否则采用 `soft`。同轮节奏仍独立处理，途中按日期少走路的 `replan_request.walking="reduce"` 不变。

TN1 的同行情况按行程保存，独立于条件和规划版本。小汴梁每轮收到该行程当前的 `{note_id,text}`，不受最近消息窗口影响，也不带 `quote`。新增和删除只用当前消息的原话核对，先删后加，逐条拒绝，不影响其他变更。每轮最多新增 3 条，每趟最多 20 条。回执用 `traveler_note_added` / `traveler_note_removed`（含 `note_id`、`note_text`、`text`）及 `traveler_note_not_applied`（含 `reason`、`text`）。删除标签不改写历史对话，但后续上下文不再含该标签。删除行程和注销预览都返回 `traveler_note_count`。
TM1 将游客明说的地点日期或时段存为 `expression.timing` 软偏好，并在保存回执里列出。DR7 由小汴梁输出 `interest_changes[].timing`，Workflow 只核对依据并换算日期和时段。只有时间摘录可引用上一条游客消息，兴趣动作仍用本轮原话。不合依据的时间项单独丢弃并回执，兴趣照常处理。已有素材用 `add` 加 `priority:null` 时保留等级和顺位。时段确实改变后，最新首次规划已产生未确认候选时自动生成新候选，尚无候选时只保存，正式行程沿用当前调整路径。新任务不发布正式版本。[对话与候选回归](tests/test_assistant_workflow.py) · [正式行程调整回归](tests/test_r1_input_adjustments.py)

NT1 让素材篮备注也能给出时段偏好：素材篮接口在这一项有备注、尚无 `expression.timing` 时返回 `note_timing`，即 `workflow.interest_timing.note_timing` 从备注认出的 `timing`（时段沿用对话的时段窗口）和 `quote`（只取认出的时间原话，如“第二天晚上”）。日期只认第几天（第 1–3 天，定了行程日期时须在范围内，存成第几天，规划时按出发日期换算）、行程范围内唯一的星期或日期，以及写明年份的日期。两个时段、两个日期（含“15、16号”“第一或第二天”“周五、六”这种并列）、写了几点、日期看着像门牌楼号窗口这类编号（如“中山路115号”“15号门”）、备注超过 200 字、同一句（逗号、句号或换行分开）里有否定，“别去”“不想再去”这类否定，或“明天”“今晚”“下周五”“周末”这类相对说法都不给。`note_timing` 只是询问：素材篮页面显示“备注里说想……，按这个时间排？”，游客点“按这个排”后才把 `timing` 写进 `expression.timing`、`quote` 写进 `timing_quote`，只有这段时间原话随偏好进入兴趣快照；原备注仍按既有规则提供给小汴梁。保存请求带 `from_note: true`，后端在行程锁内按此刻的备注和出行日期重认一遍，和页面上看到的不同（备注或日期刚改过）就返回 409 `note_timing_changed`；这一项点下前已在别处改过时也不覆盖。点“不用”后，这次打开的页面里不再问这些时间（切换行程后回来也不问，换账号或退出登录才清掉），不存进浏览器。没写时间的备注仍只给小汴梁参考。[识别回归](tests/test_interest_timing.py) · [接口回归](tests/test_workspace.py) · [页面回归](../frontend/tests/v2/basket-autosave.spec.ts)

只在发送模型的 tool 消息时压缩结果，移除核验元数据、保留业务字段与可用的状态标签，媒体列表替换为计数。`catalog_detail` 的地点详情用 `program_count` 和 `programs_hint` 代替 `programs`，当天节目与场次通过 `sessions_on_date` 按地点查询。应用校验、回答证据和审计仍使用原结果及原有审计规则。[查询回归](tests/test_assistant_loop.py)

以下接口使用当前账号或试排游客身份，前缀均为 `/api/v2`：

| 方法与路径 | 请求与结果 |
| --- | --- |
| `POST /assistant/messages` | `{conversation_id?,trip_id?,event_id,text,channel:"text"\|"voice",page_context?:{route,item_id?,date?}}`；返回回答、实际效果、拒绝原因、当前问题/提议、任务/候选、正式指针、续接状态与确认按钮。相同会话的 `event_id` 重放原结果；尚无会话 ID 的初始事件按 owner/event 去重。已有会话不能改绑另一旅行。 |
| `GET /assistant/conversations/{id}` | 消息列表及按最新业务状态读取的 run。 |
| `GET /trips/{trip_id}/traveler-notes` | 返回该行程当前的同行情况数组，按创建顺序排列。 |
| `POST /trips/{trip_id}/traveler-notes` | `{text}`，成功 `201` 返回记录，`source="manual"`，`quote` 和 `source_message_id` 为 `null`。重复或满 20 条为 `409 traveler_note_duplicate` / `traveler_note_limit`，正文不合法为 `422`。 |
| `DELETE /trips/{trip_id}/traveler-notes/{note_id}` | 成功 `204`，无此行程为 `404 trip_not_found`，行程内无此条为 `404 traveler_note_not_found`。 |
| `POST /trips/{trip_id}/proposals/{proposal_id}/confirm` | `{idempotency_key,expected_basket_revision,expected_interest_snapshot_id,expected_requirement_revision}`；版本不符为 `409 proposal_stale`，组前提不成立/未明为 `409 premise_not_satisfied`。接受兴趣只生成上一快照加已接受差异的新快照；其他素材修改仍待确认。 |
| `POST /speech/transcriptions` | multipart `file`；16 kHz、单声道、16 位 PCM WAV，最长 60 秒、最大 2 MiB；只返回 `{text}`，不调用 Workflow、不写业务表。未配置为 `503 speech_not_configured`。 |

F41 起，当前消息中有原话依据、通过校验且不属于前提组的加入、移除、改档和采用候补会在同一事务中保存。一轮兴趣修改共用一次快照写入，返回 `applied.kind=interest`；结果行用 `kind=saved` 和 `action=view_basket` 指向素材篮。带前提组的修改仍等待接受。两条写入路径按相同规则保留原话与时间依据，并生成影响正式行程的调整任务。

已有未确认候选时，对话实际改动条件或兴趣会用本轮 `turn_id` 创建一次首次规划任务。自动建任务失败记录为 `rejected.kind=auto_replan`，回执仍展示已保存的条件和待补卡片。对话休息时段须有原话中的钟点或时段边界与时长。指定某天的上午、下午或晚上自由活动时，保存该日的 `day_windows` 覆盖。字段值结构见[条件契约](../docs/contracts/requirements-v2.schema.json)，会话覆盖见 `tests/test_assistant_workflow.py`。

时段口径见[对话理解总纲第 6 节](../docs/DIALOG_RULES.md)，由 `bianliang/time_words.py` 统一维护。旧入口保留各自的原话识别范围，固定用例见 `tests/test_time_words.py`。

`is_partial` 标记仍有其他素材修改待确认。直接写入和接受提议都只把当次差异并入原兴趣快照；完整兴趣确认采用当前素材篮。部分快照不占同素材版本的完整确认唯一索引。重放消息或提议回执不会重复写入。正式行程经 S6 候选确认接口发布。

消息返回 `outcome_lines:[{kind:"saved"|"proposal"|"question"|"not_applied"|"confirmation_required",text}]`，Workflow 用全部注册字段及提议类型的中文模板列出已保存条件、待接受提议、问题和未采用原因。`answer.basis` 默认 tools，此时 evidence 须非空且全部为有效工具索引；none 仅供不含事实的追问、寒暄和引导，可无 evidence。`answer.text` 仅在用户意图含 question、只有 smalltalk 或存在 clarifications 时展示，纯修改、兴趣和规划请求隐藏模型文本；`display_text` 按“允许展示的回答 + 空行 + 结果行”组合，会话历史保存该展示文本。存在可确认候选或正式版本，或本轮含 feedback 且 applied 为空时，追加“这条消息没有确认任何内容。确认方案请点「确认这个方案」；接受提议请点对应按钮。”，确认操作信息仍在 `confirmation_buttons`。提示词将同意、认可和就这样归为 feedback，禁止模型文字陈述已确认、已保存、已提交或已预订。模型原始输出仍保留在诊断中。

模型配置仅从进程环境读取 `TOURISM_LLM_BASE_URL`（OpenAI 兼容 API 根路径，如以 `/v1` 结尾）、`TOURISM_LLM_API_KEY`、`TOURISM_LLM_MODEL`，Workflow 单次调用超时为剩余预算与 20 秒的较小值；超时后剩余至少 15 秒时同一请求重试一次，`model_calls[].retry` 标识重试，并记录 `timeout_seconds`。一句话的总时限默认 40 秒，可用 `TOURISM_LLM_TURN_BUDGET` 调整（10–90 秒）；首字等待默认 8 秒，可用 `TOURISM_LLM_FIRST_TOKEN_TIMEOUT` 调整（1–30 秒）。两者只在第三方中转站等慢通道上放宽（2026-12-02 用户同意：首字 30、单句 60）。`TOURISM_LLM_THINKING` 默认 `off`：Qwen 系列发送 `enable_thinking:false`，`kimi-k2.6` 发送 `thinking:{type:"disabled"}`；设置 `on` 时省略这些字段。最终输出允许 JSON 围栏或前后说明文字，仅提取首个完整对象，不修补业务语义；一次修复请求禁用工具并发送 `response_format:{type:"json_object"}`，其他请求不发送此字段。`requirement_schema` 从 S3 字段注册模型生成逐行形状和经过校验的示例。

最终结果在本轮零工具调用、含 question 意图且 answer.basis=none 时，执行层最多提醒一次先查询（`nudge:"query_first"`）；非事实问题可原样再次输出。Workflow 在循环结束前调用不写库的预校验，发现 malformed_item、无效/未发布目标、组引用、S3 字段值或前提问题时，将仅含类别、序号、原因与 loc/S3 reason 的清单反馈一次（`repair:"prevalidate"`），修正时仍可查询；再次不合格的条目按原规则拒绝。提醒、格式修复和预校验修正各占一次调用额度，并共享原有耗时预算；`agent_turns.usage.corrections` 保存触发记录，dump 中的 model_calls 保存对应调用标记。

`time_not_in_quote` / `rest_time_not_in_quote` 仅影响对应时间项，不请求模型修正。单日留空的日期可先核对原话，但 `day_windows.overrides` 仍只能保存到已填写的行程日期内。独立的留空条件若缺出行日期，仅发日期卡，不暂存当天覆盖项。安排卡的模型时段需有原话用词依据，具体钟点按原表换算。

解析模型输出的列表条目时忽略条目本层值为 `null` 的未知键，其他未知键仍拒绝该条目。

`interest_changes.item_id`、`groups.premise.item_id`、`session_preferences` 的 key 必须有本轮依据：工具返回的数据，或上下文中的兴趣快照、有效素材篮、页面对象、待答问题及候选/正式版本活动；聊天原文和工具参数不作为 ID 依据。缺少依据记为 `item_not_grounded`，在上述修正轮提示先用 `catalog_search` 查询真实 ID；修正后仍无依据的修改或关联组不生成提议、不保存。

预算变更新增可选 `part_quotes:{per?,period?,mode?,amount?}`；当前消息中有对应原话依据时采用本轮口径，否则沿用已保存 budget 的对应值，当前也没有时才追问。mode 的原话可为“总共 / 一共 / 总预算 / 还剩”等片段，Workflow 只核对片段在原话中，不按关键词推断含义；金额仍由 quote 提供依据。缺任一口径时整条预算不保存，经 S3 ask_question 创建预算卡片，`card.prefill` 保留有依据的金额与口径，`card.missing_parts` 只列待补口径。只修改金额且放宽已保存的硬上限时生成 `relax_requirement` 提议。完整卡片答案仍走 S3 校验。categories 默认四类，strength 沿用既有规则。只有明确生成/排路线的请求才设置 planning_request，推荐目标并提议加入不触发规划。

`sessions_on_date` 同时接受 program 与 place；可选 `window_start/window_end` 为 HH:MM，按本地开始时间含 start、不含 end 筛选，end 支持 24:00，支持单边窗口。上午为 00:00–12:00，下午为 12:00–18:00，晚上为 18:00–24:00。place 查询包含园内地点，按节目紧凑返回 `{item_id,title,starts:["HH:MM",...],ends_known}`，`ends_known` 表示该组返回场次的结束时间全部已知；附筛选后全部场次的 `period_counts`、`total_sessions`。超过 25 个节目时按最早开始时间返回前 25 个，`truncated:true` 并提示缩小窗口；统计不会随截断丢失。program 保留场次明细。没有指定日场次返回 empty 与最近有场次日期，不换日使用；当天有记录但窗口为空用 `no_sessions_in_window` 区分。开门、关门和最晚入园只用 `catalog_detail(item_id,date)` 的 opening 开放规则回答；缺规则明确该日开放时间待补，不从节目场次推断。非 final 停止使用中文原因及已查工具/对象说明，暂不展示待答卡片文案；final 的问题行使用字段中文名，预算卡片只列缺少的口径。

默认每轮共享 8 次工具／修正额度、累计 40 秒。同名同参的首次重复占一格额度，通过 tool 回执引用原调用并提醒模型用已有结果作答，同批新查询照常执行。提醒在审计中记为 `duplicate_reminded`，不写入查询证据、不出现在“已查询”中，也不改变无新数据计数。该轮第二次重复（不限于同一个查询）或连续三次无新数据均以 `no_progress` 停止。版本变化、同一请求重试失败或结果修复超过一次也会停止，已有结果和未完成项随响应返回，非 final 轮次不应用业务变化。S8 适配器承担天气、交通、酒店查询；结果区分空、资料部分缺失、过期和上游失败。`malformed_item` 附 `errors[].loc/type`，不记录校验输入；S3 拒绝另附 `s3_reason`。

语音读取 `DASHSCOPE_API_KEY`、`DASHSCOPE_BASE_URL`（默认 `https://dashscope.aliyuncs.com/api/v1`）。只接受旧语音接口同一组 HTTPS 主机：`dashscope.aliyuncs.com`、`dashscope-intl.aliyuncs.com`，及 `.cn-beijing.maas.aliyuncs.com` / `.ap-southeast-1.maas.aliyuncs.com` 子域；拒绝用户信息、非标准端口和其他路径。

Claude 配置真实模型后，从 `server/` 执行：

```sh
../.venv/bin/python -m bianliang.assistant.live_check --cases server/bianliang/assistant/live_cases.yaml --dump-dir /tmp/bianliang-s7-dumps
# 按用例名称子串过滤
../.venv/bin/python -m bianliang.assistant.live_check --only 候选预览 --dump-dir /tmp/bianliang-s7-candidate
```

联调命令创建随机后缀临时 PostgreSQL 库、从空库跑迁移，只读复制 `BL_DATABASE_URL` 指定本地库的公共资料；结束删除临时库，不写源库。每个用例可用 `preset.interests[].priority` 设置 must/want/backup，或用 item_id 精确选择目标，用 `preset.requirements` 列表传任意 S3 字段（field/state/value/strength），拒绝项不会被静默忽略。`preset.candidate:true` 在预置提交后通过真实 worker 和独立复核生成可确认候选；`preset.itinerary:true` 再经 S6 确认成正式版本，均只发生在临时库。预置和插问期间的 worker 仅领取目标 job_id，避免前一用例的排队任务占用本次执行。每个用例开始时按上海日期把 `{today+N}` 展开为 ISO 日期，消息和预置使用相同基准。两条清明上河园候选用例预置为明天，固定兴趣及起终点为 `pl_wb_000001`，时间窗 09:00–22:00，游客预置停留 240 分钟，补餐和预算不限、步行；不补造转场或餐饮事实，缺资料或条件仍明确失败。成功及失败 dump 的 preset 都包含候选 review（含 issues）、business_result 和 gaps，失败时另含任务状态和错误。

每条消息打印 `用例名 | stage | stop_reason | applied | rejected | 是否创建任务 | 是否改正式版本 | 展示文本前80字`。`--dump-dir DIR` 为每个用例每轮写一个 JSON，包含输入/返回阶段、停止原因、逐次模型调用耗时与完整 token 用量、工具名/参数/结果状态、原始最终输出、AgentResult、applied、rejected、answer、outcome_lines、display_text、proposals、confirmation_buttons 和 basket_note_reminders。预置或联调失败另写第 0 轮 dump，记录具体异常类型、消息及文件/函数/行号；进程环境里的模型及外部适配器密钥会脱敏，用户原话可保留。`--only 名称子串` 无匹配时退出码为 2。除原有 12 个公开用例外，M1 和 M1b 分别新增 5 个和 4 个用例，可给 `preset.interests` 写备注或用 `history` 预置前文。备注用例的 `check_visible_text` 检查最后一轮 `display_text`，包含工作流附加的提醒。其他用例的 `check_answer` 也可核对业务效果，允许相关的当轮历史提议替代回答中的顾虑词项，或禁用直接保存指定条件及生成提议。通过时打印 `answer_check_passed`，语义和事实仍需人工核对。软件测试均使用脚本模型及 MockTransport，不表示真实模型或现场验收通过。

M2 新增 4 个步行上限用例。`check_answer.question_fields` 要求指定字段有待答卡片，`direct_requirements` 同时核对本轮直接保存记录及临时库里的条件值与强度。dump 附带 `questions`，有指定保存检查时还附带 `checked_requirements`。M1/M1b 的历史顾虑用例允许带有原话的步行卡片作为引用依据。
