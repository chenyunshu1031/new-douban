"""One local S3 entry point. Synthetic batches are always tested and rolled back."""
import argparse
from datetime import datetime
from getpass import getpass, GetPassWarning
import os
from pathlib import Path
import sys
import traceback
import warnings

import psycopg

from .browser_movies import collect_headed
from .clean_movies import clean
from .collect_movies import saved_pages, synthetic_batch
from .extension_input import METHOD as EXTENSION_LOCAL
from .movie_db import DB, HOST, PORT, connect, guard, match_views, role, stage_local
from .movie_io import (LOCAL_POLICY, PROJECT, RAW, REAL, SAMPLE, TOP250, local_only,
                       private_path, read, require, write_new)
from .verify_movies import verify, verify_local


def checked_batch(raw_path, clean_path=None, commit=False, html=None):
    if html:
        raw = saved_pages(html)
    elif raw_path == RAW and not raw_path.exists():
        raw = synthetic_batch()
    else:
        raw = read(local_only(raw_path))
    batch = clean(raw)
    if batch.get("method") == TOP250:
        # A file is not evidence of a new automatic visit. The live receiver owns both stages.
        require(not commit, "extension_commit_requires_live_session")
    if batch["synthetic"]:
        require(not commit, "cannot_commit_synthetic")
        if batch.get("method") == EXTENSION_LOCAL:
            if clean_path:
                local_only(clean_path)
        else:
            require(raw == synthetic_batch(), "fixture_file_mismatch")
            clean_path = clean_path or SAMPLE
    else:
        if clean_path:
            local_only(clean_path)
        if batch["issues"]:
            issue = batch["issues"][0]
            raise ValueError(f"invalid_row_{issue['row']}_{issue['code']}")
        require(batch["counts"]["valid"] == batch["counts"]["input"], "incomplete_batch")
    if clean_path:
        require(read(clean_path) == batch, "clean_file_mismatch")
    require(batch["records"], "empty_batch")
    if not batch["synthetic"]:
        # A failed parse must not occupy the filenames needed by a corrected file.
        if html:
            write_new(private_path(raw, "raw"), raw)
        if not clean_path and batch.get("method") != TOP250:
            write_new(private_path(raw, "clean"), batch)
    return batch


def run(conn, batch, args, log):
    if batch["synthetic"]:
        require(not args.commit, "cannot_commit_synthetic")
        if args.test_local or batch.get("method") == EXTENSION_LOCAL:
            verify_local(conn, batch, log)
        else:
            verify(conn, batch, log)
        return

    require(batch["source"] == REAL and batch["policy_ref"] == LOCAL_POLICY
            and batch["synthetic"] is False and not batch["issues"], "source_mismatch")
    require(batch.get("method") != TOP250, "extension_file_for_offline_check_only")
    with conn.transaction(force_rollback=not args.commit):
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        guard(conn)
        ids, source, reviews, votes, new = stage_local(conn, batch)
        log(f"PASS checked={len(ids)} external_reviews={reviews} local_votes={votes} "
            f"new={new} replay_same_ids=true")
        if batch.get("method") == "saved_html":
            log("PASS inside_transaction=true catalog_credits_tags_summary=true "
                "reference_score_voters=true external_review_texts=true")
    if not args.commit:
        log("PASS dry_run_rolled_back=true")
        return ids if new else {}

    log(f"COMMITTED batch={batch['batch_key']}")
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        reviews, votes = match_views(conn, batch, ids, source, new=False)
        for row in batch["records"]:
            item = row["item"]
            wid, _ = ids[item["external_id"]]
            print(f"{wid} | {item['title']} | {item['release_value']} | "
                  f"豆瓣 {item['rating']['score']} | 外部短评 {len(item['reviews'])} 条")
        log(f"PASS readback={len(ids)} external_ratings={len(ids)} external_reviews={reviews} local_votes={votes}")


def saved_report(batch, log):
    """Report reproducible field counts without copying the HTML or any short review text."""
    log("MANUAL_HTML_FALLBACK automatic_fetch=false observed_at=file_mtime")
    for record in batch["records"]:
        item = record["item"]
        dates = record.get("release_dates", [])
        rating = item["rating"]
        log(f"PASS subject={item['external_id']} observed_at={record['observed_at']} "
            f"release_events={len(dates)} primary={item['release_value']} "
            f"primary_from={record.get('release_source', 'legacy')} "
            f"directors={len(item['creators'])} tags={len(item['tags'])} "
            f"synopsis_chars={len(item['synopsis'])} runtime_min={item['details']['runtime_min']} "
            f"score={rating['score']} voters={rating['voter_count']} reviews={len(item['reviews'])}")
        if "structured_voters" in record:
            log(f"NOTE source={record['voter_source']} selected={rating['voter_count']} "
                f"jsonld_ratingCount={record['structured_voters']} "
                f"difference={rating['voter_count'] - record['structured_voters']}")


