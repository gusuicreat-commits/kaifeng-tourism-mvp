# 开封主城区演示周资料

演示周为 **2026 年 11 月 19 日（周四）至 11 月 25 日（周三）**，日期和时刻按 `Asia/Shanghai`。新增资料来自 11 月 18 日补采，标为参考、未核实，权利状态沿用来源。出发前以景区当日公示为准。

## 收录条数

| 文件 | 条数 | 内容 |
| --- | ---: | --- |
| `opening_rule.json` | 140 | 20 处目的地，每处每天 1 条 |
| `show_session.json` | 3,200 | 清园演示周 3,177 场，2024 年历史样本 23 场 |
| `program.json` | 4 | 清园新匹配不到的节目 |
| `source.json` | 106 | 补采来源 102 条，历史样本来源 4 条 |
| `place.json` | 1 | 历史样本的万岁山电音节广场 |
| `ticket_product.json` | 19 | 主城区票种 |
| `price_rule.json` | 19 | 参考价或渠道报价，从观察日到 11 月 26 日零点 |
| `ticket_coverage.json` | 24 | 票种和景区的覆盖关系，来源通过维护服务挂接。关系表没有状态和有效期列 |
| `vendor.json` | 26 | 对现有主城区门店的带修订号更新，保留地图观察日和营业原文 |
| `food_supply.json` | 1 | 李记五香豆沫的供应证据，当前菜单、售价及供应日期待核 |

## 开放和票务

- 范围表有 22 个目录条目。老河大西门夜市与老河大夜市同一地图点，大梁门至安远门开放段属于开封城墙，两组日期规则各写到主条目，同时保留子项证据和原有目录 ID。10 月 24 日至 11 月 14 日的 1,195 条旧规则保留。
- 有明确月份的按 11 月口径。延庆观采用 18:00 闭园，末入取地图的 17:45。包公祠、大相国寺、城墙和刘少奇在开封陈列馆按季节时段交集处理。资料未给适用于这 20 处的固定闭馆日。
- 冲突时取较窄的开放时段。龙亭取 21:30，天波杨府与铁塔取 18:00，山陕甘会馆取 09:00–16:00。开封府采用旧冬季口径的 18:30 作为保守关门值，在原文中保留官网总时段 22:00 和高德 21:10。晚于所选闭园时刻的入园截止留空，铁塔 17:30 停售保留在原文。
- 夜市和商业街区记录街区开放或地图时段。鼓楼夜市地图标 10:00–22:00，媒体报道的摊市约 18:30 开张留在原文。西司和书店街夜市闭市写到次日 02:00，书店街采用游客记录，因为地图没有统一摊市时段。现有规划引擎只接受当天或次日零点截止的开放窗，次日 02:00 的记录可供目录展示。
- 票务取第二、第四批候选。万岁山纸票和实名电子票各自保留。天波杨府采用渠道报价 36 元起，原文保留划线门市价 40 元。延庆观公开报价冲突，山陕甘会馆 25 元和 30 元是游客参考且没有现行窗口价，两处结构化价格留缺。清园商城 120 元属于指定两批以外的票务候选。

## 清园节目和舞台匹配

11 月 18 日更新的官网节目单有 152 个节目条目，151 个有具体时刻。按名称先找已归属清园的节目，同名候选用舞台和第二批映射表辅助选择。舞台按园内同名地点匹配，有同名地点时优先取舞台类型。

| 匹配项 | 结果 |
| --- | --- |
| 有时刻的节目 | 沿用库内节目 147 个，新建 4 个 |
| 舞台名称 | 66 个不同名称中匹配 65 个，1 个留空 |
| 周一检修 | 中华巨马展演在 11 月 23 日少 8 场，当天 447 场，其余每天 455 场 |
| 单场时长 | 演示周场次全部留空。球幕影院旧 09:00–20:00 是循环放映运营时段，宋廷梦乐资料仅有时长上界，宋宴有时长但未列入本版排期 |
| 无时刻的节目 | 《大宋·东京梦华》写着“以景区公示为准”，11 月 13、14 日旧公告只对原日期有效 |

