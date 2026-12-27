"""Validate 10 visible Top250 rows locally. These partial records cannot be imported as movie details."""
import argparse
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re

from .clean_movies import number, release, text
from .movie_io import (BASE, LOCAL, REAL, error_code, local_only, locator, read, require,
                       subjects, write_new)

ROOT = BASE + "/top250"
DOM = "top250_visible_dom"
AX = "top250_visible_ax"
OUT = LOCAL / "top250-list"
FIELDS = {"rank", "locator", "title", "heading", "credits", "metadata", "score", "voters", "quote", "badge"}
MISSING = ["synopsis", "reviews", "release_dates", "runtime_min", "member_tags", "full_cast"]


def other_titles(heading, title):
    """Separate aliases only at top-level slashes. Regional labels can contain a slash."""
    require(heading.startswith(title), "heading_mismatch")
    rest = heading[len(title):].strip()
    if not rest:
        return []
    require(rest.startswith("/"), "heading_mismatch")
    parts, depth, start = [], 0, 1
    for i, ch in enumerate(rest[1:], 1):
        if ch in "(（":
            depth += 1
        elif ch in ")）":
            depth = max(0, depth - 1)
        elif ch == "/" and not depth:
            parts.append(text(rest[start:i], 320, "alias"))
            start = i + 1
    parts.append(text(rest[start:], 320, "alias"))
    return list(dict.fromkeys(parts))


def clean_row(row, rank, stamp):
    require(isinstance(row, dict) and set(row) == FIELDS, "unexpected_list_fields")
    require(type(row["rank"]) is int and row["rank"] == rank, "wrong_rank")
    link = re.fullmatch(re.escape(BASE) + r"/subject/([1-9][0-9]{0,11})/", row["locator"])
    require(link, "invalid_movie_link")
    key = link[1]
    title = text(row["title"], 320, "title")
    heading = text(row["heading"], 640, "heading")
    credits = text(row["credits"], 600, "credits")
    match = re.fullmatch(r"导演\s*[:：]\s*(.+?)(?:\s*主演\s*[:：]\s*(.+))?", credits)
    require(match, "missing_director")
    director_line, cast = match.groups()
    require(not director_line.endswith(("...", "…")), "truncated_director")
    directors = [text(d, 160, "director") for d in director_line.split("/")]
    year, *parts = [part.strip() for part in text(row["metadata"], 300, "metadata").split("/")]
    require(len(year) == 4 and len(parts) == 2 and all(parts), "invalid_year_region_genre")
    regions, genres = [list(dict.fromkeys(s.split())) for s in parts]
    score = number(text(row["score"], 16, "external_score"))
    require(Decimal(0) <= score <= Decimal(10), "invalid_external_score")
    votes = re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:[,，][0-9]{3})+)\s*人评价", text(row["voters"], 40, "voters"))
    require(votes, "invalid_list_voters")
    count = int(re.sub(r"[,，]", "", votes[1]))
    require(0 <= count <= 2**63 - 1, "invalid_list_voters")
    require(row["badge"] in (None, "[可播放]"), "invalid_badge")
    quote = text(row["quote"], 300, "quote") if row["quote"] is not None else None
    return {
        "rank": rank, "external_id": key, "locator": locator(key, False), "observed_at": stamp,
        "title": title, "other_titles": other_titles(heading, title),
        "directors": directors, "cast_excerpt": cast,
        "cast_truncated": None if not cast else cast.endswith(("...", "…")),
        "release_year": int(release(year)), "regions": regions, "genres": genres,
        "external_rating": {"score": format(score, "f"), "voter_count": count},
        "list_quote": quote, "playable_badge": row["badge"],
        **dict.fromkeys(MISSING),
    }


def clean_list(raw):
    require(isinstance(raw, dict) and set(raw) == {
        "source", "method", "synthetic", "list_url", "observed_at", "detail_requests", "records"
    }, "invalid_list_envelope")
    require(raw["source"] == REAL and raw["method"] in (DOM, AX) and raw["synthetic"] is False
            and raw["list_url"] == ROOT and type(raw["detail_requests"]) is int
            and raw["detail_requests"] == 0, "not_current_list")
    stamp = raw["observed_at"]
    require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", stamp),
            "invalid_observed_at")
    datetime.fromisoformat(stamp)
    require(isinstance(raw["records"], list) and len(raw["records"]) == 10, "need_ten_rows")
    records = []
    for rank, row in enumerate(raw["records"], 1):
        try:
            records.append(clean_row(row, rank, stamp))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"row_{rank}_{error_code(exc)}") from None
    subjects([r["external_id"] for r in records])
    return {
        **raw, "records": records, "scope": "ranking_only", "import_ready": False,
        "missing_fields": MISSING.copy(),
        "counts": {"input": len(raw["records"]), "valid": len(records), "duplicates": 0,
                   "quotes": sum(r["list_quote"] is not None for r in records),
                   "cast_truncated": sum(r["cast_truncated"] is True for r in records),
                   "playable_badges": sum(r["playable_badge"] is not None for r in records)},
    }


def save_list(raw):
    cleaned = clean_list(raw)
    stamp = re.sub(r"[-:.]", "", raw["observed_at"])
    folder = local_only(OUT / f"{stamp}-{raw['method'].rsplit('_', 1)[1]}")
    write_new(folder / "list.raw.json", raw)
    write_new(folder / "list.clean.json", cleaned)
    require(read(folder / "list.clean.json") == clean_list(read(folder / "list.raw.json")),
            "list_readback_mismatch")
    return folder, cleaned


def main():
    cli = argparse.ArgumentParser(description="离线清洗或核对前 10 名的榜单 JSON。不访问网站或数据库。")
    cli.add_argument("raw", type=Path, help="仓库外的 list.raw.json")
    cli.add_argument("--verify", action="store_true", help="只读比对同目录的 list.clean.json")
    args = cli.parse_args()
    try:
        raw = read(local_only(args.raw))
        if args.verify:
            folder = args.raw.parent
            cleaned = clean_list(raw)
            require(read(local_only(folder / "list.clean.json")) == cleaned, "list_readback_mismatch")
        else:
            folder, cleaned = save_list(raw)
        print(f"PASS method={raw['method']} observed_at={raw['observed_at']} folder={folder.name}")
        print(f"PASS counts={cleaned['counts']} order=1..10 year_only=true ratings=external")
        print(f"MISSING {','.join(cleaned['missing_fields'])}")
        print("PJ2_TOP250_LIST_OK detail_requests=0 import_ready=false database_access=false")
    except (ValueError, TypeError, KeyError, OSError) as exc:
        cli.exit(1, "STOP " + error_code(exc) + "\n")


if __name__ == "__main__":
    main()
