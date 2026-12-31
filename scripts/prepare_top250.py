"""Build the portable course sample from verified local observations, without network or SQL."""
import argparse
from datetime import datetime
from pathlib import Path
import re

from .clean_movies import movie, number, text
from .movie_io import (LOCAL_POLICY, MARK, PROJECT, REAL, error_code, local_only, read,
                       require, subjects, write_new)
from .top250_details import MERGED, SELECTED, prepare
from .top250_list import DOM, ROOT

FORMAT = "pj2.movie_sample.v1"
SAMPLE_REF = "data/sample/README.md#数据范围"
SAVED = "saved_html"
DEFAULT = PROJECT / "04_最终提交" / "data" / "sample" / "movies.douban.clean.json"
# Only this pair was reconciled using the full bilingual credits of these two films.
# Never merge arbitrary creators by name or carry database-specific creator IDs in the file.
NOLAN = ("1889243", "3541415")
SUBJECTS = ("1292052", "1291546", "1292722", "1292720", "1291561",
            "1889243", "1292063", "1295644", "3541415", "1292064")


def project(merged):
    require(merged["method"] == MERGED and merged["source"] == REAL and merged["synthetic"] is False
            and merged["scope"] == "local_course" and merged["detail_requests"] == 0
            and merged["list_method"] == DOM and merged["list_url"] == ROOT, "merged_origin")
    require(merged["counts"] == dict(movies=10, with_detail=10, with_synopsis=10, with_reviews=10,
                                     reviews=20, summary_and_reviews=10), "incomplete_merge")
    board = {k: merged[k] for k in ("list_method", "list_url", "list_snapshot", "list_observed_at")}
    records = []
    for row in merged["records"]:
        detail = row["detail"]
        require(len(detail["sources"]) == 1, "ambiguous_detail_observation")
        origin = detail["sources"][0]
        require(origin["locator"] == row["locator"] and row["observed_at"] == board["list_observed_at"]
                and {"rating", "synopsis", "reviews", "directors", "release_dates"} <= set(origin["fields"])
                and row["title"] in detail["title"], "detail_mismatch")
        rating = detail["rating"]
        records.append(dict(
            rank=row["rank"], external_id=row["external_id"], locator=row["locator"],
            method=origin["method"], observed_at=origin["observed_at"],
            title=row["title"], title_year=str(row["release_year"]), release=detail["release_value"],
            release_source=detail["release_source"], release_dates=row["release_dates"],
            directors=detail["directors"], list_directors=row["directors"],
            genres=list(dict.fromkeys(row["genres"] + detail["genres"])),
            member_tags=row["member_tags"], tags=row["tags"], runtime_min=row["runtime_min"],
            synopsis=row["synopsis"], reviews=row["reviews"], list_rating=row["external_rating"],
            score=rating["score"], voters=rating["voter_count"], voter_source=detail["voter_source"],
            minimum=rating["scale_min"], maximum=rating["scale_max"], scale_basis="detail"))
    # Infer only the source-level scale. Never impute a score, vote count or missing film duration.
    scales = {(r["minimum"], r["maximum"]) for r in records if r["minimum"] or r["maximum"]}
    require(len(scales) == 1 and None not in next(iter(scales)), "ambiguous_source_scale")
    limits = next(iter(scales))
    for row in records:
        if row["minimum"] is None and row["maximum"] is None:
            row["minimum"], row["maximum"] = limits
            row["scale_basis"] = "same_source_consensus"
    return dict(format=FORMAT, source=REAL, policy_ref=SAMPLE_REF, synthetic=False, board=board,
                records=records)


def normalize_sample(data):
    """Map the legacy file reference only. Database batches retain LOCAL_POLICY."""
    if isinstance(data, dict) and data.get("policy_ref") == LOCAL_POLICY:
        return {**data, "policy_ref": SAMPLE_REF}
    return data


