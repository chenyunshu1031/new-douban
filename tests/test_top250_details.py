"""Offline checks using the user's existing ranking and saved film, never a second invented movie."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pytest

from scripts import top250_details as details
from scripts.movie_io import LOCAL, REPO, check_source, read


@pytest.fixture
def board(monkeypatch, tmp_path):
    if not any(details.OUT.glob("*-dom/list.clean.json")) or not all(
        (LOCAL / stage / "1292052.json").is_file() for stage in ("raw", "clean")
    ):
        pytest.skip("需要本机已保存的榜单和已核验的真实电影详情")
    snapshot, ranking = details.load_board()
    row = next(r for r in ranking["records"] if r["external_id"] == "1292052")
    # Use a separate destination even when simulating retries and error recovery.
    monkeypatch.setattr(details, "load_board", lambda: (snapshot, ranking))
    with TemporaryDirectory(dir=tmp_path) as folder:
        monkeypatch.setattr(details, "OUTPUT", Path(folder) / "merged")
        yield snapshot, ranking, row


@pytest.fixture
def projection(board):
    """Reformat only previously observed fields for the new parser's field contract."""
    raw, = read(LOCAL / "raw" / "1292052.json")["records"]
    page = {key: raw[key] for key in details.KEYS if key in raw}
    dates = [e["date"] + ("(" + e["label"] + ")" if e["label"] else "") for e in raw["release_dates"]]
    stamp = datetime.fromisoformat(raw["observed_at"]).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    page.update(declared_id=raw["external_id"], year=raw["title_year"], cast_names=[],
                release_dates=dates, published=[], observed_at=stamp)
    assert set(page) == details.KEYS
    return page


def test_reuse_preserves_all_ranks_and_observations(board, projection):
    snapshot, listing, film = board
    batch = details.prepare()
    assert batch["method"] == details.MERGED and batch["list_snapshot"] == snapshot
    assert batch["list_method"] == listing["method"] == details.DOM
    assert batch["import_ready"] is False and batch["synthetic"] is False and batch["detail_requests"] == 0
    assert batch["counts"]["movies"] == 10
    with pytest.raises(ValueError):
        check_source(batch)
    for source, row in zip(listing["records"], batch["records"], strict=True):
        for key, value in source.items():
            if key not in details.MISSING:
                assert row[key] == value
        if not row["detail"]["sources"]:
            assert all(row[key] is None for key in details.MISSING)
    joined = next(r for r in batch["records"] if r["external_id"] == film["external_id"])
    saved = details.saved_detail(film)
    assert joined["detail"]["sources"][0]["method"] == "saved_html"
    assert joined["detail"]["sources"][0]["observed_at"] == saved["observed_at"]
    assert joined["detail"]["rating"] == saved["rating"]
    assert joined["external_rating"] == film["external_rating"]
    assert joined["synopsis"] == saved["synopsis"] and joined["reviews"] == saved["reviews"]
    assert joined["release_dates"] == saved["release_dates"] and joined["full_cast"] is None
    assert len(joined["tags"]) == len(set(joined["tags"]))
    dest = details.OUTPUT / details.FILENAME
    before = (dest.stat().st_mtime_ns, dest.read_bytes())
    result = details.receive(snapshot, [projection, projection])
    assert result["skipped"] == 2 and not result["accepted"] and not result["errors"]
    assert details.prepare(verify=True) == batch
    assert before == (dest.stat().st_mtime_ns, dest.read_bytes())
    assert not (details.OUTPUT / "selected").exists()


def test_duplicate_reviews_and_mixed_batch(board, projection, monkeypatch):
    snapshot, _, film = board
    key = film["external_id"]
    old = details.saved_detail(film)
    monkeypatch.setattr(details, "saved_detail", lambda row: None)
    a, b = projection["reviews"]
    projection["reviews"] = [a, a, dict(b, body=a["body"]), b]
    result = details.receive(snapshot, [dict(projection, declared_id=None), projection, projection, {}])
    assert result["errors"] == [{"id": key, "error": "subject_mismatch"}, {"error": "outside_ranking"}]
    assert result["accepted"] == [key] and result["skipped"] == 1
    batch = details.prepare(verify=True)
    assert batch["counts"]["summary_and_reviews"] == 1
    joined = next(r for r in batch["records"] if r["external_id"] == key)
    assert joined["reviews"] == old["reviews"] and joined["synopsis"] == old["synopsis"]
    assert joined["detail"]["sources"][0]["method"] == details.SELECTED
    assert len(list((details.OUTPUT / "selected").glob("*/*.json"))) == 1
    assert details.receive(snapshot, [projection])["skipped"] == 1


