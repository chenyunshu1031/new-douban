"""One atomic, replayable S3 import for the two detail origins of the verified ten-film sample."""
import argparse
from copy import deepcopy
from datetime import datetime
from getpass import GetPassWarning
from pathlib import Path
import sys
import traceback

import psycopg

from .import_movies import password_prompt
from .movie_db import DB, HOST, PORT, connect, guard, match_views, role, stage_local
from .movie_io import LOCAL_POLICY, PROJECT, REAL, REPO, error_code, read, require
from .prepare_top250 import DEFAULT, NOLAN, batches, build_sample, normalize_sample
from .verify_movies import snapshot


def state(conn):
    """Read counts and row versions, never account names, session tokens or password hashes."""
    counts = snapshot(conn)  # 24 tables. Owner access is used solely for reconciliation queries.
    users = conn.execute("SELECT user_id, enabled, xmin::text AS version FROM pj2.users ORDER BY user_id").fetchall()
    sources = conn.execute("SELECT source_id, permitted, policy_ref FROM pj2.sources WHERE source_code=%s",
                           (REAL,)).fetchone()
    if sources:
        require(sources["permitted"] and sources["policy_ref"] == LOCAL_POLICY, "source_disabled_or_changed")
    mapping = conn.execute("""
        SELECT r.external_id, r.work_id, r.record_id, r.source_id, r.locator, b.batch_key,
               b.state AS phase, w.state AS publication, o.observed_at, o.payload_digest
        FROM pj2.source_records r JOIN pj2.sources s USING(source_id)
        JOIN pj2.works w USING(work_id)
        LEFT JOIN pj2.record_observations o USING(record_id)
        LEFT JOIN pj2.import_batches b USING(batch_id)
        WHERE s.source_code=%s AND r.namespace='movie' ORDER BY r.external_id,b.batch_key
        """, (REAL,)).fetchall()
    return dict(counts=counts, users=users, source=sources, mapping=mapping)


def begin(conn, *, readonly=False):
    conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED" + (", READ ONLY" if readonly else ""))
    guard(conn)
    return state(conn)


def check_rows(conn, parts, current, *, initial):
    """Compare both key sets, every item, all credits, ratings and external excerpts."""
    mapping = current["mapping"]
    expected = {r["item"]["external_id"]: (b["batch_key"], r["item"]["locator"],
                                            datetime.fromisoformat(r["observed_at"]))
                for b in parts for r in b["records"]}
    actual = {r["external_id"]: (r["batch_key"], r["locator"], r["observed_at"]) for r in mapping}
    require(len(mapping) == 10 and actual == expected, "missing_extra_or_changed_mapping")
    require(all(r["phase"] == "accepted" and r["publication"] == "active" for r in mapping),
            "unpublished_batch_or_work")
    ids = {r["external_id"]: (r["work_id"], r["record_id"]) for r in mapping}
    require(len({w for w, _ in ids.values()}) == len({r for _, r in ids.values()}) == 10,
            "non_unique_mapping")
    source_id = current["source"]["source_id"]
    role(conn, "pj2_admin")
    rows = conn.execute("""SELECT external_id,credits,tags FROM pj2.v_import_receipts
                         WHERE source_code=%s AND namespace='movie'""", (REAL,)).fetchall()
    require(len(rows) == 10 and all(len(r["credits"]) == 1 for r in rows), "credit_count")
    directors = {r["external_id"]: r["credits"][0]["creator_id"] for r in rows}
    require(len(set(directors.values())) == 9 and directors[NOLAN[0]] == directors[NOLAN[1]],
            "director_link")
    tags = [tag for row in rows for tag in row["tags"]]
    require(len(tags) == 32 and len(set(tags)) == 16, "tag_links")
    reviews = votes = 0
    for part in parts:
        n, v = match_views(conn, part, ids, source_id, new=initial)
        reviews += n
        votes += v
    require(reviews == 20, "review_count")
    # Verify both the source snapshot and the independent derivation of the local mean/distribution.
    role(conn, "pj2_owner")
    keys = [w for w, _ in ids.values()]
    valid = conn.execute("""
        SELECT count(*) AS matched FROM pj2.v_catalog c
        JOIN LATERAL (
          SELECT count(*) AS n, avg(stars) AS mean,
                 ARRAY[count(*) FILTER (WHERE stars=1), count(*) FILTER (WHERE stars=2),
                       count(*) FILTER (WHERE stars=3), count(*) FILTER (WHERE stars=4),
                       count(*) FILTER (WHERE stars=5)] AS histogram
          FROM pj2.ratings WHERE work_id=c.work_id
        ) site ON true
        WHERE c.work_id=ANY(%s::bigint[]) AND c.votes=site.n
          AND c.mean_score IS NOT DISTINCT FROM site.mean
          AND ARRAY[c.s1,c.s2,c.s3,c.s4,c.s5]=site.histogram
          AND c.review_count=(SELECT count(*) FROM pj2.reviews WHERE work_id=c.work_id)
          AND (SELECT count(*) FROM pj2.v_external_reviews e JOIN pj2.v_reference v
               USING(work_id,record_id,source_id,batch_id)
               WHERE e.work_id=c.work_id AND e.source_id=%s)=2
        """, (keys, source_id)).fetchone()
    require(valid["matched"] == 10, "local_external_separation")
    return ids, votes


