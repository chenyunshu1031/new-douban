"""Opt-in S3 check of the user's local document. Never fetch a URL or create test movies."""
from decimal import Decimal

import pytest

from scripts import collect_movies
from scripts.clean_movies import clean
from scripts.douban_detail import DetailPage, excerpt
from scripts.movie_io import LOCAL, REAL, review_ok

SUBJECT = "1292052"
INPUTS = [LOCAL / "html" / name for name in (f"{SUBJECT}.html", "肖申克的救赎 (豆瓣).html")]
PAGE = next((p for p in INPUTS if p.is_file()), INPUTS[0])
pytestmark = pytest.mark.skipif(not PAGE.is_file(), reason="需要本机保存的真实电影详情 HTML")


@pytest.fixture(scope="module")
def actual():
    raw = collect_movies.saved_pages([PAGE])
    result = clean(raw)
    assert result["counts"] == dict(input=1, valid=1, rejected=0, duplicates=0)
    page = DetailPage()
    page.feed(PAGE.read_text(encoding="utf-8-sig"))
    page.close()
    return raw, result, page


def test_assisted_source_and_movie(actual):
    raw, batch, page = actual
    assert raw["source"] == batch["source"] == REAL and raw["synthetic"] is batch["synthetic"] is False
    assert raw["method"] == batch["method"] == "saved_html"
    assert batch["batch_key"] == f"douban_movie:saved-{SUBJECT}"
    item = batch["records"][0]["item"]
    assert item["external_id"] == SUBJECT
    assert item["locator"] == f"https://movie.douban.com/subject/{SUBJECT}/"
    assert "肖申克的救赎" in item["title"]
    assert not page.blocked and len(page.movies) == 1


def test_all_release_events_and_credits(actual):
    raw, batch, page = actual
    record = batch["records"][0]
    item = record["item"]
    events = record["release_dates"]
    assert events == raw["records"][0]["release_dates"]
    assert len({e["date"] for e in events}) >= 2
    assert record["title_year"] == "1994"
    assert item["release_value"] == min(e["date"] for e in events if e["date"].startswith("1994-"))
    for visible in page.fields["releases"]:
        assert any(e["date"] in visible and (not e["label"] or e["label"] in visible) for e in events)
    assert item["release_value"] in {e["date"] for e in events}
    assert set(record["genres"]) == set(page.fields["tags"]) == {"剧情", "犯罪"}
    assert record["member_tags"] == list(dict.fromkeys(page.fields["member_tags"]))
    assert item["tags"] == list(dict.fromkeys(record["genres"] + record["member_tags"]))
    directors = [c["name"] for c in item["creators"] if c["credits"][0]["role"] == "导演"]
    assert directors and directors == list(dict.fromkeys(page.fields["directors"]))
    assert item["details"]["runtime_min"] > 0


def test_summary_rating_and_short_reviews(actual):
    raw, batch, page = actual
    row, item = raw["records"][0], batch["records"][0]["item"]
    assert item["synopsis"] == excerpt(page.fields["summary"][0], 160)
    rating = item["rating"]
    assert Decimal(rating["score"]) == Decimal(page.fields["score"][0])
    assert rating["voter_count"] == int(page.fields["voters"][0].replace(",", "").replace("，", "")) > 0
    assert batch["records"][0]["voter_source"] == "v:votes"
    embedded = int(page.movies[0]["aggregateRating"]["ratingCount"])
    if embedded != rating["voter_count"]:
        assert row["structured_voters"] == batch["records"][0]["structured_voters"] == embedded
    assert 1 <= len(item["reviews"]) <= 2
    assert len({r["comment_key"] for r in item["reviews"]}) == len(item["reviews"])
    for comment in row["reviews"]:
        assert set(comment) == {"comment_key", "body"} and comment["comment_key"].isdigit()
        assert review_ok(comment["body"]) and len(comment["body"]) <= 60
        assert comment in item["reviews"]
