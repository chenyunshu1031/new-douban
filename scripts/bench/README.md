# 独立的 PostgreSQL 实验

[数据规模、图表和可直接查看的计划](../../docs/experiments/README.md)随源码提供。网站复现和七类验收无需运行这里的程序。

[片名与标签复测](../../docs/experiments/README.md#catalog-search)使用独立入口 `python -m scripts.bench.search`，直接比较原查询与新版应用 SQL。下文的原实验保留 33、39、45 个索引的三组配置，以便复核历史数据。

[造数脚本](seed.sql)生成合成数据。[查询构造](cases.py)读取项目建表、索引、视图与动态函数定义，组合三种规模和三组索引。[实验库管理](database.py)检查实例和数据库标记。[测量程序](measure.py)核对聚合、计划和写入回滚。[图表程序](report.py)读取完整实验目录生成图表。

## 可离线进行的检查

在仓库根目录按[主说明](../../README.md)准备虚拟环境并定义 `$python`，再执行以下命令。

```powershell
& $python -E -s -B -X utf8 -m pytest -q -p no:cacheprovider tests/test_s9_bench.py
```

## 原实验运行条件

原测量使用本机专用的 PostgreSQL 14.24 课程实例、受控的非登录属主 `pj2_owner` 以及标记为实验用途的 `new_douban_bench`。管理员只用于核对实例、建立实验库并收紧权限。程序不接受任意数据库名。独立网站复现库不提供此实验环境。

以下为原实验的运行记录，限已配置的专用环境。首次执行会创建独立库。已有正确标记的实验库重测时省略 `--create`。请保留库名、角色、路径、标记与版本检查。

```powershell
& $python -E -s -B -X utf8 -m scripts.bench --create
```

造数后保留九组基准。写入实验使用专用合成键并回滚。运行完成后，仅对带完整样本和成功记录的实验输出目录执行 `python -m scripts.bench.report "完整实验目录"`。仓库内精选的计划及汇总表可直接查阅，未附大体积全量计划和私人运行日志。
