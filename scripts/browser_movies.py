"""S3 visible browser pilot. No stored profile, pass-through cookies or challenge handling."""
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import shutil
import subprocess
import time

import httpx

from .collect_movies import AGENT, extract, public_delay
from .movie_io import BASE, local_batch, locator, parse_json, require, subjects


def navigate(subject):
    node = shutil.which("node")
    require(node, "node_not_found")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("PG") and key not in
           ("SSLKEYLOGFILE", "PWDEBUG", "DEBUG", "NODE_DEBUG", "NODE_OPTIONS")}
    try:
        proc = subprocess.run([node, str(Path(__file__).with_name("edge_subject.cjs")), subject],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env=env)
    except subprocess.TimeoutExpired:
        raise ValueError("browser_process_timeout") from None
    if proc.returncode:
        if b"Cannot find module 'playwright'" in proc.stderr:
            raise ValueError("playwright_not_found")
        raise ValueError("browser_process_failed")
    require(0 < len(proc.stdout) <= 2_000_000, "invalid_browser_output")
    return parse_json(proc.stdout.decode("utf8"))


def collect_headed(subject, log):
    subjects([subject])
    url = locator(subject, False)
    log(f"START method=playwright_headed time={datetime.now(timezone.utc).isoformat(timespec='seconds')} "
        f"target={url} profile=isolated user_agent=browser_default project_header={AGENT}")
    with httpx.Client(headers={"User-Agent": AGENT}, timeout=15, follow_redirects=False,
                      trust_env=False) as client:
        delay = public_delay(client, [subject])
    log(f"PASS GET {BASE}/robots.txt http=200 subject_path_allowed=true delay_seconds={delay}")
    time.sleep(delay)
    result = navigate(subject)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for key in ("playwright", "edge"):
        require(re.fullmatch(r"[0-9.]{1,30}", result[key]), "invalid_version")
    require(type(result["status"]) is int and type(result["requests"]) is int, "invalid_browser_result")
    log(f"GET {url} time={now} playwright={result['playwright']} edge={result['edge']} "
        f"headed=true requests={result['requests']} http={result['status']}")
    if result["stop"]:
        code = result["stop"]
        require(re.fullmatch(r"[a-z0-9_]{1,60}", code), "unexpected_browser_result")
        log(f"STOP reason={code} automatic_retry=false accepted=0 database_access=false")
        raise ValueError(code)
    require(result["requests"] == 1 and result["status"] == 200, "unexpected_browser_navigation")
    row = extract(result["fragment"].encode("utf8"), subject, now)
    shown = " ".join(result["title"].split())
    name = " ".join((row["title"] or "").split())
    require(shown and name and (shown in name or name in shown), "visible_title_mismatch")
    if result["score"]:
        require(str(row["score"]).strip() == result["score"], "visible_rating_mismatch")
    log(f"PASS page_extracted=true id={subject} visible_title_matched=true reviews={len(row['reviews'])}")
    return local_batch([row], "playwright_headed")
