"""Check the real installation boundary offline. No remote site, database or invented movie."""
from http.client import HTTPConnection
import json
from threading import Thread

import pytest

from scripts import top250_bridge as bridge
from scripts import top250_details as details
from scripts.movie_io import LOCAL, REPO, read
from scripts.top250_db import check_batch


@pytest.fixture
def local():
    logs = []
    run = bridge.Collection(logs.append)
    with bridge.serve(run, port=0) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()

        def request(data, **headers):
            conn = HTTPConnection(*server.server_address, timeout=5)
            try:
                conn.request("POST", "/s3/top250", json.dumps(data, ensure_ascii=False).encode(), {
                    "Content-Type": "application/json", "Origin": bridge.ORIGIN, "X-PJ2": "top250-v1",
                    **headers,
                })
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        try:
            yield request, logs
            assert run.status() == {"phase": "check", "selected_details": True, "count": 0, "committed": False}
            assert not hasattr(run, "conn")
        finally:
            server.shutdown()
            thread.join()


def test_install_scope():
    manifest = read(REPO / "extension" / "top250" / "manifest.json")
    assert manifest["manifest_version"] == 3
    assert manifest["host_permissions"] == [f"http://{bridge.HOST}:{bridge.PORT}/*"]
    assert set(manifest["permissions"]) == {"activeTab", "scripting"}
    assert manifest["optional_host_permissions"] == ["https://movie.douban.com/*"]
    assert not any(manifest.get(k) for k in ("content_scripts", "optional_permissions", "externally_connectable"))
    for name in ("top250.js", "selected.js", "detail.js"):
        script = (REPO / "extension/top250" / name).read_text(encoding="utf8")
        assert not any(k in script for k in ("fetch(", "XMLHttpRequest", "document.cookie", "innerHTML",
                                              "outerHTML", ".click(", "tabs.update", "tabs.reload", "tabs.create"))
    assert manifest["action"]["default_popup"] == "panel.html"


def test_check_mode_disallows_automatic_steps(local):
    request, logs = local
    assert request({"op": "status"}) == (200, dict(ok=True, phase="check", selected_details=True,
                                                  count=0, committed=False))
    for op, reason in (("begin", "live_disabled"), ("page", "no_active_run"), ("stop", "no_active_run")):
        assert request({"op": op}) == (422, dict(ok=False, error=reason, committed=False))
    assert len(logs) == 3 and all(msg.startswith("REJECT") for msg in logs)


def test_diagnostics_are_not_a_receiver_operation(local):
    request, logs = local
    assert request({"op": "inspect"}) == (422, dict(ok=False, error="no_active_run", committed=False))
    assert logs == ["REJECT reason=no_active_run committed=false"]


@pytest.mark.parametrize("headers", [
    {"Origin": "https://movie.douban.com"}, {"Origin": "null"}, {"Host": "localhost"},
    {"X-PJ2": ""}, {"Content-Type": "text/plain"},
])
def test_reject_other_senders(local, headers):
    request, logs = local
    assert request({"op": "status"}, **headers) == (403, {"ok": False, "error": "origin_or_request"})
    assert not logs


def test_reject_invalid_preview_before_parsing(local):
    request, logs = local
    assert request({"op": "preview", "modified_ms": False})[1]["error"] == "invalid_file_time"
    assert request({"op": "preview", "modified_ms": 1000, "html": ""})[1]["error"] == "invalid_html_size"
    assert len(logs) == 2 and all(msg.startswith("REJECT") for msg in logs)


def test_plan_and_reuse_real_detail(local, tmp_path, monkeypatch):
    if not any(details.OUT.glob("*-dom/list.clean.json")) or not all(
        (LOCAL / stage / "1292052.json").is_file() for stage in ("raw", "clean")
    ):
        pytest.skip("需要已有榜单与真实详情")
    request, logs = local
    monkeypatch.setattr(details, "OUTPUT", tmp_path / "merged")
    status, plan = request({"op": "plan"})
    assert status == 200 and len(plan["movies"]) == plan["counts"]["movies"] == 10
    saved = next(m for m in plan["movies"] if m["id"] == "1292052")
    assert saved["ready"]
    status, result = request({"op": "details", "snapshot": plan["snapshot"],
                              "pages": [{"external_id": saved["id"]}]})
    assert status == 200 and result["skipped"] == 1 and not result["accepted"]
    assert not result["committed"] and result["detail_requests"] == 0
    assert len(logs) == 1 and logs[0].startswith("PJ2_DETAIL_MERGE_OK") and saved["title"] not in logs[0]
    assert not (details.OUTPUT / "selected").exists()
    assert request({"op": "details", "snapshot": plan["snapshot"], "pages": []})[0] == 422


def test_real_preview_matches_manual_clean_file(local):
    request, logs = local
    filenames = ("1292052.html", "肖申克的救赎 (豆瓣).html")
    html = next((LOCAL / "html" / n for n in filenames if (LOCAL / "html" / n).is_file()), None)
    cleaned = LOCAL / "clean" / "1292052.json"
    if not html or not cleaned.is_file():
        pytest.skip("需要本人已保存的真实详情页及其清洗文件")
    batch = read(cleaned)
    with pytest.raises(ValueError, match="invalid_top250_batch"):
        check_batch(batch, 1)
    record, = batch["records"]
    item = record["item"]
    status, result = request({"op": "preview", "modified_ms": html.stat().st_mtime_ns // 1_000_000,
                              "html": html.read_text(encoding="utf-8-sig")})
    assert status == 200
    assert result == dict(ok=True, method="saved_html", automatic_fetch=False, committed=False,
                          subject=item["external_id"], title=item["title"], release=item["release_value"],
                          dates=len(record["release_dates"]), directors=[c["name"] for c in item["creators"]],
                          tags=item["tags"], minutes=item["details"]["runtime_min"],
                          score=item["rating"]["score"], scale_max=item["rating"]["scale_max"],
                          voters=item["rating"]["voter_count"], reviews=len(item["reviews"]),
                          summary_chars=len(item["synopsis"]))
    assert len(logs) == 1 and logs[0].startswith("PREVIEW method=saved_html automatic_fetch=false ")
    assert not any(data in logs[0] for data in (item["title"], item["synopsis"], item["reviews"][0]["body"]))
