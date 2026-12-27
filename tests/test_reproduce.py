"""S10 guard regression tests. Never connect to a database or start a process."""
from unittest.mock import Mock
import json
import sys

import pytest

from app.accounts import Accounts
from scripts.reproduce import __main__ as cli
from scripts.reproduce.cluster import Cluster, DB, HOST, MARK, ports, scrub


@pytest.mark.parametrize("db_port,web_port", [(5432,18012),(55432,5432),(1234,1234),(100,5000),(99999,8080)])
def test_bad_ports(db_port,web_port):
    with pytest.raises(ValueError):
        ports(db_port,web_port)


def test_ignore_inherited_libpq_settings(monkeypatch):
    import os
    monkeypatch.setattr(os, "environ", {"PATH":"safe","pgport":"1","PGSERVICE":"bad","SSLKEYLOGFILE":"bad"})
    scrub()
    assert os.environ == {"PATH":"safe"}


@pytest.fixture
def target(tmp_path):
    home=tmp_path.resolve()
    c=Cluster(home,55432,{})
    c.identity.write_text(json.dumps(dict(marker=MARK,home=str(home),system_id="876",port=c.port)))
    row=dict(db=DB,actor="postgres",login="postgres",owner="postgres",enc="UTF8",replica=False,
             path=str(home/"pgdata").encode(),address=HOST,listeners=HOST,port=c.port,version=140007,
             sysid="876",marker=MARK)
    conn=Mock()
    conn.execute.return_value.fetchone.return_value=row
    return c,conn,row


def test_patch_level_and_relocated_path(target):
    c,conn,row=target
    for version in (140001,140024,140099):
        row["version"]=version
        assert c.guard(conn)==version


@pytest.mark.parametrize("change", [
    dict(db="new_douban_test"),dict(db="new_douban_bench"),dict(actor="pj2_owner"),dict(owner="other"),
    dict(login="other"),dict(replica=True),dict(marker=None),dict(sysid="123"),dict(path=b"/wrong"),
    dict(version=130099),dict(version=150000),dict(enc="SQL_ASCII"),dict(listeners="*"),
    dict(address="192.0.2.1"),dict(port=5432)])
def test_identity_mismatch(target,change):
    c,conn,row=target
    row.update(change)
    with pytest.raises(ValueError):
        c.guard(conn)
    assert conn.execute.call_count==1


def test_no_overwrite(target,monkeypatch):
    c,_,_=target
    tools=Mock()
    monkeypatch.setattr(cli,"binaries",tools)
    monkeypatch.setattr(cli,"scrub",lambda:None)
    for action in ("create","verify"):
        monkeypatch.setattr(sys,"argv",["entry",action,"--state",str(c.home)])
        with pytest.raises(ValueError,match="overwrite"):
            cli.main()
    tools.assert_not_called()


def test_no_arbitrary_database():
    with pytest.raises(ValueError):
        Accounts(None,None,database="new_douban_bench")


def test_foreign_stamp_refused(target):
    c,_,_=target
    c.identity.write_text(json.dumps(dict(marker="not S10",home=str(c.home),system_id="876",port=c.port)))
    with pytest.raises(ValueError,match="stamp"):
        with c.running(False):
            pytest.fail("should not start")