def test_partial_entry_can_be_completed_in_another_click(board, projection, monkeypatch):
    snapshot, _, film = board
    monkeypatch.setattr(details, "saved_detail", lambda row: None)
    first = dict(projection, reviews=[])
    result = details.receive(snapshot, [first])
    assert result["counts"]["with_synopsis"] == 1 and result["counts"]["summary_and_reviews"] == 0
    assert details.receive(snapshot, [first])["skipped"] == 1
    # The second read has its own real observation time. Output is confined to pytest's temp folder.
    stamp = datetime.now(timezone.utc)
    second = dict(projection, synopsis=None, observed_at=stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    assert details.receive(snapshot, [second])["counts"]["summary_and_reviews"] == 1
    row = next(r for r in details.prepare(verify=True)["records"] if r["external_id"] == film["external_id"])
    one, two = row["detail"]["sources"]
    assert "synopsis" in one["fields"] and two["fields"] == ["reviews"]
    assert "synopsis" not in row["missing_fields"] and "reviews" not in row["missing_fields"]


@pytest.mark.parametrize(("change", "error"), [
    ({"html": ""}, "unexpected_fields"), ({"declared_id": None}, "subject_mismatch"),
    ({"locator": ""}, "subject_mismatch"), ({"observed_at": ""}, "observation_time"),
    ({"synopsis": None, "reviews": []}, "no_summary_or_reviews"),
    ({"duration": "PT"}, "duration"), ({"score": "11"}, "rating_bounds"),
    ({"reviews": [{"author": None}]}, "review_fields"), ({"voters": "-1"}, "voters"),
])
def test_reject_unusable_fields_without_writing_detail(board, projection, monkeypatch, change, error):
    snapshot, _, row = board
    monkeypatch.setattr(details, "saved_detail", lambda movie: None)
    result = details.receive(snapshot, [dict(projection, **change)])
    assert not result["accepted"] and result["errors"] == [{"id": row["external_id"], "error": error}]
    assert result["counts"]["with_detail"] == 0 and not (details.OUTPUT / "selected").exists()


def test_wrong_snapshot_or_wrong_film(board, projection):
    snapshot, listing, film = board
    other = next(row for row in listing["records"] if row["external_id"] != film["external_id"])
    with pytest.raises(ValueError, match="wrong_ranking"):
        details.receive("", [projection])
    with pytest.raises(ValueError, match="subject_mismatch"):
        details.detail_from_page(projection, other)
    with pytest.raises(ValueError, match="title_mismatch"):
        details.detail_from_page(dict(projection, title=other["title"]), film)
    assert not details.OUTPUT.exists()


def test_reject_changed_source_on_rebuild(board, projection, monkeypatch):
    snapshot, _, film = board
    monkeypatch.setattr(details, "saved_detail", lambda row: None)
    details.receive(snapshot, [projection])
    target = details.OUTPUT / details.FILENAME
    before = target.read_bytes()
    source, = (details.OUTPUT / "selected" / film["external_id"]).glob("*.json")
    data = read(source)
    data["reviews"][0]["author"] = None
    source.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="review_fields"):
        details.prepare()
    assert target.read_bytes() == before


def test_verification_is_read_only(board):
    with pytest.raises(ValueError, match="merged_readback_mismatch"):
        details.prepare(verify=True)
    assert not details.OUTPUT.exists()
    details.prepare()
    dest = details.OUTPUT / details.FILENAME
    data = read(dest)
    data["records"].pop()
    dest.write_text(json.dumps(data), encoding="utf8")
    before = dest.read_bytes()
    with pytest.raises(ValueError, match="merged_readback_mismatch"):
        details.prepare(verify=True)
    assert dest.read_bytes() == before


@pytest.mark.skipif(os.environ.get("PJ2_EDGE_OFFLINE_TEST") != "1", reason="可选的断网 Edge 真实页面核对")
def test_offline_edge_matches_real_detail(board, monkeypatch):
    snapshot, _, film = board
    html = next((LOCAL / "html" / n for n in ("1292052.html", "肖申克的救赎 (豆瓣).html")
                 if (LOCAL / "html" / n).is_file()), None)
    assert html is not None
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PG", "DATABASE_", "SSLKEYLOGFILE"))}
    result = subprocess.run(["node", "tests/selected_details.cjs", html, details.OUT / snapshot / "list.clean.json"],
                            cwd=REPO, env=env, capture_output=True, timeout=55)
    assert result.returncode == 0, result.stderr.decode("utf8", errors="replace")[:140]
    observed = json.loads(result.stdout)
    assert observed["mode"] == "offline_saved_html" and observed["network"] == 0 and observed["candidates"] == 10
    page = observed["page"]
    expected, actual = details.saved_detail(film), details.detail_from_page(page, film)
    fields = ("title", "external_id", "locator", "synopsis", "genres", "release_dates", "release_value",
              "directors", "reviews", "member_tags", "runtime_min", "rating", "voter_source", "structured_voters")
    assert [key for key in fields if actual[key] != expected[key]] == []
    assert details.receive(snapshot, [page])["skipped"] == 1
    monkeypatch.setattr(details, "saved_detail", lambda row: None)
    assert details.receive(snapshot, [page])["accepted"] == [film["external_id"]]
    data = details.prepare(verify=True)
    row = next(r for r in data["records"] if r["external_id"] == film["external_id"])
    assert row["detail"]["cast_names"] == page["cast_names"] and row["full_cast"] is None
    assert row["reviews"] == expected["reviews"] and row["synopsis"] == expected["synopsis"]
