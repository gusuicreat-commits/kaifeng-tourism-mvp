# D12 开封美食卡片

29 道美食的简介全部改写。**24 道各补 1 张成品图，5 道缺图。** 27 个来源网页已归档，最终包已在 `bianliang_d12` 发布。

`catalog_item.json` 使用库中 `base_revision=1`。来源留存为 `reference` / `unverified`，图片的 `rights_status` 为 `public_view_only`，校验状态为 `candidate`，发布状态为 `restricted`，用途为“仅校内课程演示，不公开传播、不商业使用”。选用网页均未注明可用于本次的开放图片许可。

炸八块与炸八件分别使用荆楚网和凤凰网河南的两张成品照。华为资讯转载正文明确二者为别名。红薯泥和炒红薯泥用第一楼图集、澎湃刊载的两张成品照，杞县政府正文支持当地红薯泥的炒制做法。胡辣汤用政府静图，羊肉胡辣汤用对应门店的携程用户图，结合同页推荐菜及点评定位。

`raw/manifest.json` 记录每页原始响应文件、URL、抓取时间和 SHA-256，并记录图片在发布前后的直链检查。图片保留原站直链。

## 逐菜取证

| 菜名 | 图片条数与所用图 | 简介依据 |
| --- | --- | --- |
| 招牌爆汁嫩牛肉 | 0 张 | [Trip.com · 梁山烤肉（东京总店）](https://hk.trip.com/restaurant/china/kaifeng/detail/liangshankaorou-42269656/) |
| 烟熏慢烤猪肋排 | 0 张 | [Trip.com · 贪烤](https://tw.trip.com/restaurant/china/kaifeng/detail/fire-tankao-152781670/) |
| 红薯泥 | 1 张 · [media_000501](http://www.kfdyl.com/userfiles/image//2012090516080977.jpg) · [开封第一楼](http://www.kfdyl.com/mingcai/) | [杞县人民政府 · 杞县红薯泥](https://www.zgqx.gov.cn/qx/c01978/pc/content/content_1900780933967855616.html)、[开封第一楼 · 第一楼名菜](http://www.kfdyl.com/mingcai/) |
| 灌汤包 | 1 张 · [media_000502](https://news.cnhubei.com/a/10001/202501/aeeb7ce54dc92ae02e186f9a6cd8b8ec.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 鲤鱼焙面 | 1 张 · [media_000503](https://news.cnhubei.com/a/10001/202501/3e2523908a97735ec35274b2f95e3e8c.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 桶子鸡 | 1 张 · [media_000504](https://news.cnhubei.com/a/10001/202501/c953e9717034965c3a7ece6342725a3c.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [商务部中华老字号数字博物馆 · 福兴斋](https://lzhbwg.mofcom.gov.cn/edi_ecms_web_front/thb/detail/8a43fd72f22a4a789c1e5de85295f694)、[鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 炒凉粉 | 1 张 · [media_000505](http://www.gulou.gov.cn/kfsglqwz/c00202/1935255435885350912/YtxBxsSb.jpg) · [鼓楼区人民政府](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 杏仁茶 | 1 张 · [media_000506](https://news.cnhubei.com/a/10001/202501/bc3014e63be8cc3e5cbb1b4a12b2beb9.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 花生糕 | 1 张 · [media_000507](https://imagepphcloud.thepaper.cn/pph/image/300/852/221.jpg) · [澎湃新闻·湃客](https://m.thepaper.cn/newsDetail_forward_27062258?commTag=true) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[澎湃新闻·湃客 · 吃开封菜，至少得准备两个胃](https://m.thepaper.cn/newsDetail_forward_27062258?commTag=true) |
| 羊肉炕馍 | 1 张 · [media_000508](http://www.gulou.gov.cn/kfsglqwz/c00202/1935255435885350912/kjqkZVuY.png) · [鼓楼区人民政府](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) |
| 锅贴 | 1 张 · [media_000509](http://www.gulou.gov.cn/kfsglqwz/c00202/1935255435885350912/DvoYDMcT.png) · [鼓楼区人民政府](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[什么值得买 · 开封城区小吃走访](https://post.smzdm.com/p/ar0803l7/) |
| 三狠汤 | 1 张 · [media_000510](https://imagepphcloud.thepaper.cn/pph/image/300/852/211.jpg) · [澎湃新闻·湃客](https://m.thepaper.cn/newsDetail_forward_27062258?commTag=true) | [澎湃新闻·湃客 · 吃开封菜，至少得准备两个胃](https://m.thepaper.cn/newsDetail_forward_27062258?commTag=true) |
| 黄焖鱼 | 1 张 · [media_000511](http://www.gulou.gov.cn/kfsglqwz/c00202/1935255435885350912/UkXLzAzs.jpg) · [鼓楼区人民政府](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 朱仙镇豆干丝 | 0 张 | [祥符区人民政府 · 朱仙镇豆腐干](https://www.xiangfuqu.gov.cn/kfsxfqwz/msyc/pc/content/content_1878635830931439616.html)、[携程 · 黄家老店（宋城路店）](https://you.ctrip.com/food/kaifeng165/107473.html) |
| 炸八块 | 1 张 · [media_000512](https://news.cnhubei.com/a/10001/202501/f8d68f27d0ef47b986407a691f3468c3.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html)、[凤凰网河南 · 一盘盘炸货，藏着河南人饭桌上的年味儿](https://hn.ifeng.com/c/8gQxCBLGuYR) |
| 炸八件 | 1 张 · [media_000513](https://x0.ifengimg.com/ucms/2025_04/E53521908F561DB599505D3E41DC26C8E07B1284_size1014_w1080_h723.png) · [凤凰网河南](https://hn.ifeng.com/c/8gQxCBLGuYR) | [华为浏览器资讯 · 开封“8大名菜”](https://feeds-drcn.cloud.huawei.com.cn/landingpage/latest?cpid=666&ctype=news&docid=1051612fc9c8a40bb337771cf6a051c0bf126ef&dy_scenario=relate&r=CN&tn=30ff3c1b9d3cde019d246bbf37eb7d0723bcb21290188db8d82af197ef700bd2&to_app=hwbrowser)、[凤凰网河南 · 一盘盘炸货，藏着河南人饭桌上的年味儿](https://hn.ifeng.com/c/8gQxCBLGuYR)、[携程 · 中兴楼（汴京路店）](https://you.ctrip.com/food/kaifeng165/4926492.html) |
| 炒红薯泥 | 1 张 · [media_000514](https://imagepphcloud.thepaper.cn/pph/image/300/852/217.jpg) · [澎湃新闻·湃客](https://m.thepaper.cn/newsDetail_forward_27062258?commTag=true) | [澎湃新闻·湃客 · 吃开封菜，至少得准备两个胃](https://m.thepaper.cn/newsDetail_forward_27062258?commTag=true)、[杞县人民政府 · 杞县红薯泥](https://www.zgqx.gov.cn/qx/c01978/pc/content/content_1900780933967855616.html) |
| 胡辣汤 | 1 张 · [media_000515](http://www.gulou.gov.cn/kfsglqwz/c00202/1935255435885350912/wLvBAqJv.png) · [鼓楼区人民政府](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[开封日报掌上开封（澎湃新闻刊载） · 老味开封·胡辣汤](https://www.thepaper.cn/newsDetail_forward_11820816) |
| 羊双肠 | 1 张 · [media_000516](https://news.cnhubei.com/a/10001/202501/f55ce39f6e695a3297126ea3d6127d20.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html)、[鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) |
| 五香豆沫 | 1 张 · [media_000517](https://k.sinaimg.cn/n/sinakd20200428ac/232/w640h392/20200428/b05b-isuiksp2255453.jpg/w700d1q75cms.jpg) · [新浪新闻](https://k.sina.cn/article_7426044002_1baa07062001010niy.html?from=food) | [新浪新闻 · 开封人到底有多爱喝汤](https://k.sina.cn/article_7426044002_1baa07062001010niy.html?from=food)、[顺河回族区人民政府 · 开封清明文化节公共服务信息](https://www.shunhequ.gov.cn/kfsshhzqwz/c00314/pc/content/content_1909548820819951616.html) |
| 驴肉汤 | 1 张 · [media_000518](https://imagepphcloud.thepaper.cn/pph/image/295/213/770.jpg) · [澎湃新闻·湃客](https://m.thepaper.cn/newsDetail_forward_26639977) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html)、[澎湃新闻·湃客 · “小麦第一大省”的早餐究竟有多能喝](https://m.thepaper.cn/newsDetail_forward_26639977) |
| 麻辣花生 | 1 张 · [media_000519](https://news.cnhubei.com/a/10001/202501/a5103a4df1a9a8d933a314ec94f93c93.jpeg) · [荆楚网](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) | [河南日报 · 兴盛德：百年沉淀 开封味道](https://dzb.henandaily.cn/html5/2026-04/22/content_13_1789935.htm)、[荆楚网 · 一眼入画，到北宋都城逛吃吧](http://news.cnhubei.com/content/2025-01/31/content_18905163.html) |
| 汴京果木烤鸭 | 1 张 · [media_000520](https://www.kfdsw.com/uploads/20231108/b1674547afdae5f96f52cbe2c8d8f643.png) · [中共开封市委党史和地方史志研究室](https://kfdsw.com/index/detail/id/395.html) | [中共开封市委党史和地方史志研究室 · 开封党史方志网汴京烤鸭介绍](https://kfdsw.com/index/detail/id/395.html) |
| 四味菜 | 1 张 · [media_000521](http://www.gulou.gov.cn/kfsglqwz/c00202/1935255435885350912/YQZHD2QB.png) · [鼓楼区人民政府](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | [鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) |
| 羊肉胡辣汤 | 1 张 · [media_000522](https://dimg04.c-ctrip.com/images/0106j1200084odjcy49AF_D_180_180.jpg?proc=autoorient) · [携程](https://gs.ctrip.com/html5/you/foods/fooddetail/165/11196542.html) | [携程 · 李小记羊肉胡辣汤（清真店）](https://gs.ctrip.com/html5/you/foods/fooddetail/165/11196542.html)、[开封日报掌上开封（澎湃新闻刊载） · 老味开封·胡辣汤](https://www.thepaper.cn/newsDetail_forward_11820816)、[鼓楼区人民政府 · 老饕的“五一”汴梁行](http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) |
| 玉米糁 | 0 张 | [携程 · 李小记羊肉胡辣汤（清真店）](https://gs.ctrip.com/html5/you/foods/fooddetail/165/11196542.html)、[新浪新闻 · 快速煮烂玉米糁的方法](https://k.sina.com.cn/article_5197691424_135ce7a2000100cueo.html) |
| 鸡蛋布袋 | 1 张 · [media_000523](https://k.sinaimg.cn/n/sinacn10110/493/w800h493/20190812/91d2-icapxph4376755.jpg/w700d1q75cms.jpg) · [新浪新闻](https://k.sina.cn/article_7205458433_1ad7a920100100jy6f.html) | [新浪新闻 · 河南特色——鸡蛋布袋](https://k.sina.cn/article_7205458433_1ad7a920100100jy6f.html)、[携程 · 李小记羊肉胡辣汤（清真店）](https://gs.ctrip.com/html5/you/foods/fooddetail/165/11196542.html) |
| 宫廷豌豆糕 | 0 张 | [携程 · 第一楼（寺后街总店）](https://you.ctrip.com/food/kaifeng165/4926446.html)、[新疆旅行网 · 开封游记中的地方小吃](https://www.xjlxw.com/hz/hen/yj/19335.html) |
| 开封传统米线 | 1 张 · [media_000524](https://k.sinaimg.cn/n/translate/408/w690h518/20180326/oFF8-fysqfnh0662184.jpg/w700d1q75cms.jpg?by=cms_fixed_width) · [新浪新闻](https://k.sina.com.cn/article_2806967424_a74eec80019005ep7.html) | [高德地图 · 开封美食榜](https://www.amap.com/ranking/kaifeng/food/410202)、[新浪新闻 · 开封这10家米线馆](https://k.sina.com.cn/article_2806967424_a74eec80019005ep7.html) |

## 缺图项

| 菜名 | 搜索词 | 取舍 |
| --- | --- | --- |
| 招牌爆汁嫩牛肉 | `开封 梁山烤肉 东京总店 招牌爆汁嫩牛肉 官方 图片`、`梁山烤肉 招牌爆汁嫩牛肉 菜品图` | Trip.com 对应门店的「人气菜式」绑定了菜名和图片。上传者未注明，未能确认是门店供图。 |
| 烟熏慢烤猪肋排 | `开封 贪烤 烟熏慢烤猪肋排 官方 图片`、`贪烤 德克萨斯烟熏慢烤猪肋排` | Trip.com 对应门店的「热门餐点」绑定了菜名和图片。上传者未注明，未能确认是门店供图。 |
| 朱仙镇豆干丝 | `开封 朱仙镇 豆干丝 黄家老店 豆腐干丝 图`、`开封 朱仙镇豆干丝 图片` | 携程列有菜名，祥符区政府有豆干工艺。找到的豆干图和平台菜图未能定位到相符的豆干丝成品。 |
| 玉米糁 | `开封 玉米糁 李小记 羊肉胡辣汤 图`、`开封 玉米糁粥 早餐 玉米糁 成品图` | 携程列有菜名，通用食谱图多为红薯等混配粥。下厨房候选页遇到滑动验证码。 |
| 宫廷豌豆糕 | `开封 宫廷豌豆糕 第一楼 豌豆糕 图片`、`开封 第一楼 宫廷豌豆糕 菜品图` | 菜单有菜名，平台糕点图缺逐图标注，开封游记描述的街头豌豆糕有不同版本。可访问的其他豌豆糕图片也未能对应这道宫廷豌豆糕。 |

## 抓取失败与舍弃

| 情况 | URL | 处理 |
| --- | --- | --- |
| HTTP 403 | [原请求](https://www.sohu.com/a/768886408_121106991) | 停止该 URL。 |
| HTTP 403 | [原请求](https://www.sohu.com/a/817908546_121123849) | 停止该 URL。 |
| HTTP 403 | [原请求](https://www.sohu.com/a/432293523_120067921) | 停止该 URL。 |
| HTTP 403 | [原请求](https://www.sohu.com/a/546554393_121238921) | 停止该 URL。 |
| HTTP 403 | [原请求](https://www.hnr.cn/travel/zhlxlt/zhlvyc/201305/t20130510_437058.html) | 停止该 URL。 |
| HTTP 403 | [原请求](https://zhongguodiqing.cn/msdg/201905/t20190507_4875320.shtml) | 停止该 URL。 |
| HTTP 200 返回滑动验证码 | [下厨房](https://www.xiachufang.com/recipe/107001809/) | 停止该 URL。 |
| Jina Reader 返回 HTTP 401 | [鼓楼资料的 Reader 请求](https://r.jina.ai/http://www.gulou.gov.cn/kfsglqwz/c00202/pc/content/content_1935255435885350912.html) | 停止该 Reader 请求。已存网页使用可访问的政府原站。 |
| 读取超时 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/Category:Xiaolongbao) | 缺少可落盘的文件页及授权依据，未纳入。 |
| TLS 握手失败 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Steamed_soup_buns_of_Kaifeng.jpg) | 缺少可落盘的文件页及授权依据，未纳入。 |
| TLS 握手失败 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:%E6%B2%B3%E5%8D%97%E8%83%A1%E8%BE%A3%E6%B1%A4.jpg) | 缺少可落盘的文件页及授权依据，未纳入。 |
| TLS 握手失败 | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:20240826_Hulatang_in_Xiaoyao_Town.jpg) | 缺少可落盘的文件页及授权依据，未纳入。 |
| 供图归属未注明 | [梁山烤肉 Trip.com 菜式页](https://hk.trip.com/restaurant/china/kaifeng/detail/liangshankaorou-42269656/) | 采用页面支持的文字信息，图片留缺。 |
| 供图归属未注明 | [贪烤 Trip.com 菜式页](https://tw.trip.com/restaurant/china/kaifeng/detail/fire-tankao-152781670/) | 采用页面支持的文字信息，图片留缺。 |

Agent Reach 的 Exa 搜索遇到 TLS EOF，网页取证补用公开搜索和原站 GET。最终选用的图片未观察到防盗链，均以普通 GET 访问，无需附带 Referer、登录信息或专用请求头。

胡辣汤的[澎湃页候选动图](https://imagepphcloud.thepaper.cn/pph/image/121/559/889.gif) 首帧是汤，第二帧是锅贴，最终改用鼓楼区政府同名小节的静图。

## 复现命令

从仓库根目录开始。以下命令适用于新恢复的副本。现存 `bianliang_d12` 已通过试发布，可直接执行下方 SELECT。

```sh
pg_bin=/opt/homebrew/opt/postgresql@16/bin
"$pg_bin/createdb" -h 127.0.0.1 -p 5433 -U bianliang bianliang_d12
"$pg_bin/pg_restore" -h 127.0.0.1 -p 5433 -U bianliang   -d bianliang_d12 --no-owner .runtime/backups/bianliang_demo-20261124-pre-aisijia.dump
.venv/bin/python data/v2-patches/20261124-withdraw-aisijia-card/withdraw.py   postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d12
```

```sh
(cd server && BL_DATABASE_URL=postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d12   ../.venv/bin/python - <<'PY'
from pathlib import Path

from sqlalchemy import text

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.db import SessionLocal

directory = Path('../data/v2-patches/20261125-food-cards')
records = [record for path in sorted(directory.glob('*.json'))
           for record in parse_file(path.read_bytes(), path.stem)]

def validate(session, inputs):
    assert session.scalar(text('select current_database()')) == 'bianliang_d12'
    change_set = create_change_set(session, inputs, title='D12 美食卡片', source_note='公开网页参考资料')
    validate_change_set(session, change_set.change_set_id)
    checks = [(change.object_type, change.object_id, change.validation)
              for change in changes_for(session, change_set.change_set_id)]
    return change_set, checks

with SessionLocal.begin() as session:
    change_set, checks = validate(session, records)
    issues = [row for row in checks if row[2]['errors'] or row[2]['warnings']]
    print('issues', issues)
    assert not any(row[2]['errors'] for row in checks), issues
    result, _ = publish(session, change_set.change_set_id)
    print(result.status, result.change_set_id)

for label, inputs in [('原包重导', records), ('旧修订', [row for row in records if row[0] == 'catalog_item'])]:
    with SessionLocal() as session:
        change_set, checks = validate(session, inputs)
        print(label, [issue['code'] for _, _, check in checks for issue in check['errors']])
        try:
            publish(session, change_set.change_set_id)
            raise AssertionError('Replay unexpectedly published')
        except MaintenanceError as error:
            print(error.status_code, error.body['detail'], len(error.body.get('objects', [])))
        finally:
            session.rollback()
PY
)
```

```sh
"$pg_bin/psql" -X -h 127.0.0.1 -p 5433 -U bianliang -d bianliang_d12 <<'SQL'
select item_id, title, jsonb_array_length(media) as media_count, summary, revision
from catalog_items where item_type = 'food' and publish_status = 'published' order by item_id;

select count(*), count(distinct entry->>'media_id'), min(entry->>'media_id'), max(entry->>'media_id')
from catalog_items cross join lateral jsonb_array_elements(coalesce(media, '[]'::jsonb)) as images(entry)
where entry->>'media_id' between 'media_000501' and 'media_000524';
SQL

jq -r '.records[] | .media[]? | .path' data/v2-patches/20261125-food-cards/catalog_item.json |
  while IFS= read -r url; do
    curl -fsSL --max-time 20 -o /dev/null -w '%{http_code} %{content_type} %{url_effective}\n' "$url"
  done
```

## 副本验收结果

- 最终副本从指定备份恢复。撤下爱思嘉目录卡片后，已发布地点卡片数从 28 降到 27，地点记录仍为 `published`。最终包在新恢复的 `bianliang_d12_verify_4c2b9` 上验收，该副本现以 `bianliang_d12` 保留。
- 变更集 `04d52d36-c9f5-42eb-93fc-5545c1fdfeb5` 发布成功。29 条目录更新与 27 条来源创建在同一个变更集，校验 **0 错误、0 警告**，实存 55 条目录项与来源关联。
- 按 `item_id` 查询 29 项并与包逐项比较。29 条简介完全匹配，24 项各 1 图，5 项各 0 图，修订从 `1` 到 `2`。比对演示库只读快照，卡片的原有业务字段和 29 条 `foods.description` 与预期一致。
- 新增媒体 ID 连续为 `media_000501`–`media_000524`，在全部 `catalog_items.media` 中各出现一次。24 张图在发布前后普通 GET 均返回 HTTP 200 和 `image/*`，解码图像的 SHA-256 前后一致，24 张之间也互不重复。27 份原始网页的 SHA-256 已逐一复算。
- 原包第二次导入校验被拒。27 条新建来源均报 `object_already_exists`，变更集停在 `draft`，调用发布返回 `409 change_set_not_validated`。另把已存在的来源作为依赖，仅提交原包中的 29 条更新以验证修订门禁，发布返回 `409 revision_conflict`，逐项都是 `base_revision=1`、`current_revision=2`。两次探测事务均回滚。
- 有 7 张原站直链使用 HTTP，同路径的 HTTPS 请求握手失败。验收覆盖直链 GET，最终页面截图由 Claude 复核。
