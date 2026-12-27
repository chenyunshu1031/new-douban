"""PostgreSQL 14 routines restricted to the marked local S2 test database."""
from datetime import datetime
from decimal import Decimal
import os

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .movie_io import require

HOST, PORT, DB = "127.0.0.1", 5432, "new_douban_test"
ROLES = ("pj2_admin", "pj2_ingest", "pj2_app", "pj2_owner")
CHECK = """
SELECT current_database() AS db, current_user AS actor, session_user AS login,
       host(inet_server_addr()) AS address, inet_server_port() AS port,
       current_setting('server_version_num') AS version,
       lower(replace(current_setting('data_directory'),chr(92),'/')) AS instance,
       current_setting('server_encoding') AS encoding, pg_is_in_recovery() AS replica,
       shobj_description(d.oid,'pg_database') AS marker, pg_get_userbyid(d.datdba) AS owner,
       obj_description(to_regnamespace('pj2'),'pg_namespace') AS release,
       (SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s::name[])
           AND NOT (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
           AND shobj_description(oid,'pg_authid')='PJ2:S2:TEST:role:v1') AS roles
FROM pg_database d WHERE d.datname=current_database()
"""
EXPECTED = dict(db=DB, actor="postgres", login="postgres", address=HOST, port=PORT,
                version="140024", instance="d:/postgresql/14/data", encoding="UTF8", replica=False,
                marker="PJ2:S2:TEST:v1", owner="postgres", release="PJ2:24:R2:1", roles=len(ROLES))


def connect(password):
    require(password, "empty_password")
    return psycopg.connect(
        host=HOST, hostaddr=HOST, port=PORT, user="postgres", dbname=DB, password=password,
        passfile=os.devnull, sslmode="disable", gssencmode="disable", connect_timeout=5,
        application_name="pj2_s3_movies", row_factory=dict_row, prepare_threshold=None,
        options="-c search_path=pg_catalog,pg_temp -c statement_timeout=20000 -c lock_timeout=3000",
        autocommit=True,
    )


def guard(conn):
    require(conn.execute(CHECK, (list(ROLES),)).fetchone() == EXPECTED, "unexpected_database_or_role")
    require(conn.execute("SELECT pg_try_advisory_xact_lock(117966,24) AS ok").fetchone()["ok"],
            "project_busy")


def role(conn, name):
    require(name in ROLES, "unknown_role")
    conn.execute(sql.SQL("SET LOCAL SESSION AUTHORIZATION {}").format(sql.Identifier(name)))
    row = conn.execute("SELECT current_user AS actor, session_user AS login").fetchone()
    require(row == {"actor": name, "login": name}, "wrong_effective_role")


def source_gate(conn, batch):
    role(conn, "pj2_admin")
    row = conn.execute("""
        SELECT source_id FROM pj2.sources
        WHERE source_code=%s AND policy_ref=%s AND permitted FOR SHARE
        """, (batch["source"], batch["policy_ref"])).fetchone()
    require(row is not None, "database_source_not_approved")
    return row["source_id"]


def resolve_director(conn, batch, record, imported):
    """Resolve an explicit, reconciled link within this batch. Never match on name alone."""
    item = record["item"]
    other = record.get("director_from")
    if other is None:
        return item
    key = batch["source"], "movie", other
    require(key in imported and len(item["creators"]) == 1, "director_reference_order")
    credit = item["creators"][0]
    receipt = conn.execute("""
        SELECT credits FROM pj2.v_import_receipts
        WHERE source_code=%s AND namespace=%s AND external_id=%s AND work_id=%s AND batch_key=%s
        """, (*key, imported[key][0], batch["batch_key"])).fetchone()
    require(receipt and len(receipt["credits"]) == 1, "missing_director_reference")
    prior = receipt["credits"][0]
    require(prior["name"] == credit["name"] and prior["kind"] == credit["kind"] == "person"
            and prior["role"] == "导演" and prior["position"] == 1, "director_reference_mismatch")
    return dict(item, creators=[dict(credit, creator_id=prior["creator_id"])])


def import_batch(conn, batch):
    """Atomic within the caller's transaction. A savepoint also protects callers testing failure."""
    require(batch["records"] and batch["counts"]["valid"] == len(batch["records"]), "invalid_count")
    with conn.transaction():
        role(conn, "pj2_ingest")
        expected = {}
        for row in sorted(batch["records"], key=lambda r: r["item"]["external_id"]):
            item = resolve_director(conn, batch, row, expected)
            key = (batch["source"], item["namespace"], item["external_id"])
            require(key not in expected and item["work_type"] == "movie", "duplicate_or_non_movie")
            stamp = datetime.fromisoformat(row["observed_at"])
            require(stamp.utcoffset() is not None, "timezone_required")
            result = conn.execute("""
                SELECT pj2.import_work(%(source)s,%(batch)s,%(stamp)s,%(item)s) AS work_id,
                       sha256(convert_to(%(item)s::jsonb::text,'UTF8')) AS payload_digest
                """, {"source": batch["source"], "batch": batch["batch_key"],
                      "stamp": stamp, "item": Jsonb(item)}).fetchone()
            expected[key] = result["work_id"], stamp, result["payload_digest"]

        rows = conn.execute("""
            SELECT source_code, namespace, external_id, work_id, record_id, observed_at, payload_digest
            FROM pj2.v_import_receipts WHERE batch_key=%s ORDER BY record_id
            """, (batch["batch_key"],)).fetchall()
        actual = {(r["source_code"], r["namespace"], r["external_id"]):
                  (r["work_id"], r["observed_at"], r["payload_digest"]) for r in rows}
        require(len(rows) == len(expected) and actual == expected, "receipt_difference")
        require(len({r["work_id"] for r in rows}) == len(rows), "unexpected_work_merge")
        return {r["external_id"]: (r["work_id"], r["record_id"]) for r in rows}