| 官网名称 | 未匹配及变体处理 |
| --- | --- |
| 小丑嘉年华（丹凤门） | 新建，原同名节目舞台为骕骦千里前 |
| 大宋百戏·曲剧清唱 | 新建 |
| 大宋百戏·杂技空山竹语 | 新建 |
| 大宋百戏·曲剧清唱（梁山面馆） | 新建，保留舞台变体 |
| 凤舞九天、骕骦千里、花灯初上、神舟出海、龙腾鼓舞的“三期游乐”名称 | 同设施名称沿用现有“三期”节目 |
| 丹凤门至骕骦千里沿途 | 没有对应地点，舞台 ID 留空，原舞台名写在场次说明 |

<details>
<summary>展开 152 个节目的逐项匹配</summary>

| 官网节目 | 节目 ID | 官网舞台 | 地点 ID | 处理 |
| --- | --- | --- | --- | --- |
| 中华巨马展演（每周一检修） | `prg_hist_qms_program_001` | 迎宾门外广场 | `pl_hist_qms_venue_001` | 沿用 |
| 大宋百戏•迎宾互动演出 | `prg_hist_qms_program_002` | 迎宾门外广场 | `pl_hist_qms_venue_001` | 沿用 |
| 包公迎宾 | `prg_wb_000001` | 迎宾门外广场 | `pl_hist_qms_venue_001` | 沿用 |
| 大宋百戏•快乐小丑 | `prg_hist_qms_program_005` | 端门内广场 | `pl_hist_qms_venue_003` | 沿用 |
| 球幕影院《飞越清明上河图》 | `prg_wb_000074` | 球幕影院《飞越清明上河图》 | `pl_hist_qms_venue_004` | 沿用 |
| 《清明上河图》沉浸式NPC互动 | `prg_hist_qms_program_008` | 东京码头至虹桥 | `pl_hist_qms_venue_006` | 沿用 |
| 盘鼓（迎宾门内广场） | `prg_hist_qms_program_009` | 迎宾门内广场 | `pl_hist_qms_venue_007` | 沿用 |
| 气功喷火 | `prg_wb_000077` | 东京食坊南口 | `pl_hist_qms_venue_008` | 沿用 |
| 大宋百戏·群宠献艺 | `prg_wb_000078` | 傀儡文化广场 | `pl_hist_qms_venue_009` | 沿用 |
| 机甲武士展演 | `prg_wb_000080` | 大宋沉浸式体验馆 | `pl_hist_qms_venue_010` | 沿用 |
| 大宋百戏·高空叠凳 | `prg_hist_qms_program_014` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 包公巡视汴河漕运 | `prg_wb_000002` | 虹桥两侧水面 | `pl_hist_qms_venue_012` | 沿用 |
| 真人秀提线木偶 | `prg_wb_000081` | 大宋沉浸式体验馆 | `pl_hist_qms_venue_010` | 沿用 |
| 大宋招兵买马（互动） | `prg_wb_000082` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 大宋百戏·高杆杂技 | `prg_hist_qms_program_019` | 九龙桥西侧水面 | `pl_hist_qms_venue_015` | 沿用 |
| 撂地摊 | `prg_hist_qms_program_020` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 小丑嘉年华（丹凤门） | `program_d1_57c2807890833eacf56e` | 丹凤门至骕骦千里沿途 | `—` | 新建 |
| 傀儡木偶 | `prg_hist_qms_program_021` | 大宋沉浸式体验馆 | `pl_hist_qms_venue_010` | 沿用 |
| 凤舞九天（三期游乐火凤凰） | `prg_hist_qms_program_022` | 大宋·皇家乐园 | `pl_hist_qms_venue_017` | 沿用 |
| 骕骦千里（三期游乐旋转木马） | `prg_hist_qms_program_023` | 大宋·皇家乐园 | `pl_hist_qms_venue_017` | 沿用 |
| 花灯初上（三期游乐逍遥花灯） | `prg_hist_qms_program_024` | 大宋·皇家乐园 | `pl_hist_qms_venue_017` | 沿用 |
| 神舟出海（三期游乐海盗船） | `prg_hist_qms_program_025` | 大宋·皇家乐园 | `pl_hist_qms_venue_017` | 沿用 |
| 龙腾鼓舞（三期游乐过山车） | `prg_hist_qms_program_026` | 大宋·皇家乐园 | `pl_hist_qms_venue_017` | 沿用 |
| 高跷 | `prg_hist_qms_program_027` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 大宋百戏·力王争霸 | `prg_hist_qms_program_028` | 东京码头 | `pl_hist_qms_venue_018` | 沿用 |
| 斗鸡 | `prg_hist_qms_program_029` | 大师坊 | `pl_hist_qms_venue_019` | 沿用 |
| 跳绳 | `prg_hist_qms_program_030` | 丹台宫西侧 | `pl_hist_qms_venue_020` | 沿用 |
| 大宋百戏·走钢丝 | `prg_hist_qms_program_031` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 民俗绝活 | `prg_hist_qms_program_032` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 剑上侠客行 | `prg_hist_qms_program_033` | 东京码头 | `pl_hist_qms_venue_018` | 沿用 |
| 动感呼啦圈 | `prg_hist_qms_program_034` | 丹台宫内欧洲馆西侧舞台 | `pl_hist_qms_venue_023` | 沿用 |
| 大宋百戏·豫剧清唱 | `prg_hist_qms_program_036` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 大宋·东京保卫战 | `prg_wb_000006` | 九龙桥西南水面 | `pl_hist_qms_venue_005` | 沿用 |
| 单口相声 | `prg_hist_qms_program_038` | 梁山书场 | `pl_hist_qms_venue_026` | 沿用 |
| 大宋百戏•飞刀秀 | `prg_hist_qms_program_039` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 大宋百戏·灵猴献艺 | `prg_hist_qms_program_040` | 大师坊 | `pl_hist_qms_venue_019` | 沿用 |
| 大宋百戏·变脸 | `prg_hist_qms_program_041` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 大宋百戏·快板 | `prg_hist_qms_program_042` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 布袋木偶 | `prg_hist_qms_program_043` | 赵太丞家对面 | `pl_hist_qms_venue_027` | 沿用 |
| 宋廷梦乐 | `prg_wb_000003` | 宣德殿二层 | `pl_hist_qms_venue_029` | 沿用 |
| 大宋百戏·水上飞人 | `prg_hist_qms_program_046` | 虹桥西侧水面 | `pl_hist_qms_venue_030` | 沿用 |
| 大宋百戏·舞中幡 | `prg_hist_qms_program_047` | 《飞越清明上河图》球幕影院北侧 | `pl_hist_qms_venue_031` | 沿用 |
| 水流星 | `prg_hist_qms_program_048` | 丹凤门内广场 | `pl_hist_qms_venue_032` | 沿用 |
| 群丑闹东京（虹桥南广场） | `prg_hist_qms_program_049` | 虹桥南广场 | `pl_hist_qms_venue_033` | 沿用 |
| 绛州鼓乐·牛斗虎 | `program:24f970cb5e254eca90e811f0371b41f1` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 大宋百戏·相声 | `prg_hist_qms_program_050` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 大宋百戏·扛竿 | `prg_hist_qms_program_051` | 《飞越清明上河图》球幕影院北侧 | `pl_hist_qms_venue_031` | 沿用 |
| 大宋百戏·曲剧清唱 | `program_d1_3d0fdd4c7de398fa94ab` | 东京食坊街口 | `pl_hist_qms_venue_025` | 新建 |
| 大宋百戏·上刀山 | `prg_hist_qms_program_053` | 《飞越清明上河图》球幕影院北侧 | `pl_hist_qms_venue_031` | 沿用 |
| 大宋百戏·高空花式扁带 | `prg_hist_qms_program_054` | 仰圣山瀑布 | `pl_hist_qms_venue_034` | 沿用 |
| 舞龙 | `prg_hist_qms_program_055` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 大宋百戏·豫剧清唱（梁山面馆） | `prg_hist_qms_program_056` | 梁山面馆 | `pl_hist_qms_venue_035` | 沿用 |
| 雄狮争霸 | `prg_hist_qms_program_057` | 水上商业街 | `pl_hist_qms_venue_036` | 沿用 |
| 大宋百戏·河南坠子 | `prg_hist_qms_program_058` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 大宋百戏·奇幻魔术 | `prg_hist_qms_program_059` | 上善门前 | `pl_hist_qms_venue_037` | 沿用 |
| 魔幻大轮 | `prg_hist_qms_program_060` | 九龙桥东侧 | `pl_hist_qms_venue_038` | 沿用 |
| 岳飞枪挑小梁王 | `prg_wb_000005` | 大宋·校场 | `pl_hist_qms_venue_039` | 沿用 |
| 草帽飞舞 | `prg_hist_qms_program_062` | 丹台宫欧洲馆西侧 | `pl_hist_qms_venue_040` | 沿用 |
| 《决战汴梁城·五鼠闹东京》实景高空威亚秀 | `prg_hist_qms_program_063` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 大宋百戏·耍把戏 | `prg_hist_qms_program_064` | 傀儡文化广场 | `pl_hist_qms_venue_009` | 沿用 |
| 双头人 | `prg_hist_qms_program_065` | 虹桥北广场 | `pl_hist_qms_venue_041` | 沿用 |
| 舞中幡互动秀 | `prg_hist_qms_program_066` | 球幕广场 | `pl_hist_qms_venue_042` | 沿用 |
| 游戏子弟 | `prg_hist_qms_program_067` | 虹桥南广场 | `pl_hist_qms_venue_033` | 沿用 |
| 吊球技巧 | `prg_hist_qms_program_068` | 丹凤门内广场 | `pl_hist_qms_venue_032` | 沿用 |
| 宋廷队舞 | `prg_hist_qms_program_069` | 宣德殿二楼 | `pl_hist_qms_venue_043` | 沿用 |
| 大宋百戏·快板（梁山面馆） | `prg_hist_qms_program_070` | 梁山面馆 | `pl_hist_qms_venue_035` | 沿用 |
| 水傀儡 | `prg_hist_qms_program_071` | 水傀儡馆 | `pl_hist_qms_venue_044` | 沿用 |
| 大宋百戏·顶龙凳 | `program:98c5fbfbdee8b069e2692c648a0b728f` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 大宋百戏·杂技抖杠 | `prg_hist_qms_program_072` | 王员外家 | `pl_hist_qms_venue_045` | 沿用 |
| 大宋百戏·变脸互动秀 | `prg_hist_qms_program_073` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 群丑闹东京（巡游） | `prg_hist_qms_program_074` | 虹桥广场至《清明上河·宋宴》门口 | `pl_hist_qms_venue_046` | 沿用 |
| 手彩魔术 | `prg_hist_qms_program_075` | 丹台宫内欧洲馆西则舞台 | `pl_hist_qms_venue_047` | 沿用 |
| 大宋百戏·跳跳龙 | `prg_hist_qms_program_076` | 东京梦华主舞台 | `pl_hist_qms_venue_048` | 沿用 |
| 大宋百戏·宋韵大鼓 | `prg_hist_qms_program_077` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 天女散花飞天秀 | `prg_wb_000079` | 东京码头上方 | `pl_hist_qms_venue_002` | 沿用 |
| 大宋百戏·杂技空山竹语 | `program_d1_857d5b24afa9d50ce079` | 音乐广场 | `pl_hist_qms_venue_021` | 新建 |
| 大宋百戏•相声（梁山书场） | `prg_hist_qms_program_078` | 梁山书场 | `pl_hist_qms_venue_026` | 沿用 |
| 皇家宫廷·武戏法 | `prg_hist_qms_program_079` | 宣和殿一层 | `pl_hist_qms_venue_049` | 沿用 |
| 大宋百戏•乐舞秀 | `prg_hist_qms_program_080` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 草帽吊球 | `prg_hist_qms_program_081` | 丹台宫欧洲馆西侧舞台 | `pl_hist_qms_venue_050` | 沿用 |
| 大宋科举 | `prg_hist_qms_program_082` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 非遗绝活互动秀 | `prg_hist_qms_program_083` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 大宋斗舞 | `program:0c779600e3e063c6f77c8a98ba62903f` | 十千脚店 | `pl_hist_qms_venue_066` | 沿用 |
| 王员外招婿 | `prg_wb_000004` | 王员外家 | `pl_hist_qms_venue_045` | 沿用 |
| 古代幻术 | `prg_hist_qms_program_086` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 大宋百戏·太空漫步 | `prg_hist_qms_program_087` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 大宋·杨门女将 | `prg_hist_qms_program_088` | 《大宋·东京梦华》主舞台 | `pl_hist_qms_venue_051` | 沿用 |
| 御剑飞行飞天秀 | `prg_wb_000072` | 东京码头上方 | `pl_hist_qms_venue_002` | 沿用 |
| 大宋舞王 | `prg_hist_qms_program_089` | 王员外家 | `pl_hist_qms_venue_045` | 沿用 |
| 梁山好汉劫囚车 | `prg_hist_qms_program_090` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 比武招亲 | `prg_hist_qms_program_091` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 大宋百戏·曲剧清唱（梁山面馆） | `program_d1_068227e9e7e0b07ac99c` | 梁山面馆 | `pl_hist_qms_venue_035` | 新建 |
| 喊堂 | `prg_hist_qms_program_093` | 梁山面馆门口 | `pl_hist_qms_venue_052` | 沿用 |
| 大宋百戏·书场坠子 | `prg_hist_qms_program_094` | 梁山书场 | `pl_hist_qms_venue_026` | 沿用 |
| 大宋百戏·书场大鼓 | `prg_hist_qms_program_095` | 梁山书场 | `pl_hist_qms_venue_026` | 沿用 |
| 大宋歌王 | `prg_hist_qms_program_096` | 王员外家 | `pl_hist_qms_venue_045` | 沿用 |
| 清明上河园大巡游 | `prg_wb_000007` | 虹桥南广场至双宣殿 | `pl_hist_qms_venue_053` | 沿用 |
| 爱雅宋 | `prg_hist_qms_program_098` | 禧墙 | `pl_hist_qms_venue_024` | 沿用 |
| 大宋百戏·古彩戏法 | `prg_hist_qms_program_099` | 上善门北侧 | `pl_hist_qms_venue_054` | 沿用 |
| 群丑闹东京（上善门） | `prg_hist_qms_program_100` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 高杆不倒翁 | `prg_hist_qms_program_119` | 平桥 | `pl_hist_qms_venue_059` | 沿用 |
| 燕青打擂 | `prg_hist_qms_program_101` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 盘鼓 | `prg_wb_000076` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 黄袍加身 | `prg_hist_qms_program_103` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 大宋百戏·快闪秀 | `prg_hist_qms_program_104` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 龙马花车巡游 | `prg_hist_qms_program_105` | 丹凤门—音乐广场 | `pl_hist_qms_venue_055` | 沿用 |
| 大宋百戏·大环舞 | `prg_hist_qms_program_106` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 大宋百戏·水晶球 | `prg_hist_qms_program_107` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 非遗滚灯舞 | `prg_hist_qms_program_108` | 禧墙 | `pl_hist_qms_venue_024` | 沿用 |
| 群丑闹东京（东京食坊南口） | `prg_hist_qms_program_109` | 东京食坊南口 | `pl_hist_qms_venue_008` | 沿用 |
| 龙马花车巡游（音乐广场） | `prg_hist_qms_program_110` | 音乐广场—丹凤门 | `pl_hist_qms_venue_056` | 沿用 |
| 大宋不倒翁（虞美人桥南侧） | `prg_hist_qms_program_111` | 大宋·皇家乐园西侧（虞美人桥南侧） | `pl_hist_qms_venue_057` | 沿用 |
| 玉面佳人执扇舞 | `prg_hist_qms_program_114` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 玉面书生大巡游 | `prg_hist_qms_program_115` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 丝路行歌花车巡游 | `prg_hist_qms_program_112` | 双宣殿至音乐广场 | `pl_hist_qms_venue_058` | 沿用 |
| 大宋也疯狂 | `prg_hist_qms_program_116` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 《决战汴梁城·跟着岳飞打金贼》攻城抗金实景互动 | `prg_hist_qms_program_113` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 大型魔术秀 | `prg_hist_qms_program_117` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 我在宋朝点霓裳 | `prg_hist_qms_program_123` | 十千脚店 | `pl_hist_qms_venue_066` | 沿用 |
| 大宋歌友会 | `prg_hist_qms_program_120` | 禧墙 | `pl_hist_qms_venue_024` | 沿用 |
| 大宋不夜城·开市迎宾 | `prg_hist_qms_program_121` | 迎宾门外广场 | `pl_hist_qms_venue_001` | 沿用 |
| 千人打跳 | `prg_hist_qms_program_122` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 金莲茶馆那些事儿 | `prg_hist_qms_program_124` | 虹桥广场 | `pl_hist_qms_venue_060` | 沿用 |
| 鱼灯巡游 | `prg_hist_qms_program_125` | 主题演艺广场至上善门 | `pl_hist_qms_venue_061` | 沿用 |
| 大宋拍卖会 | `prg_hist_qms_program_126` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 国风大巡游 | `prg_hist_qms_program_127` | 虹桥南至孙羊正店前 | `pl_hist_qms_venue_062` | 沿用 |
| 飞马送福 | `prg_hist_qms_program_146` | 东京码头上方 | `pl_hist_qms_venue_002` | 沿用 |
| 汴梁凤舞 | `prg_hist_qms_program_139` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 欢乐宋 | `prg_hist_qms_program_129` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 菊美人 | `prg_hist_qms_program_131` | 主题演艺广场 | `pl_hist_qms_venue_011` | 沿用 |
| 岳飞·郾城大捷 | `prg_hist_qms_program_150` | 大宋·校场 | `pl_hist_qms_venue_039` | 沿用 |
| 月影霓裳飞天秀 | `program:98a5ee6f3531e96ee579f4adff05d1c6` | 东京码头上方 | `pl_hist_qms_venue_002` | 沿用 |
| 口吐火龙 | `prg_hist_qms_program_128` | 东京食坊街口 | `pl_hist_qms_venue_025` | 沿用 |
| 大宋·国潮民乐秀 | `prg_hist_qms_program_132` | 王员外家 | `pl_hist_qms_venue_045` | 沿用 |
| 大宋九品官途快闪秀 | `prg_hist_qms_program_135` | 大宋皇家乐园——骕骦千里前 | `pl_hist_qms_venue_064` | 沿用 |
| 丝路行歌花车巡游（音乐广场） | `prg_hist_qms_program_133` | 音乐广场至双宣殿 | `pl_hist_qms_venue_063` | 沿用 |
| 大宋绝技 | `prg_hist_qms_program_134` | 勾栏瓦肆 | `pl_hist_qms_venue_022` | 沿用 |
| 火裙舞 | `prg_hist_qms_program_136` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 大宋舞王（音乐广场） | `prg_hist_qms_program_137` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 药发傀儡•盛世焰歌 | `prg_hist_qms_program_138` | 四方院 | `pl_hist_qms_venue_013` | 沿用 |
| 杨志卖刀 | `prg_hist_qms_program_140` | 虹桥广场 | `pl_hist_qms_venue_060` | 沿用 |
| 大宋歌王（音乐广场） | `prg_hist_qms_program_141` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 铁花庆归航 | `prg_hist_qms_program_142` | 虹桥西水面 | `pl_hist_qms_venue_065` | 沿用 |
| 宋潮朋友圈音乐派对 | `prg_hist_qms_program_143` | 音乐广场 | `pl_hist_qms_venue_021` | 沿用 |
| 凤舞九天飞天秀 | `prg_hist_qms_program_144` | 东京码头上方 | `pl_hist_qms_venue_002` | 沿用 |
| 王小姐抛绣球 | `prg_hist_qms_program_145` | 王员外家 | `pl_hist_qms_venue_045` | 沿用 |
| 菊舞千年实景威亚秀 | `prg_hist_qms_program_147` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 打铁花之盛世大宋 | `prg_wb_000008` | 九龙桥西南水面 | `pl_hist_qms_venue_005` | 沿用 |
| 大宋市井狂欢秀 | `prg_hist_qms_program_149` | 十千脚店 | `pl_hist_qms_venue_066` | 沿用 |
| 凤舞九天实景威亚秀 | `prg_hist_qms_program_151` | 上善门 | `pl_hist_qms_venue_016` | 沿用 |
| 《千里共婵娟》答谢仪式 | `prg_hist_qms_program_152` | 虹桥南广场 | `pl_hist_qms_venue_033` | 沿用 |
| 大宋·东京梦华 | `prg_wb_000009` | 景龙湖水面 | `pl_hist_qms_venue_067` | 等当日公示 |

