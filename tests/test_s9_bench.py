"""Offline checks only. No database credentials or server required."""
from unittest.mock import MagicMock

import pytest

from scripts.bench import database as db
from scripts.bench.cases import setup, queries, GROUPS, SIZES, WRITE
from scripts.bench.report import LABELS, describe


@pytest.mark.parametrize('target', ['new_douban_test', 'template1', 'new_douban', ''])
def test_other_databases_rejected_before_connect(monkeypatch, target):
    connect = MagicMock()
    monkeypatch.setattr(db.psycopg, 'connect', connect)
    with pytest.raises(ValueError, match='invalid_target'):
        db.login('unused', target, db.MARK)
    connect.assert_not_called()


@pytest.mark.parametrize('diff', [dict(marker=None),dict(marker='PJ2:S2:TEST:v1'),
    dict(roles=0),dict(owner='elsewhere'),dict(version='140023'),dict(instance='different'),
    dict(replica=True),dict(release='pj2')])
def test_mismatched_target_fails_closed(monkeypatch, diff):
    conn = MagicMock()
    actual = db.EXPECTED | dict(marker=db.MARK,db=db.DB,release=None,roles=1) | diff
    conn.execute.return_value.fetchone.return_value = actual
    monkeypatch.setattr(db.psycopg,'connect',MagicMock(return_value=conn))
    with pytest.raises(ValueError,match='unexpected_server'):
        db.login('unused',db.DB,db.MARK)
    conn.close.assert_called_once()
    conn.execute.assert_called_once_with(db.CHECK,(['pj2_owner'],))


@pytest.mark.parametrize('row,create', [(None,False),({'marker':'foreign','owner':'postgres'},True),
                                       ({'marker':db.MARK,'owner':'other'},True)])
def test_unmarked_database_never_adopted(monkeypatch,row,create):
    admin = MagicMock()
    admin.__enter__.return_value = admin
    admin.execute.return_value.fetchone.return_value = row
    login = MagicMock(return_value=admin)
    monkeypatch.setattr(db,'login',login)
    with pytest.raises(ValueError):
        db.connect('unused', create)
    login.assert_called_once_with('unused','postgres',None)
    assert admin.execute.call_count==1
    assert admin.execute.call_args.args[0].startswith('SELECT')


@pytest.mark.parametrize('n', SIZES)
@pytest.mark.parametrize('group', GROUPS)
def test_ddl_and_sql_coverage(n,group):
    ddl = setup(n,group)
    assert ddl.count('CREATE TABLE ')==24
    assert ddl.count('CREATE INDEX ')=={'base':0,'single':6,'project':12}[group]
    assert '@N@' not in ddl
    assert not any(v in ddl.upper() for v in ('DROP ', 'TRUNCATE ', 'ALTER ROLE ', 'NEW_DOUBAN_TEST'))
    cases = queries(n,group)
    assert set(cases | WRITE) <= LABELS.keys()
    assert all('pj2.' not in query and 'p_limit' not in query and '=who' not in query
               for query in cases.values())


def test_plan_buffers_are_inclusive():
    common = {'Shared Hit Blocks':17,'Shared Read Blocks':2,'Temp Read Blocks':0,
              'Temp Written Blocks':0,'Plan Rows':1,'Actual Rows':1,'WAL Bytes':0}
    child = common | {'Node Type':'Index Only Scan','Index Name':'cover','Heap Fetches':3}
    plan = {'Plan':common | {'Node Type':'Aggregate','Plans':[child]},
            'Execution Time':0.041,'Planning Time':0.1}
    row = describe(dict(size=100,group='project',query='vote',cycle=1,plan=plan))
    assert (row['hit'],row['disk_read'],row['heap_fetches'])==(17,2,3)
    assert row['ms']==0.041
