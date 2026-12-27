"""Loopback only. Accept the ranking, selected public detail fields and manual previews."""
import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from threading import Lock

from .clean_movies import clean
from .douban_detail import extract
from .movie_io import LOCAL, PROJECT, error_code, local_batch, parse_json, require
from .top250_list import DOM, save_list
from .top250_details import plan, prepare, receive

HOST, PORT = "127.0.0.1", 8015
ORIGIN = "chrome-extension://gijgdedfeeliphecigimkaanhkbbhiml"
EVIDENCE = PROJECT / "02_实验过程与证据" / "S3" / "top250-list"
LIMIT = 5_000_000


def preview_movie(html, stamp):
    require(isinstance(html, str), "invalid_html")
    encoded = html.encode("utf8")
    require(0 < len(encoded) <= LIMIT, "invalid_html_size")
    row = extract(encoded, None, stamp)
    require(row["voters"] is not None, "missing_voter_count")
    batch = clean(local_batch([row], "saved_html"))
    if batch["issues"]:
        raise ValueError("invalid_" + batch["issues"][0]["code"])
    require(batch["counts"]["valid"] == 1, "incomplete_movie")
    return batch["records"][0]


def preview(data):
    """Only use the file explicitly chosen in the popup. This path cannot stage or commit."""
    modified = data.get("modified_ms")
    require(type(modified) is int and 0 < modified < 253402300800000, "invalid_file_time")
    stamp = datetime.fromtimestamp(modified / 1000, timezone.utc).isoformat(timespec="seconds")
    record = preview_movie(data["html"], stamp)
    movie = record["item"]
    rating = movie["rating"]
    return dict(method="saved_html", automatic_fetch=False, committed=False,
                subject=movie["external_id"], title=movie["title"], release=movie["release_value"],
                dates=len(record["release_dates"]), directors=[c["name"] for c in movie["creators"]],
                tags=movie["tags"], minutes=movie["details"]["runtime_min"], score=rating["score"],
                scale_max=rating["scale_max"], voters=rating["voter_count"], reviews=len(movie["reviews"]),
                summary_chars=len(movie["synopsis"]))


class Collection:
    """This receiver has no site client, credentials, database session or commit operation."""
    def __init__(self, log):
        self.log = log

    def status(self):
        return dict(phase="check", selected_details=True, count=0, committed=False)

    def handle(self, data):
        op = data["op"]
        if op == "status":
            return self.status()
        if op == "plan":
            return plan(prepare())
        if op == "details":
            result = receive(data["snapshot"], data["pages"])
            self.log(f"PJ2_DETAIL_MERGE_OK snapshot={result['snapshot']} "
                     f"added={len(result['accepted'])} skipped={result['skipped']} "
                     f"rejected={len(result['errors'])} ready={result['counts']['summary_and_reviews']} "
                     "detail_requests=0 database_access=false committed=false")
            return result
        if op == "preview":
            result = preview(data)
            self.log(f"PREVIEW method=saved_html automatic_fetch=false database_access=false "
                     f"subject={result['subject']} dates={result['dates']} tags={len(result['tags'])} "
                     f"reviews={result['reviews']}")
            return result
        if op == "list":
            batch = data["batch"]
            require(isinstance(batch, dict) and batch.get("method") == DOM, "not_extension_dom")
            folder, cleaned = save_list(batch)
            count = cleaned["counts"]["valid"]
            self.log(f"PJ2_TOP250_LIST_OK method={DOM} folder={folder.name} count={count} "
                     f"readback=true detail_requests=0 database_access=false committed=false")
            return dict(method=DOM, count=count, detail_requests=0, committed=False)
        require(op != "begin", "live_disabled")
        raise ValueError("no_active_run")


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def log_message(self, *args):
        pass  # Never log submitted HTML, URLs with query strings or HTTP headers.

    def reply(self, code, **data):
        buf = json.dumps(dict(ok=code == 200, **data), ensure_ascii=False).encode("utf8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(buf)))
        self.end_headers()
        self.wfile.write(buf)

    def do_POST(self):
        length = self.headers.get("Content-Length", "")
        if ("Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) != 1
                or not re.fullmatch(r"[1-9][0-9]{0,6}", length) or int(length) > 8_000_000):
            return self.reply(413, error="invalid_html_size")
        # On Windows a socket closed with an unread POST body can discard the 403 response.
        # Read the bounded body once, but never decode, log or dispatch it for rejected senders.
        try:
            payload = self.rfile.read(int(length))
        except (ConnectionError, TimeoutError):
            return
        if (self.path != "/s3/top250" or self.headers.get("Host") != f"{HOST}:{self.server.server_port}"
                or self.headers.get("Origin") != ORIGIN or self.headers.get("X-PJ2") != "top250-v1"
                or self.headers.get_content_type() != "application/json"):
            return self.reply(403, error="origin_or_request")
        if len(payload) != int(length):
            return self.reply(400, error="incomplete_body")
        run = self.server.run
        try:
            data = parse_json(payload.decode("utf8"))
            require(isinstance(data, dict), "invalid_input")
            with self.server.lock:
                result = run.handle(data)
            return self.reply(200, **result)
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError) as exc:
            reason = error_code(exc)
            run.log(f"REJECT reason={reason} committed=false")
            return self.reply(422, error=reason, committed=False)
        except OSError as exc:
            run.log(f"FAILED type={type(exc).__name__}")
            return self.reply(500, error="backend_error", committed=False)


def serve(run, port=PORT):
    server = ThreadingHTTPServer((HOST, port), Handler)
    server.run, server.lock = run, Lock()
    # Finish any local JSON writes before shutdown.
    server.daemon_threads = False
    return server


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description="本机榜单清洗、详情合并及预览。不访问豆瓣或数据库。")
    parser.parse_args()
    folder = EVIDENCE if EVIDENCE.parent.parent.exists() else LOCAL / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"top250-{datetime.now():%Y%m%d-%H%M%S-%f}.log"

    def log(message):
        print(message, flush=True)
        with path.open("a", encoding="utf8") as out:
            out.write(message + "\n")

    try:
        log("CHECK | selected_details=true external_traffic=false database_access=false commit=false")
        with serve(Collection(log)) as server:
            log(f"READY {HOST}:{PORT} phase=check | Ctrl+C 退出")
            server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        log("CLOSED")
        return 0
    except Exception as exc:
        log(f"STOP reason={error_code(exc)}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
