# 电影示例数据与采集说明

本目录包含 [movies.douban.clean.json](movies.douban.clean.json)，格式为 `pj2.movie_sample.v1`，标记为 `synthetic=false`。文件记录了本次课程实验采集的 10 部电影及 20 条短评摘录。评分和人数为采集时的观测值，启动网站不会向豆瓣请求更新。

## 使用仓库内的样例

在仓库根目录完成 [Python 与 PostgreSQL 环境配置](../../README.md#local-run)后，执行以下命令。首次运行依次检查文件、建库导入、启动网站。已有实例只需执行最后一条命令。

```powershell
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.check_sample
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.reproduce create
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.reproduce serve
```

默认访问 [http://127.0.0.1:18012/](http://127.0.0.1:18012/)。如需核对另一份同格式的课程样例，可给 `check_sample`、`create` 或 `verify` 追加 `--sample "文件完整路径"`。已建库的 `serve` 直接读取 PostgreSQL，更换 JSON 不会更新原数据库。

## 采集方式与实际结果

本次使用豆瓣 Top250 榜单前 10 部电影。详情页由人工打开或保存，程序负责提取字段、合并记录、清洗和入库。榜单和详情按豆瓣条目编号 `external_id` 关联，最终得到 10 部电影。

| 环节 | 人工操作与程序处理 | 实际结果 |
|---|---|---|
| 自动请求详情页 | [HTTPX 爬虫](../../scripts/collect_movies.py)和[浏览器采集程序](../../scripts/browser_movies.py)请求首部电影时收到 HTTP 302 验证跳转。扩展自动请求详情页时也发生跳转，程序随即停止。 | 自动请求成功取得的详情为 **0 部** |
| 榜单提取 | 人工打开榜单并点击提取。[扩展](../../extension/top250/top250.js)从可见 DOM 读取排名、片名、条目链接及榜单评分等信息。 | 10 条榜单记录 |
| 已保存页面解析 | 人工保存《肖申克的救赎》的 HTML，[Python 解析器](../../scripts/douban_detail.py)读取本地文件。 | 1 部，`saved_html` |
| 已选页面批量解析 | 人工打开并选中详情页，[扩展](../../extension/top250/detail.js)提取导演、上映日期、标签、简介、评分、评价人数及短评。 | 分两次取得 5 部和 4 部，合计 9 部，`selected_detail_dom` |
| 合并与导入 | Python 按条目编号合并榜单与详情，去重并校验后生成 JSON。导入程序按详情来源分组，在同一事务内写入 PostgreSQL。 | 10 条作品映射、10 项外部评分、20 条外部短评 |

## 采集记录与离线核验

[清洗文件](movies.douban.clean.json)的 `board.list_url`、`board.list_method` 和 `board.list_observed_at` 分别记录榜单地址、提取方式和观测时间。每部电影的 `locator`、`method` 和 `observed_at` 记录详情页来源。以下为各次解析的代表条目，时间均为 UTC。

| 电影 | 豆瓣条目编号 | 详情来源 | 详情观测时间 |
|---|---|---|---|
| 肖申克的救赎 | 1292052 | 本地 HTML | 2026-12-26 14:54:56 |
| 星际穿越 | 1889243 | 首批选中页面 | 2026-12-26 17:02:30.592 |
| 霸王别姬 | 1291546 | 第二批选中页面 | 2026-12-26 17:20:54.424 |

在仓库根目录运行 `scripts.check_sample` 可离线复核文件中的来源分类、必填字段和批次划分。以下为本批样例的实测输出节选。

```text
PASS films=10 saved_html=1 selected_detail_dom=9 list_dom=10 synopsis=10 reviews=20
PASS unique_tags=16 tag_links=32 directors=9 credits=10 release_events=24
PASS batches=1+9 database_access=false
```

离线校验只检查已保存的数据，不会重新请求豆瓣或连接 PostgreSQL。数据库中的实际导入结果见[入库与核对](#入库与核对)。

## 采集过程

以下步骤说明本次数据的取得方式，运行网站时可以跳过。原始 HTML、榜单快照及中间文件保存在仓库外。只在允许使用的范围内处理页面，遇到登录、验证或访问限制时停止。

### 1. 记录榜单

实际操作时，在项目根目录启动[本机接收程序](../../scripts/top250_bridge.py)，保持终端开启。

```powershell
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.top250_bridge
```

看到 `READY 127.0.0.1:8015` 后，在 Edge 的扩展管理页加载已解压的 [extension/top250](../../extension/top250/) 目录。在已正常打开的榜单首页选择“当前榜单”→“提取当前榜单”。扩展从可见 DOM 读取前 10 个条目，交由 [top250_list.py](../../scripts/top250_list.py) 校验并去重，来源标为 `top250_visible_dom`。榜单短句不会作为简介或短评导入。

### 2. 解析详情页

- **已保存 HTML（1 部）**。《肖申克的救赎》使用[详情解析器](../../scripts/douban_detail.py)读取本地页面。先运行 `scripts.collect_movies --html`，再将输出路径传给 [clean_movies.py](../../scripts/clean_movies.py) 的 `--raw` 参数，生成 `saved_html` 记录。扩展中的“本地预览”只供查看，不会保存这组记录。
- **已选详情页（9 部）**。在同一个 Edge 窗口按住 Ctrl 选中已正常打开的详情标签页，选择“已选详情”→“批量解析已选详情”。扩展读取选中页面，标记为 `selected_detail_dom`，不自动打开或刷新详情页。

本地 HTML 处理示例。将示例路径换成仓库外实际保存的文件，运行第二条命令时，粘贴第一条输出中 `file=` 后面的完整路径，不加引号。

```powershell
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.collect_movies --html "D:\sample\1292052.html"
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.clean_movies --raw (Read-Host "原始 JSON 完整路径")
```

### 3. 合并与清洗

[详情合并程序](../../scripts/top250_details.py)按豆瓣条目编号关联榜单和详情，并核对片名、年份及来源链接。处理完成后用 Ctrl+C 停止接收程序。具备上述原始记录和中间文件时，可在仓库根目录核对合并结果，并将清洗副本输出到仓库外。

```powershell
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.top250_details --verify
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m scripts.prepare_top250 --output "..\movies.rebuilt.json"
```

[转换程序](../../scripts/prepare_top250.py)会核对本批 10 个条目的编号、顺序和详情来源。榜单发生变化时，新采集的记录可能无法通过本批校验。只下载仓库时使用 `scripts.check_sample` 验证成品即可。

| 字段 | 处理规则 |
|---|---|
| 剧情简介 | 从详情页提取简介，合并连续空白并去除首尾空白。长度不超过 160 个字符时保留原文，超过时取前 159 个字符，去掉末尾空白后加“…”。本批 10 条简介均为 160 个字符的摘录，含省略号。 |
| 上映日期 | 保留 24 条上映信息，优先选择片名所示年份内最早的日期。 |
| 导演与标签 | 核对导演署名，合并电影类型和成员标签，去除重复标签。 |
| 评分与人数 | 榜单和详情的观测时间、评分人数分别保存。展示采用详情观测值。 |
| 缺失字段 | 《阿甘正传》《美丽人生》的片长保留为 NULL。两部电影的评分量表边界参照同源其余 8 部一致的 2～10 范围，标记为 `same_source_consensus`，分数和人数仍取自各自详情。 |
| 示例短评 | 按评论键和正文去重，每部保留 2 条摘录，只存评论键与正文。 |

160 个字符是本批样例的摘录长度。[数据库约束](../../database/init/01_tables.sql)允许 `works.synopsis` 保存 1 至 20,000 个字符，且内容不能全为空白。

## 入库与核对

[导入程序](../../scripts/import_top250.py)按详情来源分为 1 部和 9 部两批，在同一事务内提交。数据库独立存放豆瓣参考评分和本站用户评分，外部短评不计入本站短评数。

| 项目 | 预期及既有实测 |
|---|---|
| 电影及资料 | 10 部电影、10 条简介、9 位导演、10 条署名、16 个标签、32 条标签关联 |
| 评分与短评 | 10 项外部评分、20 条外部短评。初次导入后每部本站 0 票，均分 NULL，本站短评 0 条 |
| 重放与回滚 | 重放不增加条目或复制外部观测。历史故障试验把最后一条评分改为 11，触发 23514，两批全部回滚 |

[只读验收查询](../../database/check_movies.sql) · [七类测试与实际结果](../../docs/S10_TESTS.md)

## 数据范围

样例用于数据库课程的本地运行与验收。样例文件中的 `policy_ref` 指向本节。导入程序兼容旧版样例，转换批次时沿用数据库原有的来源标记。仓库提供样例不代表已取得豆瓣或内容作者的再分发授权。请勿将原始页面、浏览器凭据或个人账号加入仓库。[合成测试数据](../../tests/fixtures/)仅供自动化测试使用。
