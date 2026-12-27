"""Browser branch tests with generated fixtures. No Douban traffic, PostgreSQL or account."""
from unittest.mock import MagicMock

import pytest

from scripts import browser_movies as browser
from scripts import collect_movies as collect
from scripts import import_movies as importer
from scripts import movie_io


@pytest.fixture
def commands(monkeypatch, tmp_path):
    monkeypatch.setattr(movie_io, "LOCAL", tmp_path)
    monkeypatch.setattr(browser, "public_delay", MagicMock(return_value=12))
    monkeypatch.setattr(browser.time, "sleep", MagicMock())
    monkeypatch.setattr(importer, "authenticate", MagicMock(side_effect=AssertionError("unexpected PG")))
    monkeypatch.setattr(browser, "navigate", MagicMock())
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--playwright", "101"])


def fake_result():
    source = movie_io.read(movie_io.REPO / "tests/fixtures/synthetic_movies.json")["movies"][0]
    fragment = collect.fixture_page(source).decode().replace("synthetic://pj2/movie/101", "/subject/101/")
    return dict(playwright="1.0", edge="1.0", requests=1, status=200, stop="",
                fragment=fragment.replace(movie_io.MARK, "模拟页面"), title=source["title"].strip(),
                score=str(source["score"]))


@pytest.mark.parametrize("reason,status", [("http_302_verification", 302), ("http_302_login", 302),
                                           ("http_403_refused", 403), ("http_429_refused", 429),
                                           ("verification_or_login_required", 200)])
def test_restricted_response_stops_before_save_and_auth(commands, capsys, reason, status):
    browser.navigate.return_value = dict(playwright="1.0", edge="1.0", requests=1,
                                         status=status, stop=reason)
    importer.sys.argv.append("--commit")
    assert importer.main() == 1
    out = capsys.readouterr().out
    assert "STOP reason=" + reason in out and "PJ2_S3_BROWSER_VERIFIED" not in out
    assert not list(movie_io.LOCAL.iterdir())
    browser.navigate.assert_called_once_with("101")
    importer.authenticate.assert_not_called()


def test_direct_browser_id_and_site_rules(commands):
    with pytest.raises(ValueError, match="invalid_subjects"):
        browser.collect_headed("../people", print)
    browser.public_delay.assert_not_called()
    browser.public_delay.side_effect = ValueError("robots_disallow")
    assert importer.main() == 1
    browser.navigate.assert_not_called()
    browser.time.sleep.assert_not_called()


def test_live_fetch_only_is_never_database_acceptance(commands, capsys):
    browser.navigate.return_value = fake_result()
    assert importer.main() == 0
    output = capsys.readouterr().out
    assert "PJ2_S3_BROWSER_COLLECTED_ONLY" in output and "PJ2_S3_BROWSER_VERIFIED" not in output
    importer.authenticate.assert_not_called()
    browser.time.sleep.assert_called_once_with(12)
    raw = movie_io.read(movie_io.LOCAL / "raw/pw-101.json")
    batch = movie_io.read(movie_io.LOCAL / "clean/pw-101.json")
    assert raw["method"] == batch["method"] == "playwright_headed"
    assert batch["batch_key"] == "douban_movie:pw-101" and batch["counts"]["valid"] == 1


@pytest.mark.parametrize("field,changed", [("title", "完全不同的影片"), ("score", "0"),
                                            ("requests", 2), ("status", 302)])
def test_inconsistent_browser_data_cannot_commit(commands, field, changed):
    browser.navigate.return_value = fake_result() | {field: changed}
    importer.sys.argv.append("--commit")
    assert importer.main() == 1
    importer.authenticate.assert_not_called()
    assert not list(movie_io.LOCAL.iterdir())


def test_manual_html_cannot_produce_automatic_acceptance(commands, monkeypatch, capsys):
    page = movie_io.LOCAL / "101.html"
    page.write_text(fake_result()["fragment"], encoding="utf8")
    monkeypatch.setattr(importer.sys, "argv", ["import_movies", "--html", str(page), "--commit"])
    monkeypatch.setattr(importer, "authenticate", MagicMock())
    monkeypatch.setattr(importer, "run", MagicMock())
    assert importer.main() == 0
    output = capsys.readouterr().out
    assert "MANUAL_HTML_FALLBACK automatic_fetch=false" in output
    assert "PJ2_S3_BROWSER_VERIFIED" not in output
    browser.navigate.assert_not_called()
    assert len({movie_io.batch_key(["101"], k)
                for k in ("saved_html", "public_html", "playwright_headed")}) == 3


def test_database_failure_does_not_print_success(commands, monkeypatch, capsys):
    browser.navigate.return_value = fake_result()
    monkeypatch.setattr(importer, "authenticate", MagicMock())
    monkeypatch.setattr(importer, "run", MagicMock(side_effect=ValueError("readback_failed")))
    importer.sys.argv.append("--commit")
    assert importer.main() == 1
    output = capsys.readouterr().out
    assert "readback_failed" in output and "PJ2_S3_BROWSER_VERIFIED" not in output


@pytest.mark.parametrize("method,subject", [("saved_html", "101"), ("playwright_headed", "102")])
def test_cannot_substitute_another_source_for_live_visit(commands, monkeypatch, capsys, method, subject):
    raw = movie_io.local_batch([{"external_id": subject}], method)
    monkeypatch.setattr(importer, "collect_headed", MagicMock(return_value=raw))
    importer.sys.argv.append("--commit")
    assert importer.main() == 1
    assert "browser_source_mismatch" in capsys.readouterr().out
    importer.authenticate.assert_not_called()
    assert not list(movie_io.LOCAL.iterdir())
