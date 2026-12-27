# 基于 PostgreSQL 和 FastAPI 的新豆瓣电影评分与兴趣社区系统

本仓库为数据库课程大作业二的提交仓库 [new-douban](https://github.com/chenyunshu1031/new-douban)。数据库设计文档、测试用例和实验结果保存在 `docs/` 中，AI 使用记录见 [AI_USAGE_LOG.md](AI_USAGE_LOG.md)。项目报告和课程用清洗数据单独保存。

本项目以电影为例，实现作品检索、个人观影记录、评分统计和社区互动。所有业务数据保存在 PostgreSQL 中。网站分别展示豆瓣参考评分和本站评分，本站高分榜只统计本站用户的有效评分。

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
| [tests/](tests/) | 自动化测试、浏览器检查和测试专用合成数据 |
| [docs/](docs/) | 数据库设计、ER 图、测试用例、查询实验及执行计划 |

## 本地运行

已在 Windows、64 位 Python 3.13.7 和 PostgreSQL 14.24 上验证。只运行源码离线测试可直接完成第 1 步后转到“测试”。启动完整网站或执行七类实库测试还需要 PostgreSQL 14 和单独提供的真实样例。

### 1. 准备环境

将仓库放在可写目录，使用普通用户在仓库根目录打开 PowerShell。依赖版本见 [requirements.txt](requirements.txt)。

```powershell
py -3.13 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install -r requirements.txt
& $python -m pip check
```

没有 `py` 启动器时，确认 `python --version` 为 3.13 后使用 `python -m venv .venv`。每次新开终端，重新执行定义 `$python` 的一行。

准备同一安装目录下的 `initdb`、`pg_ctl` 和 `postgres`。将它们所在的 `bin` 目录加入 PATH，或给下文每条 `scripts.reproduce` 命令附加 `--pg-bin "PostgreSQL 14 的 bin 目录"`。独立实例无需使用已有数据库的账号或服务。网站运行不依赖 Node.js。

### 2. 准备示例数据

真实电影的清洗 JSON、简介、短评正文及原始网页不随公开仓库分发。取得获准使用的课程样例后，将文件放在 `data/sample/movies.douban.clean.json`。也可在仓库外保存，在 `check_sample`、`create` 和 `verify` 命令末尾追加 `--sample "清洗 JSON 的完整路径"`。

```powershell
& $python -E -s -B -X utf8 -m scripts.check_sample
```

该命令只读取文件，不建库、不联网。正式样例包含 10 部电影和 20 条外部短评。项目保留了 HTTPX 爬虫。详情页自动请求遇到验证跳转后停止，实际详情由程序解析人工打开的页面。来源、清洗规则和验证方法见[样例说明](data/sample/README.md)。测试夹具仅供自动化测试使用。

### 3. 建库与导入

```powershell
& $python -E -s -B -X utf8 -m scripts.reproduce create
```

按终端提示为新实例设置专用密码，至少 14 个可打印 ASCII 字符。程序在新目录 `.pj2-local` 中建立仅监听本机的 PostgreSQL 实例，创建 `new_douban_repro` 和项目角色，依次初始化 24 张表、9 个视图、26 个函数与 13 个触发器。

导入程序在一个事务内提交两批电影，再重复导入并[逐部核对](database/check_movies.sql)。输出 `PJ2_CREATE_OK` 后实例停止。已有目录不会被覆盖。详细步骤见[数据库初始化说明](database/README.md)。

### 4. 启动与再次运行

```powershell
& $python -E -s -B -X utf8 -m scripts.reproduce serve
```

输入第 3 步的专用密码后，在浏览器打开 `http://127.0.0.1:18012/`。保持终端开启。按 Ctrl+C 可正常停止网站及本次实例。下次使用同一数据目录执行 `serve`，已有用户记录会保留。

1. 搜索“星”，同时选择“科幻”和“冒险”，打开《星际穿越》详情，分别查看两种评分。
2. 注册后标记“看过”，写短评并打 5 星。改为 2 星，核对总人数和分布。撤销评分后，短评仍应保留。
3. 把电影加入豆列，编辑推荐语。另一个账号可以查看豆列、关注作者并给短评点赞。删评后再检查点赞和动态。

### 5. 运行约束

| 选项 | 默认值 | 使用方法 |
| --- | --- | --- |
| `--db-port` | `55432` | 首次设置后，`serve` 沿用同一端口。不要使用 5432。 |
| `--web-port` | `18012` | 与数据库端口分开，按实际端口访问网站。 |
| `--state` | `.pj2-local` 或新的验证目录 | `create` 与 `verify` 需要全新目录，`serve` 指向已初始化的目录。 |
| `--pg-bin` | 从 PATH 查找 | 安装多个版本时，明确指定 PostgreSQL 14 的程序目录。 |

默认端口被占用时可选用两个空闲高端口，例如 `--db-port 55439 --web-port 18017`。初始化中断时保留原目录排查，换一个新的 `--state` 路径重试。原开发库脚本有专用库名、路径和标记检查，新环境请使用 `scripts.reproduce`。

## 测试

**离线测试**　安装依赖后，在仓库根目录执行以下命令，无需连接数据库。

```powershell
& $python -E -s -B -X utf8 -m pytest -q -rs -p no:cacheprovider
```

缺少原始页面、清洗数据或可选浏览器环境时，相应用例显示跳过。外置清洗文件可通过 PowerShell 变量 `$env:PJ2_TEST_SAMPLE` 指定完整路径。

**七类实库测试**　准备好真实样例后，先关闭日常体验站或另选端口，再执行以下命令。

```powershell
& $python -E -s -B -X utf8 -u -m scripts.reproduce verify
```

该命令创建独立实例，验证导入与查询、账号、搜索筛选、评分短评、数据库约束、评分统计和社区互动，并检查停库重启与 HTTP 访问。成功时退出码为 0，末行包含 `PJ2_S10_OK  7/7`。测试账号与互动回滚，实例停止，验证目录保留，临时密码不保存。

测试步骤、输入、预期输出及实际结果见[七类测试记录](docs/S10_TESTS.md)。对应程序见[实库测试](scripts/reproduce/checks.py)。多表连接与索引实验另用独立数据库和合成数据，详见[实验脚本说明](scripts/bench/README.md)。

## 大作业二提交文档

- [数据库设计文档](docs/DATABASE_DESIGN.md) · [独立 PDF](docs/新豆瓣数据库设计.pdf)
- [完整 ER 图](docs/diagrams/final/er-all.svg) · [交互版 ER 图](docs/diagrams/final/ER.html)（下载项目后在浏览器中打开）
- [测试用例及结果](docs/S10_TESTS.md) · [查询实验及执行计划](docs/experiments/README.md)
- [AI 使用日志节选](AI_USAGE_LOG.md) · [清洗样例说明](data/sample/README.md)
