"""Fixed query shapes. SQL identifiers and values come only from this module."""
from pathlib import Path

from ..movie_io import REPO

INIT = REPO / 'database/init'
HERE = Path(__file__).parent
SIZES = (100, 1000, 10000)
GROUPS = ('base', 'single', 'project')
ROUNDS = 11
SINGLE = """
CREATE INDEX one_title ON pj2.works(title);
CREATE INDEX one_tag ON pj2.work_tags(tag_id);
CREATE INDEX one_vote ON pj2.ratings(work_id);
CREATE INDEX one_review ON pj2.reviews(work_id);
CREATE INDEX one_rater ON pj2.ratings(user_id);
CREATE INDEX one_author ON pj2.reviews(user_id);
"""


def read(name):
    return (INIT / name).read_text(encoding='utf-8-sig')


def setup(n, group):
    tables = read('01_tables.sql')
    if tables.count('CREATE TABLE ') != 24 or tables.count('CREATE INDEX ') != 12:
        raise ValueError('unexpected project DDL')
    if group != 'project':
        tables = tables.partition('CREATE INDEX ')[0] + (SINGLE if group == 'single' else '')
    return '\n'.join([tables, read('04_statistics.sql'), read('05_public.sql'),
                      (HERE / 'seed.sql').read_text(encoding='utf8').replace('@N@', str(n))])


METRICS = 'count(*) votes,avg(stars) mean_score,' + ','.join(
    f'count(*) FILTER (WHERE stars={i}) s{i}' for i in range(1, 6))
FIELDS = 'work_id,votes,mean_score,s1,s2,s3,s4,s5'
ROLLUP = f'SELECT work_id,{METRICS} FROM ratings GROUP BY work_id'
PROJECT = f'SELECT {FIELDS} FROM v_stats ORDER BY work_id'
COALESCED = 'w.work_id,coalesce(a.votes,0) votes,a.mean_score,' + ','.join(
    f'coalesce(a.s{i},0) s{i}' for i in range(1, 6))
CTE = f"""WITH a AS ({ROLLUP}) SELECT {COALESCED} FROM works w LEFT JOIN a USING(work_id)
          WHERE state='active' ORDER BY work_id"""
LATERAL = f"""SELECT w.work_id,a.* FROM works w CROSS JOIN LATERAL
              (SELECT {METRICS} FROM ratings r WHERE r.work_id=w.work_id) a
              WHERE state='active' ORDER BY work_id"""
BAD = """SELECT count(*) joined,count(r.rating_id) votes,count(DISTINCT r.rating_id) people,
 sum(stars) total,avg(stars) mean,avg(DISTINCT stars) dedup_mean
 FROM works w LEFT JOIN ratings r USING(work_id) LEFT JOIN work_tags t USING(work_id)
 LEFT JOIN reviews v USING(work_id) WHERE w.work_id"""
SKEW = """SELECT count(*) joined,avg(stars) mean FROM ratings r
 LEFT JOIN (VALUES (2,1),(2,2),(2,3),(3,1)) a(uid,k) ON r.user_id=a.uid
 WHERE work_id=4"""
WRITE = {
    'insert': """INSERT INTO ratings(rating_id,user_id,work_id,stars,created_at,updated_at)
 OVERRIDING SYSTEM VALUE SELECT 900000+i,2101,i,4,'2025-02-01 UTC','2025-02-01 UTC'
 FROM generate_series(1,100) i""",
    'update': """UPDATE ratings SET stars=2,updated_at='2025-02-02 UTC'
 WHERE user_id=2101 AND rating_id BETWEEN 900001 AND 900100""",
    'delete': 'DELETE FROM ratings WHERE user_id=2101 AND rating_id BETWEEN 900001 AND 900100',
}


def feed():
    body = read('07_community.sql').split('WITH events AS (', 1)[1].split(';', 1)[0]
    return ('WITH events AS (' + body).replace('pj2.', '').replace('=who', '=1').replace('LIMIT p_limit', 'LIMIT 30')


def top_feed():
    # Filter inactive works BEFORE each local LIMIT. Same tie breakers as the final sort.
    parts = []
    for kind, val in [('rating', 'r.stars,NULL::text AS body'), ('review', 'NULL::numeric AS stars,r.body')]:
        parts.append(f"""(SELECT r.work_id,w.title,r.created_at,'{kind}'::text AS kind,
            r.{kind}_id AS event_id,{val} FROM {kind}s r JOIN works w USING(work_id)
            WHERE r.user_id=f.followee_id AND w.state='active'
            ORDER BY r.created_at DESC,r.{kind}_id DESC LIMIT 30)""")
    return """SELECT u.user_id,u.nickname,e.* FROM follows f JOIN users u
      ON f.followee_id=u.user_id AND u.enabled CROSS JOIN LATERAL (
      """ + ' UNION ALL '.join(parts) + """) e WHERE f.follower_id=1
      ORDER BY e.created_at DESC,e.kind DESC,e.event_id DESC LIMIT 30"""


def queries(n, group):
    q = {
        'bad_join': BAD + '=1', 'cross': BAD + ' IN (1,2)', 'empty': BAD + '=3', 'skew': SKEW,
        'catalog': """SELECT work_id,votes,mean_score,s1,s2,s3,s4,s5,cardinality(tags) tags,
                      review_count FROM v_catalog WHERE work_id<=4 ORDER BY work_id""",
        'vote': f'SELECT {METRICS} FROM ratings WHERE work_id=5',
        'hot_vote': f'SELECT {METRICS} FROM ratings WHERE work_id={n}',
        'reviews': f"""SELECT review_id,body,created_at FROM reviews WHERE work_id={n}
                       ORDER BY created_at DESC,review_id DESC LIMIT 5""",
        'title': "SELECT work_id FROM works WHERE state='active' AND title='【合成】S9-000055'",
        'contains': "SELECT work_id FROM works WHERE state='active' AND title ILIKE '%9-000055%' ESCAPE '!'",
        'feed': feed(), 'feed_top': top_feed(), 'stats': PROJECT, 'cte': CTE,
        'chart': """SELECT work_id,mean_score,votes FROM v_stats WHERE votes>0
                    ORDER BY mean_score DESC,votes DESC,work_id LIMIT 10""",
    }
    for k in (1, 2, 3):
        q[f'tag{k}'] = f"""SELECT w.work_id FROM works w JOIN work_tags t USING(work_id)
          WHERE w.state='active' AND w.work_type='movie' AND t.tag_id={k} ORDER BY w.work_id"""
    if group == 'project':
        q['lateral'] = LATERAL
        q['array'] = """SELECT work_id FROM v_catalog WHERE work_type='movie'
                        AND tags @> ARRAY['tag-1'] ORDER BY work_id"""
        q['exists'] = """SELECT w.work_id FROM works w WHERE state='active' AND work_type='movie'
                     AND EXISTS (SELECT FROM work_tags wt JOIN tags t USING(tag_id)
                     WHERE wt.work_id=w.work_id AND t.tag_key='tag-1') ORDER BY work_id"""
    return q
