"""Validate and reconcile a movie collection without guessing missing source values."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import re
import unicodedata

from .extension_input import METHOD as EXTENSION_LOCAL, check_export
from .movie_io import (MARK, RAW, SAMPLE, check_source, digest, encoded, error_code, local_only,
                       locator, private_path, read, require, review_ok, write_new)


def text(value, limit, field):
    require(isinstance(value, str), field)
    result = " ".join(unicodedata.normalize("NFC", value).split())
    require(0 < len(result) <= limit and not any(unicodedata.category(c) in {"Cc", "Cs"}
                                                for c in result), field)
    return result


def release(value):
    value = text(value, 10, "release")
    require(re.fullmatch(r"[1-9][0-9]{3}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value), "release")
    try:
        date.fromisoformat(value + {4: "-01-01", 7: "-01", 10: ""}[len(value)])
    except ValueError:
        raise ValueError("release") from None
    return value


def number(value):
    s = str(value).strip()
    require(re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,6})?", s), "rating_number")
    return Decimal(s)


def rating(row):
    low, high, score = (number(row[k]) for k in ("minimum", "maximum", "score"))
    require(low < high and low <= score <= high, "rating_bounds")
    votes = row.get("voters")
    if votes is not None:
        require(re.fullmatch(r"[0-9]{1,19}", str(votes)) and int(votes) <= 2**63-1, "voters")
        votes = int(votes)
    # PostgreSQL casts the original base-10 values to numeric. No local-star conversion.
    return {"scale_min": format(low.normalize(), "f"), "scale_max": format(high.normalize(), "f"),
            "score": format(score.normalize(), "f"), "voter_count": votes}


def runtime_minutes(duration):
    if duration is None:
        return None
    match = re.fullmatch(r"PT(?:(\d{1,4})H)?(?:(\d{1,5})M)?", duration)
    require(match, "duration")
    minutes = int(match[1] or 0) * 60 + int(match[2] or 0)
    require(minutes > 0, "duration")
    return minutes


def movie(row, synthetic):
    key = row["external_id"]
    require(isinstance(key, str) and re.fullmatch(r"[1-9][0-9]{0,17}", key), "external_id")
    require(row["locator"] == locator(key, synthetic), "locator")
    if synthetic:
        require(re.fullmatch(r"[0-9a-f]{64}", row["page_sha256"]), "page_digest")
    try:
        stamp = datetime.fromisoformat(row["observed_at"])
        require(stamp.utcoffset() is not None, "timezone")
        observed = stamp.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise ValueError("observed_at") from None
    title, synopsis = text(row["title"], 320, "title"), text(row["synopsis"], 20000 if synthetic else 160, "synopsis")
    require(isinstance(row["directors"], list) and row["directors"], "directors")
    names = [text(n, 160, "director") for n in row["directors"]]
    require(len(set(names)) == len(names), "ambiguous_directors")
    creators = [{"name": n, "kind": "person", "credits": [{"role": "导演", "position": pos}]}
                for pos, n in enumerate(names, 1)]
    require(isinstance(row["tags"], list) and row["tags"], "tags")
    tags = list(dict.fromkeys(text(t, 80, "tag") for t in row["tags"]))
    minutes = runtime_minutes(row.get("duration"))
    require(isinstance(row["reviews"], list) and row["reviews"], "reviews")
    require(synthetic or len(row["reviews"]) <= 2, "too_many_reviews")
    bodies = {}
    for review in row["reviews"]:
        cid = text(review["comment_key"], 200, "comment_key")
        require(re.fullmatch(r"[0-9]+", cid) and cid not in bodies, "comment_key")
        bodies[cid] = text(review["body"], 4000 if synthetic else 60, "review_body")
        require(synthetic or review_ok(bodies[cid]), "review_privacy")
    require(all(s.startswith(MARK) == synthetic for s in [title, synopsis, *bodies.values()]),
            "synthetic_label")
    item = {"namespace": "movie", "external_id": key, "locator": row["locator"], "work_type": "movie",
            "title": title, "release_value": release(row["release"]), "synopsis": synopsis,
            "details": {"runtime_min": minutes}, "creators": creators, "tags": tags, "rating": rating(row),
            "reviews": [{"comment_key": cid, "body": body} for cid, body in sorted(bodies.items())]}
    record = {"item": item, "observed_at": observed}
    if synthetic:
        record["page_sha256"] = row["page_sha256"]
    elif "release_dates" in row:
        # Keep all dates and event labels in the local file, outside pj2.import_work's item.
        require(isinstance(row["release_dates"], list) and row["release_dates"], "release_dates")
        events = []
        for event in row["release_dates"]:
            label = event.get("label")
            pair = {"date": release(event["date"]),
                    "label": text(label, 80, "release_label") if label is not None else None}
            if pair not in events:
                events.append(pair)
        require(row["release_source"] in ("title_year_earliest", "title_year", "datePublished",
                                           "initialReleaseDate"), "release_source")
        if row.get("title_year"):
            year = release(row["title_year"])
            require(len(year) == 4 and item["release_value"].startswith(year), "title_year")
            record["title_year"] = year
        if row["release_source"] == "title_year":
            require(item["release_value"] == record.get("title_year"), "primary_release_missing")
        else:
            require(item["release_value"] in {e["date"] for e in events}, "primary_release_missing")
        record.update(release_dates=events, release_source=row["release_source"])
        genres = list(dict.fromkeys(text(g, 80, "genre") for g in row["genres"]))
        members = list(dict.fromkeys(text(t, 80, "member_tag") for t in row["member_tags"]))
        require(tags == list(dict.fromkeys(genres + members)), "tag_mismatch")
        record.update(genres=genres, member_tags=members)
        if item["rating"]["voter_count"] is not None:
            require(row["voter_source"] in ("v:votes", "aggregateRating.ratingCount"), "voter_source")
            record["voter_source"] = row["voter_source"]
        if "structured_voters" in row:
            other = row["structured_voters"]
            require(record.get("voter_source") == "v:votes" and type(other) is int
                    and 0 <= other <= 2**63-1 and other != item["rating"]["voter_count"], "structured_voters")
            record["structured_voters"] = other
    return record


def clean(raw):
    check_source(raw)
    if raw.get("method") == EXTENSION_LOCAL:
        check_export(raw)
    groups = defaultdict(list)
    issues, accepted = [], []
    for line, row in enumerate(raw["records"], 1):
        try:
            record = movie(row, raw["synthetic"])
        except (KeyError, TypeError, AttributeError, IndexError):
            issues.append({"row": line, "code": "invalid_structure"})
        except ValueError as exc:
            issues.append({"row": line, "code": str(exc)})
        else:
            groups[record["item"]["external_id"]].append((line, record))
    duplicates = 0
    for subject, group in sorted(groups.items()):
        first = group[0][1]
        if any((r["item"], r["observed_at"]) != (first["item"], first["observed_at"]) for _, r in group):
            issues.extend({"row": line, "code": "conflicting_id"} for line, _ in group)
            continue
        accepted.append(first)
        duplicates += len(group) - 1
    counts = {"input": len(raw["records"]), "valid": len(accepted), "rejected": len(issues),
              "duplicates": duplicates}
    require(counts["input"] == len(accepted) + duplicates + len(issues), "unbalanced")
    batch = {k: raw[k] for k in ("source", "synthetic", "policy_ref", "batch_key")}
    if raw["synthetic"]:
        batch["raw_sha256"] = digest(encoded(raw))
        if raw.get("method") == EXTENSION_LOCAL:
            require(counts["valid"] == counts["input"] and not issues, "invalid_extension_sample")
            batch["method"] = EXTENSION_LOCAL
    else:
        batch["method"] = raw["method"]
    return batch | {"counts": counts, "issues": sorted(issues, key=lambda i: i["row"]),
                    "records": accepted}


def main():
    cli = argparse.ArgumentParser(description="电影清洗，按来源键判重，冲突行全部隔离")
    cli.add_argument("--raw", type=Path, default=RAW)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    try:
        raw = read(local_only(args.raw))
        batch = clean(raw)
        if batch.get("method") == EXTENSION_LOCAL:
            target = local_only(args.output or args.raw.with_name("movies.extension.synthetic.clean.json"))
        elif batch["synthetic"]:
            target = args.output or SAMPLE
        else:
            target = local_only(args.output or private_path(raw, "clean"))
        write_new(target, batch)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        cli.exit(1, f"停止清洗 {error_code(exc)}。\n")
    print(f"file={target} issues={batch['issues']}")
    print(f"source={batch['source']} synthetic={batch['synthetic']} {batch['counts']}")
    if not batch["records"]:
        cli.exit(1, "无有效作品，禁止入库。\n")


if __name__ == "__main__":
    main()
