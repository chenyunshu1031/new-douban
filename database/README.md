# PostgreSQL 初始化与结构

推荐从[根目录运行说明](../README.md)执行 `python -m scripts.reproduce create`。程序用新的 PostgreSQL 14 独立实例和 `new_douban_repro` 数据库，按固定顺序执行 [init](init/) 下的 SQL，完成权限检查、样例导入和重放核验。已有实例使用 `serve`。从零复核使用 `verify`。

[数据库设计文档](../docs/DATABASE_DESIGN.md) · [完整 ER 图](../docs/diagrams/final/er-all.svg) · [测试结果](../docs/S10_TESTS.md)

## 两种初始化入口

- [schema.sql](schema.sql) 是原生 psql 总脚本。它检查数据库标记、迁移者、角色权限和空模式条件，再用 `\ir` 引入 12 个模块。已存在的版本只做核对。它要求原开发环境的专用标记、角色和连接条件，请勿直接在现有数据库上执行。
- [独立安装程序](../scripts/reproduce/install.py) 在受保护的新实例中管理角色和事务，调用上述 12 个模块。运行账号、目录标识和回环地址由[实例检查](../scripts/reproduce/cluster.py)核实。该实例的角色与原 PostgreSQL 集群隔离，建库后的启动不要求迁移账号。安装后的 6 个角色均为 NOLOGIN。原开发实例另设专用迁移角色，因此其初次建库记录为 7 个角色。

| 模块 | 内容 |
|---|---|
| [01](init/01_tables.sql) | 24 张表、109 列、主外键、唯一性、范围检查和 12 个补充索引 |
| [01b](init/01b_title.sql) | 为在架作品的片名建立非唯一的部分索引。含 33 个约束索引，当前共 46 个索引 |
| [02](init/02_internal.sql) 和 [03](init/03_triggers.sql) | 状态切换、时间与身份限制、自点赞、会话和来源观测校验 |
| [04](init/04_statistics.sql) 和 [05](init/05_public.sql) | 本站评分与外部观测分离，按作品聚合统计，提供目录、短评、用户、豆列及回执等查询 |
| [06](init/06_sessions.sql)、[07](init/07_community.sql) 和 [07b](init/07b_social.sql) | 注册、会话、互动、关注、动态、豆列编辑和本人点赞状态 |
| [08](init/08_import.sql) | 受控导入入口，按来源及批次识别重复、冲突与新增观测 |
| [09](init/09_access.sql) 和 [10](init/10_verify.sql) | 收紧基础对象权限，核对对象和授权 |

[字段级字典](../docs/DATABASE_DESIGN.md#dictionary)包含类型、必填性、主外键、约束、含义及设计理由。另见[参数化 SQL 示例](queries.sql)与[只读样例查询](check_movies.sql)。

新安装自动执行 01b。已有独立实例执行 `serve` 时不会自动改动结构。需要比较两个版本时，在新目录运行 [片名与标签对照实验](../docs/experiments/README.md#catalog-search)，不需要移除已有索引。

`s2/` 仅保留 psql 总脚本依赖及原初始化隔离测试。其保护条件绑定原专用实例，正式复现流程不执行其中的建库命令。请勿放宽保护条件，也不要把口令写进 SQL、代码或仓库。