def report(conn, parts, current, log, *, initial):
    ids, votes = check_rows(conn, parts, current, initial=initial)
    # Execute the exact read-only query supplied for the pgAdmin demonstration.
    query = (REPO / "database/check_movies.sql").read_text(encoding="utf8")
    result = conn.execute(query).fetchall()
    require(len(result) == 10 and {r["条目号"] for r in result} == set(ids)
            and all(r["外部短评数"] == 2 and r["作品号"] == ids[r["条目号"]][0] for r in result),
            "acceptance_query")
    log("PASS pgadmin_query=10 missing=0 extra=0 directors=9 credits=10 tags=16 tag_links=32 "
        f"references=10 external_reviews=20 local_votes={votes} local_statistics_matched=10")
    for r in result:
        log(f"ROW subject={r['条目号']} work={r['作品号']} record={ids[r['条目号']][1]} "
            f"tags={len(r['标签'])} score={r['豆瓣评分']} voters={r['豆瓣评分人数']} "
            f"external_reviews={r['外部短评数']} local_votes={r['本站票数']} "
            f"local_mean={r['本站均分']} local_reviews={r['本站短评数']}")


def stage(conn, parts, before):
    fresh = not before["mapping"]
    if not fresh:
        check_rows(conn, parts, before, initial=False)
    for part in parts:
        # publish_batch checks deferred FKs immediately. The next group must again allow
        # inserting works just before their mandatory movie_details within import_work.
        if fresh:
            conn.execute("SET CONSTRAINTS ALL DEFERRED")
        ids, _, reviews, votes, inserted = stage_local(conn, part)
        require(inserted == fresh and reviews == 2 * len(ids) and (not fresh or votes == 0), "stage_result")
    after = state(conn)
    require(after["users"] == before["users"], "account_rows_changed")
    if fresh:
        delta = {k: after["counts"][k] - n for k, n in before["counts"].items()}
        require(0 <= delta["tags"] <= 16, "tag_count")
        additions = dict(works=10, movie_details=10, creators=9, work_credits=10, tags=delta["tags"],
                         work_tags=32, sources=int(before["source"] is None), import_batches=2,
                         source_records=10, record_observations=10, source_rating_snapshots=10,
                         source_reviews=20, review_observations=20)
        require(all(delta[k] == additions.get(k, 0) for k in delta), "unexpected_table_delta")
    else:
        require(after == before, "replay_changed_data")
    check_rows(conn, parts, after, initial=fresh)
    return after


def verify_unchanged(conn, baseline):
    with conn.transaction():
        require(begin(conn, readonly=True) == baseline, "rollback_left_rows_or_changed_mapping")


def test_rollback(conn, parts, baseline, log):
    """An out-of-range score in the last ordered item must cancel both origin groups."""
    broken = deepcopy(parts)
    last = max(broken[1]["records"], key=lambda r: r["item"]["external_id"])
    last["item"]["rating"]["score"] = "11"
    try:
        with conn.transaction(force_rollback=True):
            require(begin(conn) == baseline, "concurrent_change")
            stage(conn, broken, baseline)
    except psycopg.errors.CheckViolation as exc:
        if exc.diag.constraint_name != "ck_source_rating_snapshots_bounds":
            raise
    else:
        raise ValueError("invalid_score_not_rejected")
    verify_unchanged(conn, baseline)
    log("PASS last_row_score=11 rejected=23514 constraint=ck_source_rating_snapshots_bounds "
        "rolled_back_both_groups=true unchanged_table_counts=24 unchanged_accounts=true")
    with conn.transaction(force_rollback=True):
        require(begin(conn) == baseline, "concurrent_change")
        stage(conn, parts, baseline)
    verify_unchanged(conn, baseline)
    log("PASS valid_dry_run=10 force_rollback=true no_residual_rows=true")