</details>

## 其他留缺

- 清园 11 月 21 日嘉宾活动缺起止时刻和固定点位。万岁山、开封府、翰园、龙亭、城墙等缺可用的演示周排期。
- 2024 年 10 月 1–7 日历史样本随包原样保留。清园跨午夜场次保留原有效期和所属日期。
- 范围表暂停的焦裕禄纪念园、兰考县文化交流中心、兰考张庄、雨诺生态园、启封故园、朱仙镇岳飞庙、爱思嘉·农业嘉年华、余店乡村旅游度假区，以及朱仙镇门店均无新增记录。
- 剔除停业线索待核的楼中楼酒店小宋城店，身份待核的梅利汴京烤鸭东司门店、马豫兴桶子鸡所匹配分店、宜生斋、益品虾皇鼎立总店，以及待确认主城区分店的福兴斋。灌汤包、鲤鱼焙面、桶子鸡三组名称差异留待人工确认。
- 补采表里的 154 条节目归属与去重需人工确认。坐标、入口、图片授权和游览时长候选留在补采资料。门店地图营业原文是 11 月 18 日观察值，供查阅。

## 复现与导入

从仓库根目录重建 JSON。相同输入生成相同文件，节目和舞台匹配使用第二批只读目录快照。

```sh
.venv/bin/python data/v2-patches/20261119-city-week/build.py \
  "$HOME/Documents/Codex/2026-11-18/ni/outputs" \
  data/v2-patches/20261119-city-week
```

