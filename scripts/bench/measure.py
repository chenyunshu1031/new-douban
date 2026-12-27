"""Correctness gates, timings, and evidence. All mutations after seeding roll back."""
import hashlib
import json
from decimal import Decimal
from time import perf_counter_ns

from .cases import GROUPS, ROUNDS, WRITE, queries
from .database import check, select_group, schema


def encode(value):
    return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True)


def digest(rows):
    return hashlib.sha256(encode(rows).encode()).hexdigest()


def verify(db, n, group, refs):
    select_group(db, n, group)
    result = {}
    same = dict(cte='stats', lateral='stats', feed_top='feed', array='tag1', exists='tag1', contains='title')
    for key, query in queries(n, group).items():
        rows = db.execute(query).fetchall()
        signature = digest(rows)
        check(refs.setdefault(same.get(key,key),signature) == signature, 'row_mismatch_' + key)
        result[key] = dict(rows=len(rows), sha256=signature)
        if len(rows) <= 5 and key not in ('reviews',):
            result[key]['example'] = rows
        if key == 'bad_join':
            check(rows[0] == dict(joined=12,votes=12,people=3,total=48,mean=4,
                                  dedup_mean=Decimal('3.5')), 'uniform_fanout')
        if key == 'cross':
            check(rows[0]['total'] == 49 and rows[0]['votes'] == 13, 'across_works')
        if key == 'skew':
            check(rows[0] == dict(joined=4,mean=4), 'within_work')
        if key == 'empty':
            check(rows[0]['joined'] == 1 and rows[0]['votes'] == 0 and rows[0]['mean'] is None,
                  'null_extension')
        if key == 'catalog':
            check([(r['work_id'], r['votes'], r['mean_score'], r['tags'], r['review_count'])
                   for r in rows] == [(1,3,4,2,2),(2,1,1,1,1),(3,0,None,0,0),(4,2,3,0,0)], 'grain')
        if key == 'stats':
            # Independent integer oracle from individual rating rows, no SQL aggregation.
            buckets = [[0]*5 for _ in range(n+1)]
            for vote in db.execute('SELECT work_id,stars::integer FROM ratings'):
                buckets[vote['work_id']][vote['stars']-1] += 1
            check(len(rows)==n, 'missing_works')
            for i, r in enumerate(rows, 1):
                b = buckets[i]
                count = sum(b)
                check(r['work_id']==i and r['votes']==count and
                      [r['s'+str(j)] for j in range(1,6)]==b, 'bucket_mismatch')
                if count:
                    total = sum(k*v for k,v in enumerate(b,1))
                    check(abs(r['mean_score'] - Decimal(total)/count) < Decimal('1e-15'), 'mean')
                else:
                    check(r['mean_score'] is None, 'zero_votes')
        expected = dict(tag1=max(1,n//1000),tag2=n//10,tag3=n*6//10,feed=30,title=1,reviews=5,chart=10)
        if key in expected:
            check(len(rows)==expected[key], 'wrong_cardinality_' + key)
    return result


def timed_plan(db, sql):
    plan = db.execute('EXPLAIN (ANALYZE, BUFFERS, WAL, FORMAT JSON) ' + sql).fetchone()['QUERY PLAN'][0]
    return plan


def sample(db, n, plans, log):
    q = {g:queries(n,g) for g in GROUPS}
    for write in (False, True):
        for cycle in range(ROUNDS+1):  # cycle 0 is a recorded warm-up
            start = cycle % len(GROUPS)
            for group in GROUPS[start:]+GROUPS[:start]:
                select_group(db, n, group)
                with db.transaction(force_rollback=True):
                    if not write:
                        db.execute('SET TRANSACTION READ ONLY')
                    for name, statement in (WRITE if write else q[group]).items():
                        plan = timed_plan(db, statement)
                        if write:
                            check(plan['Plan']['Plans'][0]['Actual Rows']==100, 'write_batch')
                        plans.write(encode(dict(size=n,group=group,cycle=cycle,query=name,plan=plan))+'\n')
            if cycle in (0, ROUNDS):
                log(f'{n} {"write" if write else "read"} cycle={cycle}')


def elapsed(db, query):
    start = perf_counter_ns()
    cur = db.execute(query)
    result = cur.fetchall() if cur.description else None
    return (perf_counter_ns()-start)/1e6, result


def freshness(db, n):
    """Compare full recomputation, snapshot and transaction-local deltas on the same trace."""
    select_group(db, n, 'project')
    read = 'SELECT votes,mean_score,s1,s2,s3,s4,s5 FROM {} WHERE work_id=3'
    trace = [
        ('insert', """INSERT INTO ratings(rating_id,user_id,work_id,stars,created_at,updated_at)
          OVERRIDING SYSTEM VALUE VALUES(910000,2101,3,5,'2025-02-01 UTC','2025-02-01 UTC')""", 1,0,1),
        ('update', 'UPDATE ratings SET stars=2 WHERE rating_id=910000', 0,1,-1),
        ('delete', 'DELETE FROM ratings WHERE rating_id=910000', -1,-1,0),
    ]
    events = []
    with db.transaction(force_rollback=True):
        db.execute(f"SET LOCAL search_path={schema(n,'project')},pg_catalog,pg_temp")
        db.execute('CREATE MATERIALIZED VIEW snap AS SELECT * FROM v_stats')
        db.execute('CREATE UNIQUE INDEX snap_key ON snap(work_id)')
        db.execute("""CREATE TABLE delta AS SELECT work_id,votes,s1,s2,s3,s4,s5 FROM v_stats""")
        db.execute('CREATE UNIQUE INDEX delta_key ON delta(work_id)')
        db.execute("""CREATE VIEW delta_v AS SELECT *,
            (s1+2*s2+3*s3+4*s4+5*s5)::numeric/nullif(votes,0) mean_score FROM delta""")
        db.execute('ANALYZE snap')
        db.execute('ANALYZE delta')
        space = db.execute("""SELECT pg_total_relation_size('snap') snapshot_bytes,
                            pg_total_relation_size('delta') delta_bytes""").fetchone()
        for cycle in range(ROUNDS+1):
            with db.transaction(force_rollback=True):
                for op, sql, dv, d2, d5 in trace:
                    write, _ = elapsed(db, sql)
                    extra, _ = elapsed(db, f"""UPDATE delta SET votes=votes+({dv}),s2=s2+({d2}),
                                          s5=s5+({d5}) WHERE work_id=3""")
                    rt, live = elapsed(db, read.format('v_stats'))
                    dt, inc = elapsed(db, read.format('delta_v'))
                    st, old = elapsed(db, read.format('snap'))
                    refresh, _ = elapsed(db, 'REFRESH MATERIALIZED VIEW snap')
                    fresh = db.execute(read.format('snap')).fetchall()
                    check(live==inc==fresh and old!=live and
                          live[0]['mean_score']==dict(insert=5,update=2,delete=None)[op], 'freshness')
                    events.append(dict(cycle=cycle,op=op,live=live[0],before_refresh=old[0],
                                       delta=inc[0],after_refresh=fresh[0],base_write_ms=write,
                                       delta_extra_ms=extra,refresh_ms=refresh,live_read_ms=rt,
                                       delta_read_ms=dt,snapshot_read_ms=st))
                # Abort an outstanding change rather than an already balanced insert/delete.
                db.execute(trace[0][1])
                db.execute('UPDATE delta SET votes=1,s5=1 WHERE work_id=3')
                db.execute('REFRESH MATERIALIZED VIEW snap')
                check(all(db.execute(read.format(view)).fetchone()['mean_score']==5
                          for view in ('snap','delta_v','v_stats')), 'pending')
            check(all(db.execute(read.format(view)).fetchone()['votes']==0
                      for view in ('snap','delta_v','v_stats')), 'rollback')
    return dict(space=space,events=events,rollback_checks=ROUNDS+1)
