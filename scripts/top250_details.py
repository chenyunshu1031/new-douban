"""Merge public detail fields with one verified Top250 snapshot. No site or database client."""
import argparse
from datetime import datetime
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .clean_movies import clean, number, release, runtime_minutes, text
from .douban_detail import excerpt, release_info, vote_count
from .movie_io import (LOCAL, MARK, REAL, encoded, error_code, local_only, locator, read,
                       require, review_ok, subjects, write_new)
from .top250_list import DOM, MISSING, OUT, clean_list

SELECTED = "selected_detail_dom"
MERGED = "top250_merged"
OUTPUT = LOCAL / "top250-merged"
FILENAME = "movies.merged.json"
KEYS = {"external_id", "locator", "declared_id", "observed_at", "title", "year", "directors",
        "cast_names", "genres", "member_tags", "release_dates", "published", "duration", "synopsis",
        "reviews", "score", "voters", "structured_voters", "minimum", "maximum"}


def unique_strings(values, limit, code):
    require(isinstance(values, list) and len(values) <= 100, code)
    return list(dict.fromkeys(text(s, limit, code) for s in values))


def check_identity(board, key, title, year):
    require(key == board["external_id"], "subject_mismatch")
    # ID is the join key. The displayed title/year guard against stale or mislabelled pages.
    require(board["title"] in title and not title.startswith(MARK), "title_mismatch")
    require(not year or str(board["release_year"]) == year, "year_mismatch")


def clean_reviews(values):
    require(isinstance(values, list) and len(values) <= 10, "reviews")
    used, bodies, rows = set(), set(), []
    for review in values:
        require(isinstance(review, dict) and set(review) == {"comment_key", "body"}, "review_fields")
        cid = review["comment_key"]
        require(isinstance(cid, str) and re.fullmatch(r"\d{1,20}", cid, re.ASCII), "comment_key")
        body = text(review["body"], 4000, "review_body")
        if not review_ok(body) or body.startswith(MARK):
            continue
        body = excerpt(body, 60)
        if cid not in used and body not in bodies and len(rows) < 2:
            rows.append({"comment_key": cid, "body": body})
            used.add(cid)
            bodies.add(body)
    # Match clean_movies.movie: choose the first two safe excerpts, then order by comment key.
    return sorted(rows, key=lambda r: r["comment_key"])


def detail_from_page(page, board):
    """Accept only the extension's public-field projection, never a whole DOM or an author profile."""
    require(isinstance(page, dict) and set(page) == KEYS, "unexpected_fields")
    key = page["external_id"]
    subjects([key])
    require(page["declared_id"] == key and page["locator"] == locator(key, False), "subject_mismatch")
    stamp = page["observed_at"]
    require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", stamp),
            "observation_time")
    datetime.fromisoformat(stamp)
    title = text(page["title"], 320, "title")
    year = page["year"]
    require(year is None or isinstance(year, str) and re.fullmatch("[1-9][0-9]{3}", year), "title_year")
    check_identity(board, key, title, year)
    summary = page["synopsis"]
    if summary is not None:
        summary = excerpt(text(summary, 20000, "synopsis"), 160)
        require(not summary.startswith(MARK), "synthetic_label")
    reviews = clean_reviews(page["reviews"])
    require(summary or reviews, "no_summary_or_reviews")
    visible = unique_strings(page["release_dates"], 160, "release_dates")
    published = unique_strings(page["published"], 160, "published")
    primary = events = basis = None
    if visible or published:
        primary, events, basis = release_info(visible, published, year)
        for event in events:
            release(event["date"])
    score = page["score"]
    rating = None
    voters, embedded = vote_count(page["voters"]), vote_count(page["structured_voters"])
    for n in (voters, embedded):
        require(n is None or 0 <= n <= 2**63 - 1, "voters")
    if score is not None:
        score = number(score)
        low, high = (number(page[k]) if page[k] is not None else None for k in ("minimum", "maximum"))
        require(0 <= score <= 10 and (low is None or low <= score) and (high is None or score <= high)
                and (low is None or high is None or low < high), "rating_bounds")
        rating = {"score": format(score, "f"), "scale_min": str(low) if low is not None else None,
                  "scale_max": str(high) if high is not None else None,
                  "voter_count": voters if voters is not None else embedded}
    return dict(external_id=key, locator=page["locator"], observed_at=stamp, method=SELECTED,
                title=title, directors=unique_strings(page["directors"], 160, "director"),
                cast_names=unique_strings(page["cast_names"], 160, "cast_name"),
                genres=unique_strings(page["genres"], 80, "genre"),
                member_tags=unique_strings(page["member_tags"], 80, "member_tag"),
                synopsis=summary, reviews=reviews, release_dates=events, release_value=primary,
                release_source=basis, runtime_min=runtime_minutes(page["duration"]), rating=rating,
                voter_source="v:votes" if voters is not None else
                ("aggregateRating.ratingCount" if embedded is not None else None),
                structured_voters=embedded if voters is not None and embedded != voters else None)


