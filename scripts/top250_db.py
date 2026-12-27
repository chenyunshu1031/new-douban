"""One verified pilot followed by a single 1 + 9 commit in the marked S3 database."""
from .movie_db import guard, match_views, role, stage_local
from .movie_io import LOCAL_POLICY, REAL, TOP250, require


def accounts(conn):
    role(conn, "pj2_admin")
    return conn.execute("""SELECT count(user_id) AS total, count(user_id) FILTER (WHERE enabled) AS enabled
                           FROM pj2.users""").fetchone()


def check_target(conn):
    """Do not fetch an already imported sample or silently substitute an earlier manual batch."""
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        accounts(conn)
        require(not conn.execute("""SELECT 1 FROM pj2.v_import_receipts
                                    WHERE source_code=%s AND namespace='movie'""",
                                 (REAL,)).fetchone(), "real_sample_already_present")


def check_batch(batch, expected):
    require(batch["method"] == TOP250 and batch["source"] == REAL and batch["synthetic"] is False
            and batch["policy_ref"] == LOCAL_POLICY and not batch["issues"]
            and batch["counts"] == dict(input=expected, valid=expected, duplicates=0, rejected=0)
            and len(batch["records"]) == expected, "invalid_top250_batch")


def pilot(conn, batch):
    check_batch(batch, 1)
    with conn.transaction(force_rollback=True):
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        guard(conn)
        ids, _, reviews, votes, new = stage_local(conn, batch)
        require(new and len(ids) == 1 and not votes and reviews > 0, "pilot_mismatch")
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        role(conn, "pj2_admin")
        require(not conn.execute("SELECT 1 FROM pj2.works WHERE work_id=%s",
                                 (next(iter(ids.values()))[0],)).fetchone(), "pilot_not_rolled_back")


def commit_ten(conn, batches):
    """No requests or waiting inside the transaction. stage_local also reconciles every receipt."""
    first, rest = batches
    check_batch(first, 1)
    check_batch(rest, 9)
    require(len({r["item"]["external_id"] for b in batches for r in b["records"]}) == 10,
            "duplicate_subject")
    saved = []
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        guard(conn)
        before = accounts(conn)
        for batch in batches:
            ids, source, reviews, votes, new = stage_local(conn, batch)
            require(new and votes == 0 and reviews >= len(ids), "new_movie_mismatch")
            saved.append((ids, source))
        all_ids = [pair for ids, _ in saved for pair in ids.values()]
        require(len({wid for wid, _ in all_ids}) == len({rid for _, rid in all_ids}) == 10,
                "mapping_mismatch")
        require(before == accounts(conn), "account_count_changed")
    return saved


def verify_ten(conn, batches, saved):
    """Replay persisted batches with the same timestamps, then read again in a fresh transaction."""
    with conn.transaction(force_rollback=True):
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        guard(conn)
        for batch, expected in zip(batches, saved, strict=True):
            ids, source, _, _, new = stage_local(conn, batch)
            require(not new and (ids, source) == expected, "persisted_replay_mismatch")
    count = votes = 0
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        guard(conn)
        role(conn, "pj2_admin")
        receipts = conn.execute("""SELECT batch_key,external_id,work_id,record_id
            FROM pj2.v_import_receipts WHERE source_code=%s AND namespace='movie'
              AND batch_state='accepted' AND work_state='active' AND batch_key=ANY(%s::text[])""",
                                (REAL, [b["batch_key"] for b in batches])).fetchall()
        expected = {(b["batch_key"], key, wid, rid) for b, (ids, _) in zip(batches, saved, strict=True)
                    for key, (wid, rid) in ids.items()}
        require(len(receipts) == 10 and {
            (r["batch_key"], r["external_id"], r["work_id"], r["record_id"]) for r in receipts
        } == expected, "readback_mismatch")
        for batch, (ids, source) in zip(batches, saved, strict=True):
            reviews, local = match_views(conn, batch, ids, source, new=False)
            count += reviews
            votes += local
    return count, votes