def publish_batch(conn, batch, ids):
    role(conn, "pj2_admin")
    result = conn.execute("""UPDATE pj2.import_batches SET state='accepted'
        WHERE batch_key=%s AND state='pending'""", (batch["batch_key"],))
    require(result.rowcount == 1, "unexpected_batch")
    result = conn.execute("""UPDATE pj2.works SET state='active'
        WHERE work_id=ANY(%s::bigint[]) AND state='draft'""", ([v[0] for v in ids.values()],))
    require(result.rowcount == len(ids), "unexpected_drafts")
    for record in batch["records"]:
        item = record["item"]
        rid = ids[item["external_id"]][1]
        for review in item["reviews"]:
            conn.execute("SELECT pj2.visibility(%s,%s,true)", (rid, review["comment_key"]))
    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")


def match_views(conn, batch, ids, source_id, *, new):
    role(conn, "pj2_app")
    reviews = votes = 0
    for record in batch["records"]:
        item = record["item"]
        wid, rid = ids[item["external_id"]]
        movie = conn.execute("SELECT * FROM pj2.v_catalog WHERE work_id=%s", (wid,)).fetchone()
        require(movie and all(movie[k] == item[k] for k in ("work_type", "title", "release_value", "synopsis"))
                and movie["runtime_min"] == item["details"]["runtime_min"]
                and sorted(movie["tags"]) == sorted(item["tags"]), "catalog_mismatch")
        credits = [(c["name"], c["role"], c["position"]) for c in movie["credits"]]
        require(credits == [(p["name"], "导演", i) for i, p in enumerate(item["creators"], 1)],
                "credits_mismatch")
        votes += movie["votes"]
        if new:
            require(movie["votes"] == movie["review_count"] == 0 and movie["mean_score"] is None
                    and not any(movie[f"s{i}"] for i in range(1, 6)), "local_votes_contaminated")
        rating = item["rating"]
        ref = conn.execute("""
            SELECT score, scale_min, scale_max, voter_count, observed_at FROM pj2.v_reference
            WHERE work_id=%s AND record_id=%s AND source_id=%s""", (wid, rid, source_id)).fetchone()
        require(ref and ref["observed_at"] == datetime.fromisoformat(record["observed_at"])
                and ref["voter_count"] == rating["voter_count"] and all(
            ref[k] == Decimal(rating[k]) for k in ("score", "scale_min", "scale_max")), "reference_mismatch")
        external = conn.execute("""
            SELECT comment_key,body FROM pj2.v_external_reviews WHERE work_id=%s AND record_id=%s
            ORDER BY comment_key""", (wid, rid)).fetchall()
        require(external == item["reviews"], "external_reviews_mismatch")
        reviews += len(external)
    return reviews, votes


def register_source(conn, batch):
    """Enable only a newly created source for the requested local scope."""
    role(conn, "pj2_admin")
    params = batch["source"], batch["policy_ref"]
    created = conn.execute("""
        INSERT INTO pj2.sources(source_code,policy_ref) VALUES(%s,%s)
        ON CONFLICT (source_code) DO NOTHING RETURNING source_id
        """, params).fetchone()
    if created:
        conn.execute("UPDATE pj2.sources SET permitted=true WHERE source_id=%s",
                     (created["source_id"],))
    # Don't reopen a disabled source or change its existing scope.
    return source_gate(conn, batch)


def check_stage(batch, previous):
    ids = {r["item"]["external_id"] for r in batch["records"]}
    seen = {r["external_id"] for r in previous}
    require(seen or len(ids) == 1, "verify_one_movie_first")
    require(len(ids | seen) <= 10, "local_sample_limit")
    if ids & seen:
        require(ids <= seen and all(r["batch_key"] == batch["batch_key"] for r in previous
                                   if r["external_id"] in ids), "use_original_batch_for_replay")
    require(all(r["batch_state"] == "accepted" and r["work_state"] == "active" for r in previous),
            "previous_batch_unavailable")
    return not (ids & seen)


def stage_local(conn, batch):
    """Import and reconcile inside the caller's transaction. No account table operations."""
    source_id = register_source(conn, batch)
    previous = conn.execute("""
        SELECT external_id,batch_key,batch_state,work_state FROM pj2.v_import_receipts
        WHERE source_code=%s AND namespace='movie'""", (batch["source"],)).fetchall()
    new = check_stage(batch, previous)
    ids = import_batch(conn, batch)
    if new:
        publish_batch(conn, batch, ids)
    require(import_batch(conn, batch) == ids, "replay_changed_ids")
    reviews, votes = match_views(conn, batch, ids, source_id, new=new)
    return ids, source_id, reviews, votes, new
