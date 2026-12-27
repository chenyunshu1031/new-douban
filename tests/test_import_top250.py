"""Offline checks on the real local sample. No network, credentials, or DB access."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import MagicMock, Mock, call

import pytest

from scripts import import_top250 as command, prepare_top250 as sample
from scripts.movie_db import resolve_director
from scripts.movie_io import REAL, read
from scripts.top250_details import FILENAME, OUTPUT, SELECTED


@pytest.fixture
def data(monkeypatch):
    # Use the same private JSON as scripts.reproduce, without opening any external raw pages.
    from pathlib import Path
    import os
    local = Path(__file__).resolve().parents[1] / "data/sample/movies.douban.clean.json"
    target = Path(os.environ.get("PJ2_TEST_SAMPLE") or local)
    if os.environ.get("PJ2_TEST_SAMPLE") and not target.is_file():
        pytest.fail("PJ2_TEST_SAMPLE must name a readable clean JSON file")
    monkeypatch.setattr(sample, "DEFAULT", target)
    if not sample.DEFAULT.is_file():
        pytest.skip("需要本机清洗 JSON")
    return read(sample.DEFAULT)


def test_matches_original_observations(data):
    if not (OUTPUT / FILENAME).is_file():
        pytest.skip("独立提交包无需原始摘录")
    assert sample.build_sample() == data
    saved = read(OUTPUT / FILENAME)["records"]
    assert sum(len(row["release_dates"]) for row in data["records"]) == 24
    for row, merged in zip(data["records"], saved, strict=True):
        rating = merged["detail"]["rating"]
        assert row["score"] == rating["score"] and row["voters"] == rating["voter_count"]
        assert row["list_rating"] == merged["external_rating"]
        assert row["observed_at"] == merged["detail"]["sources"][0]["observed_at"]
        assert row["synopsis"] == merged["synopsis"] and row["reviews"] == merged["reviews"]
        assert row["runtime_min"] == merged["runtime_min"]
        if row["external_id"] in ("1292720", "1292063"):
            assert rating["scale_min"] is rating["scale_max"] is row["runtime_min"] is None
            assert row["scale_basis"] == "same_source_consensus"
        else:
            assert row["scale_basis"] == "detail"


def test_standalone_file_and_origins(data, monkeypatch):
    expected = sample.batches(data)
    assert [(p["method"], len(p["records"])) for p in expected] == [(sample.SAVED, 1), (SELECTED, 9)]
    assert len({p["batch_key"] for p in expected}) == 2
    records = [r for p in expected for r in p["records"]]
    assert [r["item"]["external_id"] for r in records] == list(sample.SUBJECTS)
    assert all(datetime.fromisoformat(r["observed_at"]).utcoffset() is not None for r in records)
    assert sum(len(r["item"]["tags"]) for r in records) == 32
    assert len({t for r in records for t in r["item"]["tags"]}) == 16
    assert len({c["comment_key"] for r in records for c in r["item"]["reviews"]}) == 20
    assert all(set(c) == {"body", "comment_key"} for r in records for c in r["item"]["reviews"])
    assert all("creator_id" not in r["item"]["creators"][0] for r in records)
    monkeypatch.setattr(command, "build_sample", lambda: pytest.fail("unexpected raw input read"))
    monkeypatch.setattr(command, "password_prompt", lambda: None)
    run = Mock()
    monkeypatch.setattr(command, "run", run)
    for flag, action in (([], "trial"), (["--verify"], "verify"), (["--commit"], "commit")):
        monkeypatch.setattr("sys.argv", ["import_top250", "--data", str(sample.DEFAULT), *flag])
        assert command.main() == 0 and run.call_args.args[1:3] == (expected, action)


def test_director_requires_verified_same_batch_credit(data):
    part = sample.batches(data)[1]
    linked, = [r for r in part["records"] if "director_from" in r]
    assert (linked["director_from"], linked["item"]["external_id"]) == sample.NOLAN
    original = deepcopy(linked)
    conn = Mock()
    with pytest.raises(ValueError, match="director_reference_order"):
        resolve_director(conn, part, linked, {})
    first = (REAL, "movie", sample.NOLAN[0])
    prior = {first: (55,)}
    conn.execute.return_value.fetchone.return_value = None
    with pytest.raises(ValueError, match="missing_director_reference"):
        resolve_director(conn, part, linked, prior)
    credit = dict(creator_id=42, name=linked["item"]["creators"][0]["name"], kind="person",
                  role="导演", position=1)
    conn.execute.return_value.fetchone.return_value = dict(credits=[credit])
    resolved = resolve_director(conn, part, linked, prior)
    assert resolved["creators"][0]["creator_id"] == 42 and linked == original
    assert conn.execute.call_args.args[1] == (*first, 55, part["batch_key"])
    credit["role"] = "演员"
    with pytest.raises(ValueError, match="director_reference_mismatch"):
        resolve_director(conn, part, linked, prior)


@pytest.mark.parametrize("change,code", [
    (lambda d: d.update(synthetic=True), "sample_origin"),
    (lambda d: d["records"].pop(), "wrong_top_ten"),
    (lambda d: d["records"][0].update(method=SELECTED), "wrong_provenance"),
    (lambda d: d["records"][2].update(locator=d["records"][1]["locator"]), "locator"),
    (lambda d: d["records"][3].update(maximum="5"), "source_scale"),
    (lambda d: d["records"][4].update(score="11"), "rating_bounds"),
    (lambda d: d["records"][5].update(voters=None), "invalid_voter_observation"),
    (lambda d: d["records"][6]["reviews"].pop(), "missing_or_duplicate_reviews"),
    (lambda d: d["records"][7]["reviews"][0].update(author=""), "unexpected_or_duplicate_comment"),
    (lambda d: d["records"][8]["reviews"].__setitem__(1, d["records"][0]["reviews"][0]),
     "unexpected_or_duplicate_comment"),
    (lambda d: d["records"][9].update(tags=[]), "tags"),
])
def test_stop_before_password(data, monkeypatch, capsys, change, code):
    change(data)
    monkeypatch.setattr(command, "read", lambda path: data)
    monkeypatch.setattr(command, "password_prompt", lambda: pytest.fail("unexpected password prompt"))
    monkeypatch.setattr("sys.argv", ["import_top250", "--data", str(sample.DEFAULT), "--commit"])
    assert command.main() == 1 and "FAILED " + code in capsys.readouterr().out


@pytest.mark.parametrize("action", ["verify", "trial", "commit"])
def test_existing_import_never_commits_another_copy(data, monkeypatch, action):
    parts = sample.batches(data)
    conn = MagicMock()
    opened = MagicMock()
    opened.__enter__.return_value = conn
    connect = Mock(return_value=opened)
    saved = dict(mapping=[r["external_id"] for r in data["records"]], users=[])
    begin, report, stage, log = Mock(return_value=saved), Mock(), Mock(return_value=saved), Mock()
    monkeypatch.setattr(command, "connect", connect)
    monkeypatch.setattr(command, "begin", begin)
    monkeypatch.setattr(command, "report", report)
    monkeypatch.setattr(command, "check_rows", Mock())
    monkeypatch.setattr(command, "stage", stage)
    monkeypatch.setattr(command, "test_rollback", lambda *args: pytest.fail("unexpected first import"))
    command.run(None, parts, action, log)
    report.assert_called_once_with(conn, parts, saved, log, initial=False)
    if action == "verify":
        assert connect.call_count == 1
        begin.assert_called_once_with(conn, readonly=True)
        stage.assert_not_called()
        log.assert_called_with("PJ2_TOP10_VERIFIED read_only=true")
    else:
        assert connect.call_count == 2
        assert conn.transaction.call_args_list == [call(), call(), call(force_rollback=True), call()]
        stage.assert_called_once_with(conn, parts, saved)
        log.assert_called_with("PJ2_TOP10_OK new_commit=False persisted=10")


def test_partial_import_stops_before_replay(data, monkeypatch):
    opened = MagicMock()
    monkeypatch.setattr(command, "connect", Mock(return_value=opened))
    # A single existing entry is neither a fresh database nor the full matching sample.
    one = data["records"][0]
    first = dict(external_id=one["external_id"], batch_key="other", locator=one["locator"],
                 observed_at=datetime.fromisoformat(one["observed_at"]))
    monkeypatch.setattr(command, "begin", Mock(return_value=dict(mapping=[first], users=[])))
    stage = Mock()
    monkeypatch.setattr(command, "stage", stage)
    with pytest.raises(ValueError, match="missing_extra_or_changed_mapping"):
        command.run(None, sample.batches(data), "commit", Mock())
    stage.assert_not_called()