def verify_saved_rollback(conn, batch, ids, log):
    """Recheck only works and receipts allocated by the just-rolled-back manual trial."""
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        role(conn, "pj2_admin")
        works = [pair[0] for pair in ids.values()]
        require(not conn.execute("SELECT 1 FROM pj2.works WHERE work_id=ANY(%s::bigint[])",
                                 (works,)).fetchone(), "manual_works_not_rolled_back")
        require(not conn.execute("""SELECT 1 FROM pj2.v_import_receipts
                                   WHERE source_code=%s AND namespace='movie' AND batch_key=%s
                                     AND external_id=ANY(%s::text[])""",
                                 (batch["source"], batch["batch_key"], list(ids))).fetchone(),
                "manual_receipts_not_rolled_back")
    log("PASS read_only_after_rollback=true residual_trial_works=0 residual_trial_receipts=0")


def password_prompt():
    require(sys.stdin.isatty(), "interactive_console_required")
    for key in list(os.environ):
        if key.startswith("PG") or key == "SSLKEYLOGFILE":
            os.environ.pop(key, None)
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass("请在此输入本机 postgres 管理员密码并回车（不回显） > ")


def authenticate():
    return connect(password_prompt())


def main():
    cli = argparse.ArgumentParser(description="只连接 new_douban_test。默认测试回滚。")
    inputs = cli.add_mutually_exclusive_group()
    inputs.add_argument("--raw", type=Path, help="采集脚本生成的电影摘录")
    inputs.add_argument("--html", nargs="+", type=Path, help="已取得的公开电影 HTML，离线解析")
    inputs.add_argument("--playwright", metavar="ID", help="有界面 Edge 自动访问一部公开电影并清洗，显式 --commit 才连接数据库")
    inputs.add_argument("--test-local", action="store_true", help="用合成数据自动测试新流程，强制回滚")
    cli.add_argument("--clean", type=Path, help="可选，核对已有清洗文件")
    cli.add_argument("--commit", action="store_true", help="提交真实电影，供本机测试库查询")
    cli.add_argument("--offline", action="store_true", help="只解析和清洗，不连接数据库")
    cli.add_argument("--evidence", action="store_true", help="在项目仓库外保存脱敏核验日志")
    args = cli.parse_args()
    if args.playwright is not None and not args.playwright:
        cli.error("--playwright 需要有效的数字条目号")
    if args.commit and (args.offline or not (args.raw or args.html or args.playwright)):
        cli.error("提交须明确选择真实 --playwright、--html 或 --raw，不能与离线检查或合成测试同时使用")
    if args.playwright and (args.clean or args.offline):
        cli.error("--playwright 主动访问公开页面，不能与离线或已有清洗文件同时使用")
    if args.test_local and (args.clean or args.offline):
        cli.error("--test-local 只使用内置自动化测试样例并连接测试库")
    path = None
    if args.evidence:
        folder = PROJECT / "02_实验过程与证据" / "S3"
        require(folder.parent.is_dir(), "missing_evidence_root")
        folder.mkdir(exist_ok=True)
        path = folder / f"s3-{datetime.now():%Y%m%d-%H%M%S-%f}.log"
        path.touch(exist_ok=False)

    def log(message):
        print(message, flush=True)
        if path:
            with path.open("a", encoding="utf-8") as out:
                out.write(message + "\n")

    try:
        raw_path = args.raw or RAW
        if args.playwright:
            raw = collect_headed(args.playwright, log)
            require(raw["method"] == "playwright_headed" and raw["synthetic"] is False
                    and [r["external_id"] for r in raw["records"]] == [args.playwright],
                    "browser_source_mismatch")
            raw_path = private_path(raw, "raw")
            write_new(raw_path, raw)
        batch = checked_batch(raw_path, args.clean, args.commit, args.html)
        log(f"PJ2 S3 | {HOST}:{PORT}/{DB} | synthetic={batch['synthetic']} commit={args.commit}")
        method = batch.get("method", "synthetic")
        log(f"PASS input={batch['counts']} source={batch['source']} method={method}")
        if method == "saved_html":
            saved_report(batch, log)
        if args.playwright and not args.commit:
            log("PJ2_S3_BROWSER_COLLECTED_ONLY")
            return 0
        if args.offline:
            log("PJ2_S3_OFFLINE_ONLY")
            return 0
        require(method != TOP250, "extension_file_for_offline_check_only")
        with authenticate() as conn:
            trial_ids = run(conn, batch, args, log)
            if method == "saved_html" and not args.commit and trial_ids:
                verify_saved_rollback(conn, batch, trial_ids, log)
        if args.playwright:
            log(f"PJ2_S3_BROWSER_VERIFIED subject={args.playwright} live_fetch=true commit=true readback=true")
        elif method == "saved_html":
            log(f"PJ2_S3_MANUAL_VERIFIED automatic_fetch=false commit={args.commit}")
        elif method == EXTENSION_LOCAL:
            log("LOCAL_EXTENSION_TEST synthetic=true committed=false live_fetch=false")
        log("PJ2_S3_OK")
        return 0
    except (KeyboardInterrupt, EOFError, GetPassWarning):
        log("CANCELLED")
        return 2
    except Exception as exc:
        frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)
                  if Path(f.filename).parent == Path(__file__).parent]
        detail = ""
        if isinstance(exc, psycopg.Error):
            detail = f" SQLSTATE={exc.sqlstate} constraint={exc.diag.constraint_name}"
        elif isinstance(exc, ValueError) and str(exc).isascii() and str(exc).isidentifier():
            detail = " " + str(exc)
        log(f"FAILED {type(exc).__name__}{detail} at {' '.join(frames)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