def batches(data):
    """Validate the standalone file and derive only whitelisted pj2.import_work fields."""
    require(set(data) == {"format", "source", "policy_ref", "synthetic", "board", "records"}
            and data["format"] == FORMAT and data["source"] == REAL
            and data["policy_ref"] in (SAMPLE_REF, LOCAL_POLICY) and data["synthetic"] is False, "sample_origin")
    board = data["board"]
    require(board["list_url"] == ROOT and board["list_method"] == DOM
            and re.fullmatch(r"\d{8}T\d{9}Z-dom", board["list_snapshot"])
            and board["list_snapshot"] == re.sub("[-:.]", "", board["list_observed_at"]) + "-dom"
            and datetime.fromisoformat(board["list_observed_at"]).utcoffset() is not None, "board_snapshot")
    rows = data["records"]
    require(isinstance(rows, list) and tuple(r["external_id"] for r in rows) == SUBJECTS,
            "wrong_top_ten")
    subjects(list(SUBJECTS))
    require(sum(r["scale_basis"] == "detail" for r in rows) >= 8
            and {(r["minimum"], r["maximum"]) for r in rows} == {("2", "10")}, "source_scale")
    groups = {SAVED: [], SELECTED: []}
    seen_comments = set()
    for rank, row in enumerate(rows, 1):
        method = SAVED if rank == 1 else SELECTED
        require(row["rank"] == rank and row["method"] == method
                and row["scale_basis"] in ("detail", "same_source_consensus"), "wrong_provenance")
        require(type(row["voters"]) is int and type(row["list_rating"]["voter_count"]) is int
                and row["list_rating"]["voter_count"] >= 0 and 2 <= number(row["list_rating"]["score"]) <= 10,
                "invalid_voter_observation")
        require(len(row["directors"]) == len(row["list_directors"]) == 1
                and text(row["list_directors"][0], 320, "director_credit").startswith(row["directors"][0] + " "),
                "director_credit")
        require(len(row["reviews"]) == 2 and len({c["body"] for c in row["reviews"]}) == 2,
                "missing_or_duplicate_reviews")
        for c in row["reviews"]:
            require(set(c) == {"comment_key", "body"} and c["comment_key"] not in seen_comments,
                    "unexpected_or_duplicate_comment")
            seen_comments.add(c["comment_key"])
        minutes = row["runtime_min"]
        require(minutes is None or type(minutes) is int and 0 < minutes < 100000, "runtime_min")
        require(row["genres"] and len(row["tags"]) == len(set(row["tags"]))
                and not any(v.startswith(MARK) for v in row["tags"] + row["directors"]), "tags")
        # Reuse exactly the same validation, date logic, attribution, normalization and privacy limits.
        fields = dict(row, duration=f"PT{minutes}M" if minutes is not None else None,
                      member_tags=row["member_tags"] or [])
        record = movie(fields, synthetic=False)
        item = record["item"]
        require(item["reviews"] == row["reviews"] and item["title"] == row["title"]
                and item["synopsis"] == row["synopsis"] and item["tags"] == row["tags"], "not_clean")
        if row["external_id"] in NOLAN:
            require(row["list_directors"] == ["克里斯托弗·诺兰 Christopher Nolan"]
                    and row["directors"] == ["克里斯托弗·诺兰"], "shared_director_mismatch")
            if row["external_id"] == NOLAN[1]:
                record["director_from"] = NOLAN[0]
        groups[method].append(record)
    require(len({t for r in rows for t in r["tags"]}) == 16
            and sum(len(r["tags"]) for r in rows) == 32, "tag_counts")
    require(sum(len(r["release_dates"]) for r in rows) == 24, "release_events")
    result = []
    for method, records in groups.items():
        size = len(records)
        result.append(dict(source=REAL, synthetic=False, policy_ref=LOCAL_POLICY, method=method,
                           batch_key=f"{REAL}:top10-{board['list_snapshot']}-{method}",
                           records=records, issues=[],
                           counts=dict(input=size, valid=size, rejected=0, duplicates=0)))
    return tuple(result)


def build_sample():
    data = project(prepare(verify=True))
    batches(data)
    return data


def report(data):
    rows = data["records"]
    print("PASS films=10 saved_html=1 selected_detail_dom=9 list_dom=10 synopsis=10 reviews=20")
    print("PASS unique_tags=%d tag_links=%d directors=9 credits=10 release_events=%d" % (
        len({t for r in rows for t in r["tags"]}), sum(len(r["tags"]) for r in rows),
        sum(len(r["release_dates"]) for r in rows)))
    print("scale_from_same_source=" + ",".join(r["external_id"] for r in rows if r["scale_basis"] != "detail"))
    print("duration_unknown=" + ",".join(r["external_id"] for r in rows if r["runtime_min"] is None))


def main():
    cli = argparse.ArgumentParser(description="从已验证的榜单与详情生成清洗 JSON，不连接数据库。")
    cli.add_argument("--verify", action="store_true", help="只重算与比较，不写入文件")
    cli.add_argument("--output", type=Path, default=DEFAULT)
    args = cli.parse_args()
    try:
        target = local_only(args.output)
        data = build_sample()
        if not args.verify:
            write_new(target, data)
        require(normalize_sample(read(target)) == data, "clean_sample_mismatch")
        report(data)
        print("PJ2_TOP10_CLEAN_OK database_access=false")
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError) as exc:
        cli.exit(1, "STOP " + error_code(exc) + "\n")


if __name__ == "__main__":
    main()
