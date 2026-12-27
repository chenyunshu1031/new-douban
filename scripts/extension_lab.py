"""Serve the S3 extension lab on loopback. Only synthetic transactions, always rolled back."""
import argparse
from contextlib import nullcontext
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
from pathlib import Path
from threading import Lock, Thread

import psycopg

from .clean_movies import clean
from .extension_input import BASE_PATH, HOST, METHOD, ORIGIN, PORT, START, TEMPLATES, detail, movies
from .import_movies import authenticate
from .movie_db import guard
from .movie_io import ARCHIVE, PROJECT, REPO, error_code, local_only, parse_json, require, write_new
from .verify_movies import verify_local

EVIDENCE = PROJECT / "02_实验过程与证据" / "S3" / "extension-local"
EXPORTS = ARCHIVE / "S3" / "extension-local"


def save_export(raw, folder, conn, log):
    require(isinstance(raw, dict) and raw.get("method") == METHOD, "wrong_extension_source")
    batch = clean(raw)
    require(batch["synthetic"] is True and batch.get("method") == METHOD, "wrong_extension_source")
    raw_file = local_only(folder / "movies.extension.synthetic.raw.json")
    clean_file = local_only(folder / "movies.extension.synthetic.clean.json")
    comments = sum(len(r["item"]["reviews"]) for r in batch["records"])
    log(f"PASS method={METHOD} synthetic=true input={len(raw['records'])} "
        f"valid={batch['counts']['valid']} reviews={comments} rejected=0")
    if conn is not None:
        verify_local(conn, batch, log)
    write_new(raw_file, raw)
    write_new(clean_file, batch)
    log(f"PASS saved={folder.name} files=2 database_rollback={conn is not None} real_movies=0")
    return {"ok": True, "movies": len(batch["records"]), "reviews": comments,
            "rollback": conn is not None, "folder": folder.name}


class LabHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # No request headers or arbitrary URLs in evidence.

    def reply(self, status, body=b"", kind="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; connect-src 'self'; frame-src 'self' about:; "
                         "style-src 'unsafe-inline'; img-src data:; base-uri 'none'; "
                         "frame-ancestors 'self'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != f"{HOST}:{PORT}":
            return self.reply(403)
        if self.path == BASE_PATH:
            content = TEMPLATES.get_template("index.html").render(
                movies=movies().values(), db=self.server.conn is not None)
            return self.reply(200, content.encode("utf8"), "text/html")
        if self.path in self.server.details:
            subject = self.server.details[self.path]
            self.server.log(f"GET subject={subject} synthetic=true")
            return self.reply(200, detail(subject), "text/html")
        self.reply(404)

    def do_POST(self):
        if (self.headers.get("Host") != f"{HOST}:{PORT}" or self.headers.get("Origin") != ORIGIN
                or self.path != BASE_PATH + "result" or self.headers.get("X-PJ2-Lab") != METHOD
                or self.headers.get_content_type() != "application/json"):
            return self.reply(403)
        size = self.headers.get("Content-Length", "")
        if not size.isascii() or not size.isdigit() or len(size) > 6 or not 1 <= int(size) <= 100000:
            return self.reply(413)
        if not self.server.lock.acquire(blocking=False):
            return self.reply(409)
        try:
            if self.server.finished:
                return self.reply(409)
            body = parse_json(self.rfile.read(int(size)).decode("utf8"))
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            summary = save_export(body, self.server.out / stamp, self.server.conn, self.server.log)
            self.server.finished = self.server.once
            self.reply(200, json.dumps(summary).encode(), "application/json")
            if self.server.once:
                Thread(target=self.server.shutdown, daemon=True).start()
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            self.server.log("REJECT " + error_code(exc))
            self.reply(422)
        except (OSError, psycopg.Error) as exc:
            self.server.log(f"FAILED {type(exc).__name__} state={getattr(exc, 'sqlstate', None)}")
            self.reply(500)
        finally:
            self.server.lock.release()


def make_server(conn=None, log=print, *, once=False, out=EXPORTS):
    server = ThreadingHTTPServer(("127.0.0.1", PORT), LabHandler)
    server.details = {BASE_PATH + f"subject/{key}/": key for key in movies()}
    server.conn, server.log, server.once, server.out = conn, log, once, out
    server.lock, server.finished = Lock(), False
    return server


def browser_run(server, automated, log):
    """Run our unpacked extension in disposable Edge, with no personal browser profile."""
    node = shutil.which("node")
    require(node, "node_not_found")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG") and
           k not in ("SSLKEYLOGFILE", "NODE_DEBUG", "NODE_OPTIONS", "DEBUG", "PWDEBUG")}
    args = [node, str(REPO / "tests" / "extension_flow.cjs"), "--test" if automated else "--demo"]
    if server.conn is not None:
        args.append("--db")
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    thread.start()
    try:
        with subprocess.Popen(args, env=env, cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf8", errors="replace") as client:
            for line in client.stdout:
                log(line.rstrip())
            require(client.wait() == 0, "browser_test_failed")
        require(server.finished, "no_complete_export")
    finally:
        server.shutdown()
        thread.join()


def main():
    parser = argparse.ArgumentParser(description="本机扩展测试页，仅接受 10 部合成电影")
    parser.add_argument("--verify-db", action="store_true", help="认证一次，核对测试库并自动回滚后退出")
    parser.add_argument("--once", action="store_true", help="生成一份 JSON 后关闭服务")
    client = parser.add_mutually_exclusive_group()
    client.add_argument("--browser", action="store_true", help="在临时 Edge 测试配置中加载本地扩展，手动点击一次")
    client.add_argument("--self-test", action="store_true", help="在独立 Edge 测试配置中自动验证一次点击采集")
    args = parser.parse_args()
    folder = EVIDENCE if EVIDENCE.parent.parent.exists() else EXPORTS / "logs"
    folder.mkdir(exist_ok=True, parents=True)
    evidence = folder / f"extension-{datetime.now():%Y%m%d-%H%M%S-%f}.log"

    def log(line):
        print(line, flush=True)
        with evidence.open("a", encoding="utf-8") as out:
            out.write(line + "\n")

    log(f"PJ2 S3 EXTENSION | local synthetic only | verify_db={args.verify_db} commit=False")
    try:
        with make_server(log=log, once=args.once or args.verify_db or args.browser or args.self_test) as server:
            with (authenticate() if args.verify_db else nullcontext()) as conn:
                if conn is not None:
                    with conn.transaction():
                        conn.execute("SET TRANSACTION READ ONLY")
                        guard(conn)
                    log("PASS database=new_douban_test PostgreSQL=14.24 marker=verified")
                server.conn = conn
                log("READY " + START)
                if args.browser or args.self_test:
                    browser_run(server, args.self_test, log)
                else:
                    server.serve_forever(poll_interval=0.2)
        log("PJ2_S3_EXTENSION_LOCAL_OK")
        return 0
    except (KeyboardInterrupt, EOFError):
        log("STOPPED")
        return 2
    except Exception as exc:
        log(f"FAILED {error_code(exc)} errno={getattr(exc, 'errno', None)} "
            f"state={getattr(exc, 'sqlstate', None)}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