def saved_detail(board):
    """Re-use the already checked pair. Never reinterpret a list or a raw HTML file as a live visit."""
    key = board["external_id"]
    raw, result = (LOCAL / stage / (key + ".json") for stage in ("raw", "clean"))
    if not raw.is_file() or not result.is_file():
        return None
    batch = read(result)
    require(batch == clean(read(raw)) and batch["method"] == "saved_html" and not batch["synthetic"]
            and not batch["issues"] and len(batch["records"]) == 1, "saved_detail_mismatch")
    record = batch["records"][0]
    item = record["item"]
    check_identity(board, item["external_id"], item["title"], record.get("title_year"))
    require(item["locator"] == board["locator"], "saved_locator")
    return dict(external_id=key, locator=item["locator"], observed_at=record["observed_at"],
                method="saved_html", title=item["title"], directors=[c["name"] for c in item["creators"]],
                cast_names=[], genres=record.get("genres", []), member_tags=record.get("member_tags", []),
                synopsis=item["synopsis"], reviews=clean_reviews(item["reviews"]),
                release_dates=record.get("release_dates"), release_value=item["release_value"],
                release_source=record.get("release_source"), runtime_min=item["details"]["runtime_min"],
                rating=item["rating"], voter_source=record.get("voter_source"),
                structured_voters=record.get("structured_voters"))


def load_board():
    # Pin the first prepared list even if a later click creates a different ranking.
    result = local_only(OUTPUT / FILENAME)
    if result.exists():
        prior = read(result)
        require(prior.get("method") == MERGED and prior.get("synthetic") is False, "unknown_output")
        folder = prior["list_snapshot"]
    else:
        folders = sorted(p.name for p in OUT.glob("*-dom") if (p / "list.clean.json").is_file())
        require(folders, "no_saved_ranking")
        folder = folders[-1]
    require(isinstance(folder, str) and re.fullmatch(r"[0-9]{8}T[0-9]{9}Z-dom", folder), "invalid_snapshot")
    listing = local_only(OUT / folder)
    board = read(listing / "list.clean.json")
    require(board["method"] == DOM and board == clean_list(read(listing / "list.raw.json")),
            "ranking_mismatch")
    return folder, board


def complete(row):
    return bool(row["synopsis"] and row["reviews"])


def add_detail(row, detail):
    """Fill missing fields, keeping list fields and independent rating observations intact."""
    if complete(row):
        return False
    fields = []
    for name in ("synopsis", "reviews", "runtime_min", "member_tags", "release_dates"):
        if not row[name] and detail[name]:
            row[name] = detail[name]
            fields.append(name)
    item = row["detail"]
    for name in ("title", "directors", "cast_names", "genres", "release_value", "release_source",
                 "rating", "voter_source", "structured_voters"):
        if not item.get(name) and detail[name] is not None and detail[name] != []:
            item[name] = detail[name]
            fields.append(name)
    row["tags"] = list(dict.fromkeys(row["genres"] + item.get("genres", []) + (row["member_tags"] or [])))
    item["sources"].append(dict(method=detail["method"], locator=detail["locator"],
                                observed_at=detail["observed_at"], fields=fields))
    return True