将全部 JSON 放进同一个变更集。目标库须包含所引用的地点、节目、菜品和门店，门店更新按 `base_revision` 校验。以下命令用于尚未发布过此包的 D1 副本。

```sh
cd server
BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d1 ../.venv/bin/python - <<'PY'
from collections import Counter
from pathlib import Path

from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.db import SessionLocal

directory = Path('../data/v2-patches/20261119-city-week')
records = [item for path in sorted(directory.glob('*.json'))
           for item in parse_file(path.read_bytes(), path.stem)]
with SessionLocal.begin() as session:
    change_set = create_change_set(session, records, title='D1 演示周', source_note='2026-11-18 补采资料')
    validate_change_set(session, change_set.change_set_id)
    errors = [(change.object_type, change.object_id, change.validation['errors'])
              for change in changes_for(session, change_set.change_set_id) if change.validation['errors']]
    if errors:
        raise SystemExit(errors)
    published, _ = publish(session, change_set.change_set_id)
    print(published.status, published.change_set_id, Counter(kind for kind, _ in records))
PY
```

## D1 验证结果

变更集 `206d304d-42a2-4454-9c1b-c04a0359de34` 已在 `bianliang_d1` 发布，校验 0 错误、0 警告。规划使用本地 20 分钟交通替身，一人从开封北站附近出发，出租车加步行，到开封府结束。清园、开封府、鼓楼夜市设为必去，中华巨马展演设为想去。试算窗口 09:00–21:00，三地停留输入依次为 180、60、45 分钟。

| 日期 | 目录和规划输入 | 路线结果 |
| --- | --- | --- |
| 2026-11-21 | 清园 455 场，巨马展演 8 场，8 场均进入规划输入快照 | 三地路线可行且可确认。节目缺结束时间，作为未排入项显示 |
| 2026-11-23 | 清园 447 场，巨马展演因周一检修为 0 场 | 三地路线可行且可确认，节目报告当日无场次 |