def run(password, parts, action, log):
    with connect(password) as conn:
        with conn.transaction():
            before = begin(conn, readonly=True)
            fresh = not before["mapping"]
            log(f"PASS target={DB} PostgreSQL=14.24 marker=PJ2:S2:TEST:v1 "
                f"tables=24 existing_accounts={len(before['users'])} existing_films={len(before['mapping'])}")
            if action == "verify":
                report(conn, parts, before, log, initial=False)
                log("PJ2_TOP10_VERIFIED read_only=true")
                return
            if not fresh:
                check_rows(conn, parts, before, initial=False)
        if fresh:
            test_rollback(conn, parts, before, log)
        if fresh and action == "commit":
            with conn.transaction():
                require(begin(conn) == before, "concurrent_change")
                saved = stage(conn, parts, before)
            log("COMMITTED one_transaction=true origin_groups=2 films=10 saved_html=1 selected_detail_dom=9")
        else:
            saved = before
            if fresh:
                log("PJ2_TOP10_TRIAL_OK committed=false")
                return

    # A new authenticated session must see the exact same associations before and after replay.
    with connect(password) as conn:
        with conn.transaction():
            require(begin(conn, readonly=True) == saved, "persisted_readback_mismatch")
            check_rows(conn, parts, saved, initial=fresh)
        with conn.transaction(force_rollback=True):
            require(begin(conn) == saved, "concurrent_change")
            require(stage(conn, parts, saved) == saved, "replay_changed_mapping")
        with conn.transaction():
            current = begin(conn, readonly=True)
            require(saved == current, "after_replay_mismatch")
            report(conn, parts, current, log, initial=fresh)
    log("PASS separate_connection=true replay=10 same_work_record_ids=true same_observations=true "
        f"unchanged_table_counts=24 accounts_before={len(before['users'])} accounts_after={len(current['users'])} "
        "account_versions_unchanged=true")
    log(f"PJ2_TOP10_OK new_commit={fresh and action == 'commit'} persisted=10")


def main():
    cli = argparse.ArgumentParser(description="仅操作本机 new_douban_test，默认演练回滚。")
    cli.add_argument("--data", type=Path, help="独立复现时指定课程清洗 JSON，无需原始 HTML")
    cli.add_argument("--evidence", action="store_true", help="保存不含账号、密码及短评正文的验收日志")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--commit", action="store_true", help="通过回滚演练后一次提交十部电影")
    mode.add_argument("--verify", action="store_true", help="只读核验已提交记录")
    args = cli.parse_args()
    action = "commit" if args.commit else "verify" if args.verify else "trial"
    path = None

    def log(message):
        print(message, flush=True)
        if path:
            with path.open("a", encoding="utf8") as f:
                f.write(message + "\n")

    try:
        if args.evidence:
            folder = PROJECT / "02_实验过程与证据" / "S3" / "formal-movies"
            require(folder.parent.is_dir(), "missing_evidence_root")
            folder.mkdir(exist_ok=True)
            path = folder / f"postgres-{datetime.now():%Y%m%d-%H%M%S-%f}.log"
            path.touch(exist_ok=False)
        source = args.data or DEFAULT
        require(not str(source).startswith(("\\\\", "//")), "local_disk_required")
        data = read(source)
        if args.data is None:
            require(normalize_sample(data) == build_sample(), "merged_sample_mismatch")
        parts = batches(data)
        log(f"PJ2 S3 Top10 | {HOST}:{PORT}/{DB} | action={action} | validated=10")
        log("仅在本机窗口输入密码，输入不回显。")
        run(password_prompt(), parts, action, log)
        return 0
    except (EOFError, KeyboardInterrupt, GetPassWarning):
        log("PJ2_TOP10_CANCELLED")
        return 2
    except Exception as exc:
        frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)
                  if Path(f.filename).parent == Path(__file__).parent]
        code = error_code(exc)
        if isinstance(exc, psycopg.Error):
            code += f" sqlstate={exc.sqlstate} constraint={exc.diag.constraint_name}"
        log(f"FAILED {code} at {' '.join(frames)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
