"""S3 local files and source labels. Real samples stay outside the repository."""
import hashlib
import json
from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[1]
PROJECT = REPO.parents[1]
ARCHIVE = PROJECT / "03_原始数据与历史备份"
if not ARCHIVE.is_dir():  # A standalone clone has no course folders.
    ARCHIVE = REPO.parent / f"{REPO.name}-local"
RAW = ARCHIVE / "S3" / "movies.synthetic.raw.json"
SAMPLE = REPO / "tests" / "fixtures" / "movies.synthetic.json"
SYNTHETIC = "pj2_synthetic_movie"
REAL = "douban_movie"
MARK = "【合成】"
FIXTURE_POLICY = "PJ2:S3:synthetic-only:v1"
BASE = "https://movie.douban.com"
LOCAL = ARCHIVE / "S3" / "douban-local"
LOCAL_POLICY = "PJ2:personal-local-course:no-redistribution"
TOP250 = "top250_extension"
METHOD_PREFIX = {"playwright_headed": "pw-", "saved_html": "saved-", "public_html": "httpx-",
                 TOP250: "top250-"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parse_json(text, *, strict=True):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate_json_key")
        return result

    def invalid(_):
        raise ValueError("non_finite_number")

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid, strict=strict)


def read(path):
    return parse_json(path.read_text(encoding="utf-8-sig"))


def local_only(path):
    require(not str(path).startswith(("\\\\", "//")), "local_disk_required")
    require(not path.resolve().is_relative_to(REPO), "private_file_inside_repo")
    return path


def write_new(path, data):
    payload = encoded(data)
    if path.exists():
        require(path.read_bytes() == payload, "output_exists_use_a_new_path")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as out:
        out.write(payload)


def review_ok(body):
    return bool(body) and not re.search(
        r"[@＠]|https?://|www\.|(?:\d[\s-]?){7}|微信|手机号|电话|QQ号|/people/", body, re.I)


def subjects(ids):
    require(isinstance(ids, (list, tuple)) and 1 <= len(ids) <= 10 and all(
        isinstance(i, str) and re.fullmatch(r"[1-9][0-9]{0,11}", i) for i in ids
    ) and len(set(ids)) == len(ids), "invalid_subjects")
    return sorted(ids)


def locator(subject, synthetic):
    return f"synthetic://pj2/movie/{subject}" if synthetic else f"{BASE}/subject/{subject}/"


def batch_key(ids, method):
    return REAL + ":" + METHOD_PREFIX[method] + "-".join(ids)


def local_batch(records, method):
    ids = subjects([row["external_id"] for row in records])
    return {"source": REAL, "synthetic": False, "policy_ref": LOCAL_POLICY,
            "batch_key": batch_key(ids, method), "method": method,
            "records": sorted(records, key=lambda row: row["external_id"])}


def private_path(batch, stage):
    ids = subjects([row.get("item", row)["external_id"] for row in batch["records"]])
    # Keep the original manual filenames, with distinct paths for live acquisitions.
    prefix = "" if batch["method"] == "saved_html" else METHOD_PREFIX[batch["method"]]
    filename = prefix + "-".join(ids) + ".json"
    return local_only(LOCAL / stage / filename)


def check_source(raw):
    require(isinstance(raw, dict) and isinstance(raw.get("records"), list) and raw["records"],
            "empty_input")
    synthetic = raw.get("synthetic")
    require(type(synthetic) is bool and raw.get("source") == (SYNTHETIC if synthetic else REAL)
            and raw.get("policy_ref") == (FIXTURE_POLICY if synthetic else LOCAL_POLICY), "source_mismatch")
    if synthetic:
        require(raw.get("batch_key") == SYNTHETIC + ":v1", "invalid_batch_key")
    else:
        require(raw.get("method") in METHOD_PREFIX, "unknown_input_method")
        ids = subjects([r["external_id"] for r in raw["records"]])
        require(raw.get("batch_key") == batch_key(ids, raw["method"]), "invalid_batch_key")


def error_code(exc):
    """Limit terminal reports to codes, never remote query parameters or page text."""
    reason = str(exc)
    if isinstance(exc, ValueError) and re.fullmatch(r"[a-z][a-z0-9_]{0,90}", reason):
        return reason
    return type(exc).__name__
