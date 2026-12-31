# 基于 PostgreSQL 和 FastAPI 的新豆瓣电影评分与兴趣社区系统

本仓库为数据库课程大作业二的提交仓库 [new-douban](https://github.com/chenyunshu1031/new-douban)。项目以电影为例，实现作品检索、个人观影记录、评分统计和社区互动。所有业务数据保存在 PostgreSQL 中。

**仓库已包含 [10 部电影的清洗数据](data/sample/movies.douban.clean.json)和 20 条豆瓣短评摘录。** 下载并解压完整项目后，按[本地运行](#local-run)初始化数据库即可使用，无需另行下载数据、安装浏览器扩展或访问豆瓣。

## 功能

- 注册、登录、退出，在个人中心查看和管理自己的观影记录及豆列。
- 按片名搜索，组合多个标签筛选，分页浏览电影，查看导演、简介、评分人数和短评。
- 标记想看、在看或看过。每人每部电影可保留一条评分和一条短评，两者分别发表、修改和删除。
- 按作品实时统计本站均分、评分人数及一至五星分布。无人评分时显示“暂无评分”。
- 创建、编辑、删除豆列，添加或移除电影，填写推荐语，浏览其他用户的豆列。
- 给他人的本站短评点赞或取消点赞，关注用户，查看粉丝和好友动态。编辑评分或短评不会改变原发表顺序。

## 技术与目录

| 目录 | 内容 |
| --- | --- |
| [app/](app/) | Python、FastAPI、Psycopg 3 和原生 SQL，包含[账号](app/accounts.py)、[电影检索](app/catalog.py)、[评分与短评](app/activity.py)和[社区互动](app/community.py) |
| [app/templates/](app/templates/) 与 [app/static/](app/static/) | Jinja2 模板、样式和交互脚本，由 FastAPI 提供页面 |
| [database/](database/) | [建表入口](database/schema.sql)、[初始化模块](database/init/)、[评分视图](database/init/04_statistics.sql)、[权限](database/init/09_access.sql)和[查询示例](database/queries.sql) |
| [scripts/](scripts/) 与 [extension/](extension/) | [HTTPX 爬虫](scripts/collect_movies.py)、[浏览器扩展](extension/top250/)、[清洗](scripts/clean_movies.py)、[批次转换](scripts/prepare_top250.py)和[事务导入](scripts/import_top250.py) |
| [scripts/reproduce/](scripts/reproduce/) | 独立 PostgreSQL 实例的初始化、启动、停止与实库验证 |
| [data/sample/](data/sample/) | [真实电影 JSON](data/sample/movies.douban.clean.json)、采集步骤和清洗规则 |
| [tests/](tests/) | 自动化测试、浏览器检查和测试专用合成数据 |
| [docs/](docs/) | 数据库设计文档、ER 图及系统测试记录 |

<a id="local-run"></a>

## 本地运行

以下步骤适用于 Windows PowerShell，已在 64 位 Python 3.13.7 和 PostgreSQL 14.24 环境中验证。使用普通用户将项目解压到可写目录，在包含 `requirements.txt` 的仓库根目录打开 PowerShell。网站不依赖 Node.js。

### 1. 准备环境

安装 Python 3.13 和 PostgreSQL 14，确保同一版本的 `initdb`、`pg_ctl` 和 `postgres` 可用。若 PostgreSQL 未加入 PATH，可先在当前终端执行以下命令，把示例路径换成实际安装目录。

```powershell
$env:Path = "C:\Program Files\PostgreSQL\14\bin;$env:Path"
```

检查工具版本，创建虚拟环境并安装[项目依赖](requirements.txt)。

```powershell
initdb --version
pg_ctl --version
postgres --version
py -3.13 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install -r requirements.txt
& $python -m pip check
```

没有 `py` 启动器时，先用 `python --version` 确认版本为 3.13，再用 `python -m venv .venv` 创建环境。以下命令直接调用虚拟环境中的 Python，无需激活脚本。

### 2. 检查示例数据

```powershell
& $python -E -s -B -X utf8 -m scripts.check_sample
```

程序默认读取 `data/sample/movies.douban.clean.json`，不联网、不连接数据库。输出应包含 `films=10`、`reviews=20` 和 `PASS batches=1+9`。如果找不到文件，先检查工作目录和下载内容是否完整。

### 3. 首次建库与导入

```powershell
& $python -E -s -B -X utf8 -m scripts.reproduce create
```

按提示为新实例设置并确认专用密码，使用至少 14 个可打印 ASCII 字符。输入时不回显。请记住该密码，后续启动时使用。无需输入原有 PostgreSQL 服务的密码。

程序在 `.pj2-local` 中初始化独立实例，创建 `new_douban_repro` 和项目角色，建立 24 张表、9 个视图、26 个函数和 13 个触发器。随后在一个事务内导入两批电影，重复导入并[逐部核对](database/check_movies.sql)。出现 `PJ2_CREATE_OK` 表示初始化完成，实例会自动停止。

[建表总脚本](database/schema.sql)通过 psql 引用 [SQL 模块](database/init/)。上述 [Python 初始化程序](scripts/reproduce/install.py)直接按顺序执行相同的模块，并负责建库和权限配置。无需另外在 pgAdmin 中执行总脚本。详见[数据库说明](database/README.md)。

### 4. 启动与再次运行

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -E -s -B -X utf8 -m scripts.reproduce serve
```

输入第 3 步设置的密码，打开 [http://127.0.0.1:18012/](http://127.0.0.1:18012/)。运行时保持终端开启，按 Ctrl+C 停止网站和独立实例。下次在同一目录执行第 4 步即可，已注册的账号和观影记录会保留。若第 1 步临时设置了 PATH，新开终端后需再次设置。

首次使用可以按以下顺序检查功能。

1. 电影库应显示 10 部作品。搜索“星”，同时选择“科幻”和“冒险”，应只剩《星际穿越》。
2. 打开详情页查看豆瓣评分和两条外部短评。初始本站评分人数为 0，高分榜为空。注册网站账号后打 5 星，再改为 2 星，核对评分分布和榜单。
3. 发表短评、创建豆列并加入电影。用另一浏览器会话注册第二个账号，关注第一位用户，查看好友动态并给短评点赞。

### 5. 运行选项

| 选项 | 默认值 | 使用方法 |
| --- | --- | --- |
| `--db-port` | `55432` | 首次设置后，`serve` 沿用同一端口。不要使用 5432。 |
| `--web-port` | `18012` | 与数据库端口分开，按实际端口访问网站。 |
| `--state` | `.pj2-local` 或新的验证目录 | `create` 与 `verify` 需要全新目录，`serve` 指向已初始化的目录。 |
| `--pg-bin` | 从 PATH 查找 | 安装多个版本时，明确指定 PostgreSQL 14 的程序目录。 |

默认端口被占用时可选用两个空闲高端口，例如 `--db-port 55439 --web-port 18017`。初始化中断时保留原目录排查，换一个新的 `--state` 路径重试。原开发库脚本有专用库名、路径和标记检查，新环境请使用 `scripts.reproduce`。

## 数据采集与清洗

1. 从已打开的豆瓣 Top250 榜单提取前 10 部电影的条目编号、链接和榜单字段。
2. 自动请求详情页遇到验证跳转后停止。实际使用人工辅助采集，由程序解析 1 份已保存的 HTML 和 9 个已打开并选中的详情页。
3. 按条目编号合并榜单与详情，核对片名和年份，整理上映日期、导演、标签和短评，生成仓库内的清洗 JSON。
4. 导入时分别保存外部评分和本站评分。高分榜与星级分布仅使用本站用户的有效评分。

[样例与采集说明](data/sample/README.md)列出了采集步骤、来源标记、清洗规则和入库核对值。原始网页、浏览器配置和个人账号未随项目提供。

## 测试

**离线测试**　在第 1 步完成后即可运行，无需启动数据库。

```powershell
& $python -E -s -B -X utf8 -m pytest -q -rs -p no:cacheprovider
```

测试默认读取仓库内的 JSON。依赖原始 HTML、榜单快照或可选浏览器环境的用例在缺少相应材料时会跳过，`-rs` 会列出原因。

**七类实库测试**　以下命令使用单独的验证目录和端口，不需要先运行 `create` 或 `serve`。

```powershell
& $python -E -s -B -X utf8 -u -m scripts.reproduce verify --db-port 55439 --web-port 18017
```

程序完成建库和数据导入后，重启独立数据库实例，执行[七类测试](docs/S10_TESTS.md)，并通过 HTTP 请求检查网站响应。

全部通过后，终端显示 `PJ2_S10_OK  7/7`，程序退出码为 0。测试账号及互动记录随事务回滚，独立实例自动停止，验证目录保留。

## 项目文档

| 文档 | 内容 |
|---|---|
| [数据库设计文档](docs/DATABASE_DESIGN.md) | 需求分析、关系模式、数据字典、完整性约束及索引设计 |
| [完整 ER 图](docs/diagrams/final/er-all.svg) | 24 张表及其关联关系。下载项目后可在浏览器中打开[交互版 ER 图](docs/diagrams/final/ER.html) |
| [测试用例及结果](docs/S10_TESTS.md) | 七类测试的步骤、输入、预期输出、实际结果及关键截图 |
| [AI 使用日志](AI_USAGE_LOG.md) | 主要开发任务、提示词、生成结果及修改记录 |
| [示例数据说明](data/sample/README.md) | 数据来源、采集过程、清洗规则及导入结果 |

评分聚合与查询性能的补充数据见[实验记录与执行计划](docs/experiments/README.md)，复现方法见[实验脚本说明](scripts/bench/README.md)。
