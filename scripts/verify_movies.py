"""Synthetic-only end-to-end probes, always rolled back by the outer transaction."""
from copy import deepcopy
from decimal import Decimal

import psycopg
from psycopg import sql

from .movie_db import guard, import_batch, match_views, publish_batch, role, source_gate, stage_local
from .movie_io import FIXTURE_POLICY, SYNTHETIC, require


def snapshot(conn):
    role(conn, "pj2_owner")
    tables = conn.execute("""
        SELECT relname FROM pg_class WHERE relnamespace='pj2'::regnamespace AND relkind='r'
        ORDER BY relname""").fetchall()
    require(len(tables) == 24, "table_count")
    return {t["relname"]: conn.execute(sql.SQL("SELECT count(*) AS n FROM pj2.{}").format(
        sql.Identifier(t["relname"]))).fetchone()["n"] for t in tables}


def sequences(conn):
    return {r["sequencename"]: r["last_value"] for r in conn.execute(
        "SELECT sequencename, last_value FROM pg_sequences WHERE schemaname='pj2'")}


def rejected(conn, batch, state, log, case, constraint=None):
    before = snapshot(conn)
    try:
        import_batch(conn, batch)
    except psycopg.Error as exc:
        if exc.sqlstate != state or (constraint and exc.diag.constraint_name != constraint):
            raise
    else:
        raise ValueError("unexpected_acceptance")
    require(snapshot(conn) == before, "savepoint_left_rows")
    log(f"PASS {case} sqlstate={state} unchanged_tables=24")


def check_views(conn, batch, ids, source_id, log):
    reviews, votes = match_views(conn, batch, ids, source_id, new=True)
    log(f"PASS catalog={len(ids)} external_ratings={len(ids)} external_reviews={reviews} local_votes={votes}")

    # A separate local vote, also rolled back. Never assign external votes to local users.
    first = batch["records"][0]["item"]
    wid, rid = ids[first["external_id"]]
    with conn.transaction(force_rollback=True):
        role(conn, "pj2_owner")
        conn.execute("""INSERT INTO pj2.users(user_id,username_key,nickname,password_hash)
            OVERRIDING SYSTEM VALUE VALUES(-31,'s3_fixture','【合成】测试员','$argon2id$fixture')""")
        conn.execute("""INSERT INTO pj2.ratings(rating_id,user_id,work_id,stars)
            OVERRIDING SYSTEM VALUE VALUES(-31,-31,%s,4)""", (wid,))
        role(conn, "pj2_app")
        row = conn.execute("""
            SELECT votes,mean_score,s4,score,voter_count FROM pj2.v_stats
            JOIN pj2.v_reference USING(work_id) WHERE work_id=%s AND record_id=%s""", (wid, rid)).fetchone()
        require(row == dict(votes=1, mean_score=4, s4=1, score=Decimal(first["rating"]["score"]),
                            voter_count=first["rating"]["voter_count"]), "score_mixing")
    log("PASS one_local_vote mean=4 stars4=1 external_unchanged=true")