def build():
    snapshot, listing = load_board()
    rows = []
    for original in listing["records"]:
        key = original["external_id"]
        row = dict(original, tags=list(original["genres"]), detail={"sources": []})
        saved = saved_detail(original)
        if saved:
            add_detail(row, saved)
        for path in sorted((OUTPUT / "selected" / key).glob("*.json")):
            entry = read(local_only(path))
            require(entry["method"] == SELECTED and entry["external_id"] == key
                    and entry["locator"] == original["locator"], "wrong_detail_source")
            check_identity(original, entry["external_id"], entry["title"], None)
            require(path.stem == re.sub("[-:.]", "", entry["observed_at"])
                    and entry["reviews"] == clean_reviews(entry["reviews"]), "wrong_detail_source")
            add_detail(row, entry)
        row["missing_fields"] = [f for f in MISSING if not row[f]]
        rows.append(row)
    counts = {"movies": len(rows), "with_detail": sum(bool(r["detail"]["sources"]) for r in rows),
              "with_synopsis": sum(bool(r["synopsis"]) for r in rows),
              "with_reviews": sum(bool(r["reviews"]) for r in rows),
              "reviews": sum(len(r["reviews"] or []) for r in rows),
              "summary_and_reviews": sum(complete(r) for r in rows)}
    return dict(method=MERGED, source=REAL, synthetic=False, scope="local_course", import_ready=False,
                list_snapshot=snapshot, list_method=listing["method"], list_url=listing["list_url"],
                list_observed_at=listing["observed_at"],
                detail_requests=0, counts=counts, records=rows)


def prepare(*, verify=False):
    data = build()
    target = local_only(OUTPUT / FILENAME)
    if verify:
        require(target.is_file() and read(target) == data, "merged_readback_mismatch")
    elif not target.is_file() or read(target) != data:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("wb", dir=OUTPUT, suffix=".tmp", delete=False) as f:
            f.write(encoded(data))
        Path(f.name).replace(target)
        require(read(target) == data, "merged_readback_mismatch")
    return data


def plan(batch):
    return dict(snapshot=batch["list_snapshot"], counts=batch["counts"],
                movies=[dict(id=r["external_id"], title=r["title"], ready=complete(r))
                        for r in batch["records"]], detail_requests=0, committed=False)


def receive(snapshot, pages):
    require(isinstance(pages, list) and 1 <= len(pages) <= 10, "invalid_page_count")
    original = build()
    require(snapshot == original["list_snapshot"], "wrong_ranking")
    by_id = {r["external_id"]: r for r in original["records"]}
    accepted, errors, skipped = [], [], 0
    for page in pages:
        key = page.get("external_id") if isinstance(page, dict) else None
        if not isinstance(key, str) or key not in by_id:
            errors.append({"error": "outside_ranking"})
            continue
        row = by_id[key]
        if key in accepted or complete(row):
            skipped += 1
            continue
        try:
            detail = detail_from_page(page, row)
        except (ValueError, AttributeError, TypeError, KeyError, OverflowError) as exc:
            errors.append(dict(id=key, error=error_code(exc)))
            continue
        if row["detail"]["sources"] and not any(detail[f] and not row[f] for f in ("synopsis", "reviews")):
            skipped += 1
            continue
        filename = re.sub("[-:.]", "", detail["observed_at"]) + ".json"
        write_new(local_only(OUTPUT / "selected" / key / filename), detail)
        accepted.append(key)
    result = prepare()
    return dict(**plan(result), accepted=accepted, errors=errors, skipped=skipped)


def main():
    cli = argparse.ArgumentParser(description="按豆瓣电影条目号合并本机榜单与详情，不请求网页或连接数据库。")
    cli.add_argument("--verify", action="store_true", help="只读重算并核对已合并文件")
    args = cli.parse_args()
    try:
        data = prepare(verify=args.verify)
        print("PASS snapshot=" + data["list_snapshot"], data["counts"])
        print("pending=" + ",".join(r["external_id"] for r in data["records"] if not complete(r)))
        print("PJ2_DETAIL_MERGE_OK detail_requests=0 database_access=false committed=false")
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as exc:
        cli.exit(1, "STOP " + error_code(exc) + "\n")


if __name__ == "__main__":
    main()
