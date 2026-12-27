"""Isolate all benchmark objects from the application database."""
import os
import hashlib
import psycopg
from psycopg.rows import dict_row

from ..movie_db import CHECK, EXPECTED, HOST, PORT, role
from .cases import setup, GROUPS, SIZES

DB = 'new_douban_bench'
MARK = 'PJ2:S9:BENCH:SYNTHETIC:v1'


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def login(password, name, marker):
    check(name in ('postgres', DB) and password, 'invalid_target')
    conn = psycopg.connect(
        host=HOST, hostaddr=HOST, port=PORT, user='postgres', dbname=name, password=password,
        passfile=os.devnull, sslmode='disable', gssencmode='disable', connect_timeout=5,
        application_name='pj2_s9_bench', row_factory=dict_row, prepare_threshold=None,
        options='-c search_path=pg_catalog,pg_temp -c statement_timeout=90000 -c lock_timeout=3000 '
                '-c jit=off -c max_parallel_workers_per_gather=0 -c timezone=UTC '
                '-c default_statistics_target=5000 -c work_mem=16MB', autocommit=True)
    try:
        found = conn.execute(CHECK, (['pj2_owner'],)).fetchone()
        expected = EXPECTED | dict(db=name, marker=marker, release=None, roles=1)
        if name == 'postgres':
            expected['marker'] = found['marker']  # maintenance DB can carry a stock comment
        check(found == expected, 'unexpected_server_role_or_database')
        check(conn.execute('SELECT pg_try_advisory_lock(117966,9) ok').fetchone()['ok'], 'busy')
        return conn
    except Exception:
        conn.close()
        raise


def connect(password, create):
    with login(password, 'postgres', None) as admin:
        found = admin.execute("""SELECT shobj_description(oid,'pg_database') marker,
            pg_get_userbyid(datdba) owner FROM pg_database WHERE datname=%s""", (DB,)).fetchone()
        if not found:
            check(create, 'use_--create_for_first_run')
            admin.execute('CREATE DATABASE new_douban_bench TEMPLATE template0 ALLOW_CONNECTIONS false')
            with admin.transaction():
                admin.execute('REVOKE ALL ON DATABASE new_douban_bench FROM PUBLIC')
                admin.execute(f"COMMENT ON DATABASE new_douban_bench IS '{MARK}'")
                admin.execute('ALTER DATABASE new_douban_bench ALLOW_CONNECTIONS true')
        else:
            check(found == dict(marker=MARK, owner='postgres'), 'unmarked_database_refused')
        db = login(password, DB, MARK)
        if not found:
            db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
        return db


def schema(n, group):
    check(n in SIZES and group in GROUPS, 'invalid_fixture')
    return f's{n}_{group}'


def select_group(db, n, group):
    db.execute(f'SET search_path=pg_catalog,{schema(n, group)},pg_temp')


def prepare(db, log):
    for n in SIZES:
        for g in GROUPS:
            s = schema(n, g)
            script = setup(n, g).replace('pj2.', s + '.')
            mark = MARK + ':' + hashlib.sha256(script.encode()).hexdigest()
            row = db.execute("""SELECT obj_description(oid,'pg_namespace') marker,
                             pg_get_userbyid(nspowner) owner FROM pg_namespace WHERE nspname=%s""",
                             (s,)).fetchone()
            if row:
                check(row == dict(marker=mark, owner='pj2_owner'), 'different_fixture_' + s)
                log('reuse ' + s)
                continue
            log('create ' + s)
            with db.transaction():
                db.execute(f'CREATE SCHEMA {s} AUTHORIZATION pj2_owner')
                role(db, 'pj2_owner')
                db.execute(f'SET LOCAL search_path={s},pg_catalog,pg_temp')
                db.execute(script)
                db.execute(f"COMMENT ON SCHEMA {s} IS '{mark}'")
    db.execute('SET SESSION AUTHORIZATION pj2_owner')
    check(db.execute("SELECT current_user=session_user AND current_user='pj2_owner' ok").fetchone()['ok'],
          'role_switch_failed')


def snapshot(db, n, group, vacuum=True):
    s = schema(n, group)
    select_group(db, n, group)
    tables = db.execute("""SELECT tablename FROM pg_tables WHERE schemaname=%s""", (s,)).fetchall()
    check(len(tables) == 24, 'table_count')
    counts, hashes = {}, {}
    for table in ('works', 'movie_details', 'users', 'tags', 'work_tags', 'follows', 'ratings', 'reviews'):
        if vacuum:
            db.execute('VACUUM (ANALYZE) ' + table)
        counts[table] = db.execute(f'SELECT count(*) n FROM {table}').fetchone()['n']
        h = hashlib.sha256()
        with db.cursor().copy(f'COPY (SELECT * FROM {table} ORDER BY 1,2) TO STDOUT') as rows:
            for row in rows:
                h.update(row)
        hashes[table] = h.hexdigest()
    check(counts == dict(works=n, movie_details=n, users=2101, tags=23, follows=5,
          work_tags=3+2*(n-4)+max(1,n//1000)+n//10+n*6//10,
          ratings=6+12*(n-5)+2000, reviews=3+3*(n-5)+2000), 'row_counts')
    indexes = db.execute("""SELECT indexname, indexdef, pg_relation_size(indexrelid) bytes
       FROM pg_indexes i JOIN pg_index x ON x.indrelid=to_regclass(i.schemaname||'.'||i.tablename)
         AND x.indexrelid=to_regclass(i.schemaname||'.'||i.indexname)
       WHERE i.schemaname=%s ORDER BY indexname""", (s,)).fetchall()
    check(sum(i['indexname'].startswith(('ix_', 'one_')) for i in indexes)
          == dict(base=0,single=6,project=12)[group], 'index_count')
    return dict(counts=counts, sha256=hashes, indexes=indexes,
                bytes=sum(i['bytes'] for i in indexes))
