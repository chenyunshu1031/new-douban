"""Validate the course JSON with the importer's checks. No HTTP, database or file writes."""
import argparse
from pathlib import Path
from .movie_io import read, require
from .prepare_top250 import batches, report


def main():
    cli = argparse.ArgumentParser(description="离线核对电影样例与导入批次")
    cli.add_argument("--sample", type=Path, default=Path("data/sample/movies.douban.clean.json"))
    args = cli.parse_args()
    if not args.sample.is_file():
        cli.exit(2, "未找到课程清洗文件。用 --sample 指定本地文件路径。\n")
    try:
        data = read(args.sample)
        parts = batches(data)
        require([len(p["records"]) for p in parts] == [1, 9], "wrong batch sizes")
        report(data)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError) as exc:
        cli.exit(1, f"清洗文件未通过导入校验（{type(exc).__name__}）。请核对版本、字段与来源。\n")
    print("PASS batches=1+9 database_access=false")


if __name__ == "__main__":
    main()
