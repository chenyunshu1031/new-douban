"""Offline, isolated PostgreSQL 14 comparison of the two catalog lookups."""
import argparse
import json
from pathlib import Path
import secrets

from app.catalog import FEATURED, FILMS, PAGE_SIZE, Filters, listing_sql
from scripts.movie_io import require
from scripts.reproduce.cluster import Cluster, binaries, scrub
from .cases import read, setup


# Keep the original array condition as the reference implementation.
OLD = """
 WHERE c.work_type='movie'
   AND (%(pattern)s::text IS NULL OR c.title ILIKE %(pattern)s ESCAPE '!')
   AND c.tags @> %(tags)s::text[]"""
CASES = {
    "featured": None,
    "rare": Filters(tags=("tag-1",)),
    "multiple": Filters(tags=("tag-1", "tag-2")),
    "combined": Filters("0000", ("tag-1", "tag-2"), 2),
    "popular": Filters(tags=("tag-3",)),
    "unfiltered": Filters(),
    "missing": Filters(tags=("tag-1", "absent")),
}


def statements(filters, original):
    if filters is None:
        prior = FILMS + """
          WHERE c.work_type='movie' AND c.title=%(title)s AND left(c.release_value,4)=%(year)s
          ORDER BY c.work_id LIMIT 1"""
        return [(prior if original else FEATURED, dict(source=1, title="【合成】S9-000055", year="2025"))]
    if original:
        count = "SELECT count(*) AS n FROM pj2.v_catalog c" + OLD
        page = FILMS + OLD + " ORDER BY c.work_id LIMIT %(size)s OFFSET %(offset)s"
        args = dict(tags=list(filters.tags), pattern=filters.pattern())
    else:
        count, page, args = listing_sql(filters)
    return [(count, args), (page, dict(args, source=1, size=PAGE_SIZE,
                                      offset=(filters.page-1)*PAGE_SIZE))]


def indexes(node):
    if node.get("Index Name"):
        yield node["Index Name"]
    for child in node.get("Plans", []):
        yield from indexes(child)


def sample(db, original, rounds, directory):
    db.execute("SET LOCAL ROLE pj2_app")
    require(db.execute("""SELECT current_user='pj2_app'
        AND NOT has_table_privilege('pj2.works','SELECT')
        AND NOT has_table_privilege('pj2.work_tags','SELECT') AS ok""").fetchone()["ok"],
        "not the restricted application role")
    results = {}
    for name, filters in CASES.items():
        queries = statements(filters, original)
        # Warm up and keep all fields, including tags and score buckets, for equality.
        results[name] = [db.execute(stmt, args).fetchall() for stmt, args in queries]
        runs = []
        for _ in range(rounds):
            plans = [db.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + stmt,
                                args).fetchone()["QUERY PLAN"][0] for stmt, args in queries]
            runs.append((sum(p["Execution Time"] for p in plans), plans))
        duration, plans = sorted(runs, key=lambda r: r[0])[rounds // 2]
        used = {idx for p in plans for idx in indexes(p["Plan"])}
        version = "old" if original else "new"
        record = dict(times_ms=[t for t, _ in runs], median_ms=duration, plans=plans)
        with (directory / f"{version}-{name}.json").open("x", encoding="utf8") as out:
            json.dump(record, out, ensure_ascii=False, indent=2)
        hits = len(results[name][-1]) if filters is None else results[name][0][0]["n"]
        print(version, name, "total", hits, "page", len(results[name][-1]),
              "median_ms", f"{duration:.3f}", "indexes", ",".join(sorted(used)), flush=True)
    db.execute("RESET ROLE")
    return results


def compare(cluster, db, rounds):
    # Same synthetic S9 rows and public security-barrier views, no real sample.
    directory = cluster.home / "plans"
    directory.mkdir()
    with db.transaction(force_rollback=True):
        cluster.guard(db)
        require(db.execute("SELECT to_regnamespace('pj2') IS NULL AS ok").fetchone()["ok"],
                "requires a fresh database")
        db.execute("CREATE SCHEMA pj2 AUTHORIZATION pj2_owner")
        db.execute("SET LOCAL ROLE pj2_owner")
        db.execute("SET LOCAL search_path=pg_catalog,pj2,pg_temp")
        db.execute(setup(10000, "project"))
        db.execute("GRANT USAGE ON SCHEMA pj2 TO pj2_app")
        db.execute("GRANT SELECT ON pj2.v_catalog, pj2.v_stats, pj2.v_work_tags, pj2.v_reference TO pj2_app")
        for table in ("works", "movie_details", "tags", "work_tags", "ratings", "reviews"):
            db.execute("ANALYZE pj2." + table)
        old = sample(db, True, rounds, directory)
        db.execute("SET LOCAL ROLE pj2_owner")
        db.execute(read("01b_title.sql"))
        new = sample(db, False, rounds, directory)
        require(old == new, "count, page order or projected fields changed")
        require(len(new["featured"][0]) == 1 and new["rare"][0][0]["n"] == 10 and
                len(new["combined"][1]) == PAGE_SIZE and not new["missing"][1] and
                new["unfiltered"][0][0]["n"] == 10000, "unexpected fixture")
    cluster.guard(db)
    require(db.execute("SELECT to_regnamespace('pj2') IS NULL AS ok").fetchone()["ok"], "rollback")
    print("PASS equal results, synthetic schema rolled back")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path)
    parser.add_argument("--db-port", type=int, default=55459)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--rounds", type=int, default=11, choices=range(1, 12, 2))
    args = parser.parse_args()
    scrub()
    require(1024 <= args.db_port <= 65535 and args.db_port != 5432, "use a dedicated port")
    home = (args.state or Path(".pj2-verify-" + secrets.token_hex(5))).resolve()
    require(not home.exists() and not str(home).startswith(("//", chr(92)*2)), "fresh local directory required")
    cluster = Cluster(home, args.db_port, binaries(args.pg_bin))
    password = secrets.token_urlsafe(36)
    token = cluster.initialize()
    with cluster.running(True):
        cluster.provision(token, password)
        with cluster.connect(password) as db:
            print("PostgreSQL", db.info.server_version, "movies 10000 rounds", args.rounds, flush=True)
            compare(cluster, db, args.rounds)


if __name__ == "__main__":
    main()
