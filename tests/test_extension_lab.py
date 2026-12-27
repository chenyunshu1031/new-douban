"""Local S3 extension hand-off. No live browser, socket or database required by pytest."""
from email.message import Message
from io import BytesIO
import json
from threading import Lock
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from scripts import extension_lab as lab
from scripts import import_movies as importer
from scripts import verify_movies as verification
from scripts.clean_movies import clean
from scripts.collect_movies import extract, fixture_page
from scripts.extension_input import BASE_PATH, METHOD, ORIGIN, START, detail, movies
from scripts.movie_io import FIXTURE_POLICY, REPO, SYNTHETIC, digest, encoded, read


@pytest.fixture
def export():
    rows = []
    for key, movie in movies().items():
        row = extract(fixture_page(movie), key, "2026-12-26T12:30:00.000Z", True)
        rows.append(dict(row, page_url=START + f"subject/{key}/", page_sha256=digest(detail(key))))
    return dict(source=SYNTHETIC, method=METHOD, policy_ref=FIXTURE_POLICY, synthetic=True,
                seed_url=START, batch_key=SYNTHETIC + ":v1", records=rows)


def test_exact_target_and_no_extension_api_permissions():
    manifest = read(REPO / "extension/manifest.json")
    assert manifest["manifest_version"] == 3
    assert not any(manifest.get(k) for k in ("permissions", "host_permissions",
                                             "optional_permissions", "optional_host_permissions"))
    script, = manifest["content_scripts"]
    assert script["matches"] == ["http://localhost/pj2-s3/"]
    assert script["include_globs"] == [START] and script["all_frames"] is False
    assert b"DO_NOT_EXPORT_USER" in detail("101")


def test_extension_compatible_with_importer_and_preserves_same_title(export, tmp_path, monkeypatch):
    result = lab.save_export(export, tmp_path, None, lambda _: None)
    assert result == dict(ok=True, movies=10, reviews=14, rollback=False, folder=tmp_path.name)
    raw, cleaned = tmp_path / "movies.extension.synthetic.raw.json", tmp_path / "movies.extension.synthetic.clean.json"
    assert read(raw) == export
    batch = importer.checked_batch(raw, cleaned)
    assert batch == clean(export) == read(cleaned)
    assert batch["method"] == METHOD and batch["synthetic"] is True
    assert batch["counts"] == dict(input=10, valid=10, rejected=0, duplicates=0)
    rows = [r["item"] for r in batch["records"]]
    assert rows[1]["title"] == rows[2]["title"] and rows[1]["external_id"] != rows[2]["external_id"]
    assert rows[0]["tags"] == ["科幻", "剧情"] and rows[2]["rating"]["voter_count"] is None
    assert "DO_NOT_EXPORT_USER" not in json.dumps(export)
    with pytest.raises(ValueError, match="cannot_commit_synthetic"):
        importer.checked_batch(raw, cleaned, commit=True)
    verify = Mock()
    monkeypatch.setattr(importer, "verify_local", verify)
    conn = object()
    importer.run(conn, batch, SimpleNamespace(commit=False, test_local=False), print)
    verify.assert_called_once_with(conn, batch, print)
    cleaned.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="clean_file_mismatch"):
        importer.checked_batch(raw, cleaned)


@pytest.mark.parametrize("change", [
    lambda raw: raw.update(synthetic=False),
    lambda raw: raw.update(method="saved_html"),
    lambda raw: raw.update(seed_url="https://example.invalid/"),
    lambda raw: raw.update(unexpected="extra"),
    lambda raw: raw["records"].pop(),
    lambda raw: raw["records"].reverse(),
    lambda raw: raw["records"][1].update(external_id="101"),
    lambda raw: raw["records"][2].update(page_url=START + "subject/103/?extra"),
    lambda raw: raw["records"][3].update(observed_at="invalid"),
    lambda raw: raw["records"][4].update(score="11"),
    lambda raw: raw["records"][5]["reviews"][0].update(author="DO_NOT_EXPORT_USER"),
])
def test_malformed_or_overbroad_export_never_reaches_db_or_disk(export, change, tmp_path, monkeypatch):
    change(export)
    verify = Mock()
    monkeypatch.setattr(lab, "verify_local", verify)
    with pytest.raises(ValueError):
        lab.save_export(export, tmp_path, object(), print)
    verify.assert_not_called()
    assert not list(tmp_path.iterdir())


