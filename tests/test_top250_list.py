"""Use only the locally captured movie ranking. No requests or synthetic movie fixtures."""
from copy import deepcopy
from datetime import datetime

import pytest

from scripts import top250_list as listing
from scripts.movie_io import check_source, read


@pytest.fixture(scope="module")
def snapshot():
    folders = sorted(listing.OUT.glob("*-dom"))
    if not folders:
        pytest.skip("需要本机已有的榜单 DOM 摘录")
    folder = folders[-1]
    return read(folder / "list.raw.json"), read(folder / "list.clean.json")


def test_list_readback_and_provenance(snapshot):
    raw, saved = snapshot
    cleaned = listing.clean_list(raw)
    assert cleaned == saved
    assert saved["method"] == listing.DOM and saved["synthetic"] is False
    assert saved["detail_requests"] == 0 and saved["import_ready"] is False
    assert datetime.fromisoformat(saved["observed_at"]).utcoffset().total_seconds() == 0
    assert [r["rank"] for r in saved["records"]] == list(range(1, 11))
    assert len({r["external_id"] for r in saved["records"]}) == 10
    for original, row in zip(raw["records"], saved["records"], strict=True):
        assert row["locator"] == original["locator"] == listing.BASE + "/subject/" + row["external_id"] + "/"
        assert row["observed_at"] == raw["observed_at"]
        assert row["title"] == original["title"]
        assert all(t in original["heading"] for t in row["other_titles"])
        assert all(name in original["credits"] for name in row["directors"])
        assert row["cast_excerpt"] is None or row["cast_excerpt"] in original["credits"]
        assert str(row["release_year"]) in original["metadata"]
        assert all(g in original["metadata"] for g in row["regions"] + row["genres"])
        assert row["external_rating"]["score"] == original["score"]
        votes = original["voters"].removesuffix("人评价").replace(",", "").replace("，", "")
        assert row["external_rating"]["voter_count"] == int(votes)
        assert row["list_quote"] == original["quote"]
        assert row["playable_badge"] == original["badge"]
        assert all(row[k] is None for k in listing.MISSING)
        assert "item" not in row and "rating" not in row
    for batch in (raw, saved):
        with pytest.raises(ValueError):
            check_source(batch)


def test_real_alias_separators_and_cast(snapshot):
    raw, saved = snapshot
    for source, row in zip(raw["records"], saved["records"], strict=True):
        if "(港 / 台)" in source["heading"]:
            assert any("(港 / 台)" in t for t in row["other_titles"])
        if source["credits"].endswith(("...", "…")):
            assert row["cast_truncated"] is True
            assert row["cast_excerpt"].endswith(("...", "…"))


def test_replay_keeps_existing_files_unchanged(snapshot):
    raw, saved = snapshot
    folder = sorted(listing.OUT.glob("*-dom"))[-1]
    before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.glob("list.*.json")}
    assert set(before) == {"list.clean.json", "list.raw.json"}
    path, result = listing.save_list(raw)
    assert path == folder and result == saved
    assert before == {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.glob("list.*.json")}


@pytest.mark.parametrize("error", ["duplicate", "position", "short", "missing_votes", "unrelated",
                                   "other_page", "wrong_source", "missing_time"])
def test_invalid_copy_stops_before_saving(snapshot, tmp_path, monkeypatch, error):
    raw = deepcopy(snapshot[0])
    rows = raw["records"]
    if error == "duplicate":
        rows[1]["locator"] = rows[0]["locator"]
    elif error == "position":
        rows.reverse()
    elif error == "short":
        rows.pop()
    elif error == "missing_votes":
        rows[0]["voters"] = ""
    elif error == "unrelated":
        rows[0]["locator"] = raw["list_url"]
    elif error == "other_page":
        raw["list_url"] = rows[0]["locator"]
    elif error == "wrong_source":
        raw["method"] = "saved_html"
    else:
        raw.pop("observed_at")
    monkeypatch.setattr(listing, "OUT", tmp_path)
    with pytest.raises(ValueError):
        listing.save_list(raw)
    assert not list(tmp_path.iterdir())
