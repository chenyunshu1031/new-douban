"""S3 public subject pages and saved HTML. No accounts or browser sessions."""
import argparse
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import time
from urllib.robotparser import RobotFileParser

import httpx

from .douban_detail import extract
from .movie_io import (
    BASE, FIXTURE_POLICY, MARK, RAW, REPO, SYNTHETIC, error_code, local_batch,
    local_only, locator, private_path, read, require, subjects, write_new,
)

AGENT = "PJ2MovieCourse/1.0"


def fixture_page(m):
    subject = m["id"]
    node = {
        "@type": "Movie", "name": MARK + m["title"].strip(), "url": locator(subject, True),
        "datePublished": m["release"], "description": MARK + m["summary"],
        "director": [{"name": name} for name in m["directors"]], "genre": m["tags"],
        "duration": f"PT{m['minutes']}M",
        "aggregateRating": {"ratingValue": m["score"], "ratingCount": m["voters"],
                            "worstRating": "2", "bestRating": "10"},
    }
    html = '<script type="application/ld+json">' + json.dumps(node, ensure_ascii=False) + "</script>"
    for pos, body in enumerate(m["comments"], 1):
        html += (f'<div class="comment-item" data-cid="{subject}{pos}"><div>'
                 f'<span class="short">{MARK}{escape(body)}</span></div></div>')
    return html.encode()


def synthetic_batch():
    fixture = read(REPO / "tests/fixtures/synthetic_movies.json")
    require(fixture["synthetic"] is True, "fixture_missing_label")
    movies = fixture["movies"]
    first = movies[0]
    # One exact duplicate, four malformed rows, and two conflicting copies of the same key.
    pages = movies + [first, dict(first, id="201", directors=[]), dict(first, id="202", score="11"),
                      dict(first, id="203", release="2025-02-29"), dict(first, id="204", comments=[]),
                      dict(first, id="205"), dict(first, id="205", score="5.2")]
    return {"source": SYNTHETIC, "synthetic": True, "policy_ref": FIXTURE_POLICY,
            "batch_key": SYNTHETIC + ":v1",
            "records": [extract(fixture_page(m), m["id"], "2026-12-26T00:00:00Z", True)
                        for m in pages]}


def fetch(client, url, mime):
    client.cookies.clear()
    with client.stream("GET", url, follow_redirects=False) as response:
        if response.status_code != 200:
            code = f"http_{response.status_code}"
            if response.is_redirect:
                location = response.headers.get("location", "").lower()
                if "sec.douban" in location or "captcha" in location:
                    code += "_verification"
                elif "login" in location or "accounts.douban" in location:
                    code += "_login"
                else:
                    code += "_redirect"
            raise ValueError(code)
        require(response.headers.get("content-type", "").split(";")[0].strip().lower() == mime,
                "unexpected_content_type")
        data = bytearray()
        for part in response.iter_bytes(chunk_size=65536):
            data.extend(part)
            require(len(data) <= 2_000_000, "oversize_response")
    return bytes(data)


def public_rules(client):
    robot = RobotFileParser()
    rules = fetch(client, BASE + "/robots.txt", "text/plain")
    lines = rules.decode("utf-8-sig").splitlines()
    require(any(re.match(r"(?i)^\s*user-agent\s*:\s*\S+", s) for s in lines)
            and any(re.match(r"(?i)^\s*(?:allow|disallow)\s*:", s) for s in lines),
            "unreadable_robots")
    robot.parse(lines)
    delay = max(12, robot.crawl_delay(AGENT) or 0)
    rate = robot.request_rate(AGENT)
    if rate:
        delay = max(delay, rate.seconds / max(1, rate.requests))
    return robot, delay


def public_delay(client, ids):
    robot, delay = public_rules(client)
    require(all(robot.can_fetch(AGENT, locator(i, False)) for i in ids), "robots_disallow")
    return delay


def collect_public(ids):
    ids = subjects(ids)
    with httpx.Client(headers={"User-Agent": AGENT}, timeout=15, follow_redirects=False,
                      trust_env=False) as client:
        delay = public_delay(client, ids)
        rows = []
        for subject in ids:
            time.sleep(delay)
            print(f"GET {locator(subject, False)}", flush=True)
            page = fetch(client, locator(subject, False), "text/html")
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            rows.append(extract(page, subject, now))
            print(f"PASS method=public_html id={subject} http=200 observed_at={now} "
                  f"reviews={len(rows[-1]['reviews'])}", flush=True)
    return local_batch(rows, "public_html")


def saved_pages(paths):
    require(1 <= len(paths) <= 10, "expected_1_to_10_html_files")
    rows = []
    for file in paths:
        path = local_only(file)
        require(path.suffix.lower() in (".htm", ".html") and path.is_file(), "expected_html_file")
        info = path.stat()
        require(0 < info.st_size <= 5_000_000, "invalid_html_size")
        # Use the saved file's modification time, never pretend it was fetched now.
        stamp = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(timespec="seconds")
        expected = path.stem if path.stem.isdecimal() else None
        rows.append(extract(path.read_bytes(), expected, stamp))
    return local_batch(rows, "saved_html")


def main():
    cli = argparse.ArgumentParser(description="默认只生成合成测试输入。真实摘录保存在仓库外。")
    sources = cli.add_mutually_exclusive_group()
    sources.add_argument("--subjects", nargs="+", help="公开电影条目编号，串行低频，不跟随跳转")
    sources.add_argument("--html", nargs="+", type=Path, help="已取得的本地公开电影 HTML，不联网")
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    try:
        if args.output:
            local_only(args.output)
        if args.subjects:
            data = collect_public(args.subjects)
        elif args.html:
            data = saved_pages(args.html)
        else:
            data = synthetic_batch()
        path = args.output or (RAW if data["synthetic"] else private_path(data, "raw"))
        write_new(path, data)
    except (OSError, ValueError, TypeError, KeyError, httpx.HTTPError) as exc:
        cli.exit(1, f"停止采集 {error_code(exc)}。遇到限制不重试、不跳转。\n")
    print(f"source={data['source']} synthetic={data['synthetic']} rows={len(data['records'])} file={path}")


if __name__ == "__main__":
    main()