def post_handler(tmp_path, body):
    handler = lab.LabHandler.__new__(lab.LabHandler)
    handler.path = BASE_PATH + "result"
    handler.server = SimpleNamespace(once=False, finished=False, out=tmp_path, conn=None, lock=Lock(), log=Mock())
    handler.reply = Mock()
    handler.headers = Message()
    handler.headers["Host"] = "localhost:8013"
    handler.headers["Origin"] = ORIGIN
    handler.headers["Content-Type"] = "application/json"
    handler.headers["X-PJ2-Lab"] = METHOD
    handler.headers["Content-Length"] = str(len(body))
    handler.rfile = BytesIO(body)
    return handler


@pytest.mark.parametrize("key,value,code", [
    ("Host", "example.invalid", 403), ("Origin", "http://localhost:8014", 403),
    ("X-PJ2-Lab", "wrong", 403), ("Content-Type", "text/plain", 403),
    ("Content-Length", "100001", 413),
])
def test_receiver_refuses_unexpected_requests(tmp_path, key, value, code):
    request = post_handler(tmp_path, b"{}")
    request.headers.replace_header(key, value)
    request.do_POST()
    request.reply.assert_called_once_with(code)
    assert request.rfile.tell() == 0 and not list(tmp_path.iterdir())


def test_receiver_rejects_duplicate_keys_and_releases_lock(tmp_path, export):
    request = post_handler(tmp_path, b'{"id":1,"id":2}')
    request.do_POST()
    request.reply.assert_called_once_with(422)
    assert not request.server.lock.locked() and not list(tmp_path.iterdir())
    valid = post_handler(tmp_path, encoded(export))
    valid.do_POST()
    code, data, _ = valid.reply.call_args.args
    assert code == 200 and json.loads(data)["movies"] == 10
    assert len(list(tmp_path.rglob("*.json"))) == 2
    valid.server.finished = True
    valid.do_POST()
    assert valid.reply.call_args.args == (409,) and not valid.server.lock.locked()


def test_verification_error_does_not_report_success(export, tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "verify_local", Mock(side_effect=ValueError("rollback_check_failed")))
    with pytest.raises(ValueError, match="rollback_check_failed"):
        lab.save_export(export, tmp_path, object(), print)
    assert not list(tmp_path.iterdir())


def test_extension_stages_one_then_nine_inside_forced_rollback(export, tmp_path, monkeypatch):
    """Check the real transaction controller with a test double, not a live PG connection."""
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(verification, "guard", Mock())
    monkeypatch.setattr(verification, "role", Mock())
    seen, calls = set(), []

    def stage(connection, part):
        assert connection is conn and part["synthetic"] is True and part["method"] == METHOD
        items = [r["item"] for r in part["records"]]
        keys = [item["external_id"] for item in items]
        new = not seen.intersection(keys)
        seen.update(keys)
        calls.append((keys, new))
        return {key: (int(key), int(key)) for key in keys}, 1, sum(len(i["reviews"]) for i in items), 0, new

    monkeypatch.setattr(verification, "stage_local", stage)
    assert lab.save_export(export, tmp_path, conn, print)["rollback"] is True
    first, rest = list(movies())[:1], list(movies())[1:]
    assert calls == [(first, True), (first, False), (rest, True), (rest, False)]
    assert conn.transaction.call_args_list == [call(force_rollback=True), call()]
    conn.execute.assert_any_call("SET TRANSACTION READ ONLY")
    assert verification.guard.call_count == 2
    conn.commit.assert_not_called()