def verify(conn, batch, log):
    require(batch["synthetic"] is True and batch["source"] == SYNTHETIC
            and batch["policy_ref"] == FIXTURE_POLICY and len(batch["records"]) >= 2, "fixture_required")
    with conn.transaction(force_rollback=True):
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        guard(conn)
        baseline = snapshot(conn)
        require(not any(baseline.values()), "synthetic_requires_empty_test_database")
        seq_before = sequences(conn)
        log("PASS new_douban_test PostgreSQL=14.24 marker=PJ2:S2:TEST:v1 empty_tables=24")
        role(conn, "pj2_admin")
        conn.execute("INSERT INTO pj2.sources(source_code,policy_ref) VALUES(%s,%s)",
                     (SYNTHETIC, FIXTURE_POLICY))
        rejected(conn, batch, "42501", log, "closed_source")
        role(conn, "pj2_admin")
        conn.execute("UPDATE pj2.sources SET permitted=true WHERE source_code=%s AND policy_ref=%s",
                     (SYNTHETIC, FIXTURE_POLICY))
        source_id = source_gate(conn, batch)

        # Fault injection occurs after validation, so PostgreSQL must reject the second item.
        broken = deepcopy(batch)
        broken["records"][1]["item"]["rating"]["score"] = "11"
        rejected(conn, broken, "23514", log, "second_row_failure", "ck_source_rating_snapshots_bounds")
        ids = import_batch(conn, batch)
        first = snapshot(conn)
        require(all(first[k] == len(ids) for k in ("works", "movie_details", "source_records",
                    "record_observations", "source_rating_snapshots")) and first["import_batches"] == 1,
                "unexpected_import_size")
        log(f"PASS ingest={len(ids)} receipts={len(ids)} missing=0 extra=0 batches=1 "
            f"credits={first['work_credits']} tags={first['tags']} work_tags={first['work_tags']}")
        role(conn, "pj2_app")
        require(not conn.execute("SELECT 1 FROM pj2.v_catalog").fetchone(), "draft_visible")
        publish_batch(conn, batch, ids)
        require(import_batch(conn, batch) == ids and snapshot(conn) == first, "replay_changed_rows")
        log("PASS accepted_batch_replay same_ids=true unchanged_tables=24")
        conflict = deepcopy(batch)
        conflict["records"][0]["item"]["rating"]["score"] = "6.3"
        rejected(conn, conflict, "23505", log, "conflicting_replay")
        conflict["batch_key"] += "-different"
        conflict["records"][0]["item"]["title"] += "（冲突）"
        rejected(conn, conflict, "23514", log, "changed_mapping")
        check_views(conn, batch, ids, source_id, log)

    with conn.transaction(force_rollback=True):
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        require(snapshot(conn) == baseline, "outer_rollback_failed")
        seq_after = sequences(conn)
        require(len(seq_after) == len(seq_before) == 11, "sequence_count")
        changed = sum(seq_after[k] != v for k, v in seq_before.items())
        log(f"PASS rollback empty_tables=24 synthetic_rows=0 sequences_advanced={changed}")


def verify_local(conn, batch, log):
    """Exercise the new local import on a populated test DB without committing any fixture."""
    require(batch["synthetic"] is True and batch["source"] == SYNTHETIC
            and batch["policy_ref"] == FIXTURE_POLICY and len(batch["records"]) > 1, "fixture_required")
    parts = []
    for rows in (batch["records"][:1], batch["records"][1:]):
        part = dict(batch, records=rows, counts={"input": len(rows), "valid": len(rows),
                                              "duplicates": 0, "rejected": 0}, issues=[])
        part["batch_key"] = SYNTHETIC + ":test-" + rows[0]["item"]["external_id"]
        parts.append(part)
    with conn.transaction(force_rollback=True):
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        guard(conn)
        role(conn, "pj2_admin")
        require(not conn.execute("SELECT 1 FROM pj2.sources WHERE source_code=%s",
                                 (SYNTHETIC,)).fetchone(), "fixture_source_already_present")
        work_ids = []
        for part in parts:
            ids, _, reviews, votes, new = stage_local(conn, part)
            require(new and not votes, "expected_new_test_movies")
            work_ids.extend(wid for wid, _ in ids.values())
            log(f"PASS synthetic=true staged={len(ids)} checked_reviews={reviews} local_votes={votes}")
            replay, _, _, _, inserted = stage_local(conn, part)
            require(not inserted and replay == ids, "unexpected_replay")
        log("PASS synthetic_replay unchanged_ids=true")
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        role(conn, "pj2_admin")
        require(not conn.execute("SELECT 1 FROM pj2.sources WHERE source_code=%s",
                                 (SYNTHETIC,)).fetchone(), "source_not_rolled_back")
        require(not conn.execute("SELECT 1 FROM pj2.works WHERE work_id=ANY(%s::bigint[])",
                                 (work_ids,)).fetchone(), "movies_not_rolled_back")
        log("PASS synthetic_only=true rollback=true residual_movies=0 residual_sources=0")
