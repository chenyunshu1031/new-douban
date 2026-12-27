"""Local extension fixtures and exact allowlist for their exported JSON."""
from functools import lru_cache

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .collect_movies import extract, fixture_page
from .movie_io import (FIXTURE_POLICY, MARK, REPO, SYNTHETIC, digest, read, require)

HOST, PORT = "localhost", 8013
ORIGIN = f"http://{HOST}:{PORT}"
BASE_PATH = "/pj2-s3/"
START = ORIGIN + BASE_PATH
METHOD = "extension_local"
SITE = REPO / "tests" / "extension_site"
TEMPLATES = Environment(loader=FileSystemLoader(SITE), autoescape=True, undefined=StrictUndefined)


@lru_cache(maxsize=1)
def movies():
    result = {}
    for name in ("synthetic_movies", "extension_movies"):
        group = read(REPO / "tests" / "fixtures" / f"{name}.json")
        require(group["synthetic"] is True, "expected_synthetic_fixture")
        for movie in group["movies"]:
            require(movie["id"] not in result, "duplicate_fixture")
            result[movie["id"]] = movie
    require(len(result) == 10, "expected_ten_fixtures")
    return result


@lru_cache(maxsize=10)
def detail(subject):
    movie = movies()[subject]
    return TEMPLATES.get_template("detail.html").render(movie=movie, mark=MARK).encode("utf-8")


def check_export(raw):
    """Only accept the complete local sample. Never treat extension fixtures as a real batch."""
    require(isinstance(raw, dict) and raw.get("method") == METHOD and raw.get("synthetic") is True
            and raw.get("source") == SYNTHETIC and raw.get("policy_ref") == FIXTURE_POLICY
            and raw.get("batch_key") == SYNTHETIC + ":v1" and raw.get("seed_url") == START
            and set(raw) == {"source", "synthetic", "policy_ref", "batch_key", "method", "seed_url", "records"},
            "wrong_extension_source")
    rows = raw["records"]
    require(isinstance(rows, list) and len(rows) == len(movies()), "incomplete_extension_export")
    for row, (subject, movie) in zip(rows, movies().items(), strict=True):
        require(isinstance(row, dict) and isinstance(row.get("observed_at"), str), "invalid_extension_row")
        # Compare the actual extension output with the independent Python fixture parser.
        expected = extract(fixture_page(movie), subject, row["observed_at"], True)
        expected["page_url"] = START + f"subject/{subject}/"
        expected["page_sha256"] = digest(detail(subject))
        require(row == expected, "unexpected_extension_fields_or_values")
