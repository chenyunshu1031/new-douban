"""Offline parsing of a Douban movie detail document. No browser state or network access."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import re
from urllib.parse import urljoin

from .movie_io import BASE, digest, locator, parse_json, require, review_ok


class MoviePage(HTMLParser):
    """Read structured film data and up to two comment texts. Never follow links."""
    def __init__(self):
        super().__init__()
        self.movies, self.reviews, self.meta = [], [], {}
        self.script = self.body = self.cid = None
        self.div_depth = self.span_depth = 0
        self.title, self.in_title = [], False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "title":
            self.in_title = True
        if tag == "script" and (a.get("type") or "").split(";")[0].strip() == "application/ld+json":
            self.script = []
        if tag == "meta" and a.get("property") in ("og:title", "og:url", "og:description"):
            self.meta[a["property"]] = a.get("content")
        if tag == "link" and a.get("rel") == "canonical":
            self.meta["canonical"] = a.get("href")
        if tag == "div":
            if self.div_depth:
                self.div_depth += 1
            elif "comment-item" in classes and len(self.reviews) < 2:
                ident = a.get("id") or ""
                self.cid = a.get("data-cid") or (ident[8:] if ident.startswith("comment-") else None)
                self.div_depth = 1
        if tag == "a" and self.body is not None:
            self.cid = None  # Skip mentions and links, including their visible names.
        if tag == "span" and self.cid:
            if self.span_depth:
                self.span_depth += 1
            elif "short" in classes:
                self.span_depth, self.body = 1, []

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)
        elif self.body is not None:
            self.body.append(data)
        elif self.in_title:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "script" and self.script is not None:
            obj = parse_json("".join(self.script).strip(), strict=False)
            self.script = None
            for node in obj if isinstance(obj, list) else [obj]:
                if isinstance(node, dict) and node.get("@type") == "Movie":
                    self.movies.append(node)
        if tag == "span" and self.span_depth:
            self.span_depth -= 1
            if not self.span_depth:
                body = " ".join("".join(self.body).split())
                if self.cid and re.fullmatch(r"[0-9]{1,20}", self.cid) and review_ok(body):
                    self.reviews.append({"comment_key": self.cid, "body": body})
                self.body = self.cid = None
        if tag == "div" and self.div_depth:
            self.div_depth -= 1
            if not self.div_depth:
                self.cid = self.body = None
                self.span_depth = 0


def excerpt(value, size):
    if not isinstance(value, str):
        return value
    text = " ".join(value.split())
    return text if len(text) <= size else text[:size - 1].rstrip() + "…"


# Only these public RDFa fields are needed in addition to the Movie JSON-LD.
PROPERTIES = {
    "v:itemreviewed": "title", "v:directedBy": "directors", "v:genre": "tags",
    "v:initialReleaseDate": "releases", "v:runtime": "runtime", "v:summary": "summary",
    "v:average": "score", "v:votes": "voters",
}


class DetailPage(MoviePage):
    """Read public fields from a saved document without executing scripts or following links."""

    def __init__(self):
        super().__init__()
        self.fields = defaultdict(list)
        self.capture = None
        self.blocked = False
        self.heading = False

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        a = dict(attrs)
        if tag == "h1":
            self.heading = True
        if tag == "meta" and (a.get("http-equiv") or "").lower() == "refresh":
            self.blocked = True
        if tag in ("iframe", "form") and re.search(
                r"captcha|sec\.douban\.com", a.get("src") or a.get("action") or "", re.I):
            self.blocked = True
        if self.capture:
            if tag == self.capture["tag"]:
                self.capture["depth"] += 1
            if tag == "br":
                self.capture["text"].append(" ")
            return
        name = PROPERTIES.get(a.get("property")) or PROPERTIES.get(a.get("rel"))
        if self.heading and tag == "span" and "year" in (a.get("class") or "").split():
            name = "year"
        if tag == "a" and re.fullmatch(re.escape(BASE) + r"/tag/[^/?#]+/?",
                                      urljoin(BASE, a.get("href") or "")):
            name = "member_tags"
        if not name or tag not in {"span", "a", "strong", "div", "time", "meta"}:
            return
        content = (a.get("content") or "").strip()
        if tag == "meta":
            if content:
                self.fields[name].append(content)
        else:
            self.capture = dict(tag=tag, name=name, depth=1, text=[], content=content)

    def handle_data(self, data):
        super().handle_data(data)
        if self.capture:
            self.capture["text"].append(data)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "h1":
            self.heading = False
        c = self.capture
        if c and tag == c["tag"]:
            c["depth"] -= 1
            if not c["depth"]:
                visible = " ".join("".join(c["text"]).split())
                value = (c["content"] or visible) if c["name"] == "runtime" else (visible or c["content"])
                if value:
                    self.fields[c["name"]].append(value)
                self.capture = None


def values(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def release_info(visible, published, year):
    """Keep every event in source order. Choose one date only for works.release_value."""
    pattern = re.compile(r"([1-9][0-9]{3}(?:-[0-9]{2}(?:-[0-9]{2})?)?)\s*(?:[（(]([^()（）]{1,80})[)）])?")

    def parse(dates):
        result = []
        for entry in dates:
            require(isinstance(entry, str), "release")
            for part in re.split(r"\s*[/、,，;；]\s*(?=[1-9][0-9]{3})", entry.strip()):
                match = pattern.fullmatch(part)
                require(match, "release")
                date, label = match.groups()
                event = {"date": date, "label": label.strip() if label else None}
                if event not in result:
                    result.append(event)
        return result

    events = parse(visible)
    structured = parse(values(published)) if published else []
    # JSON-LD often repeats the first date without the place or festival name.
    for event in structured:
        if not any(e["date"] == event["date"] for e in events):
            events.append(event)
    require(events, "release")
    # A new regional release can be printed first even for a much older film.
    if year:
        candidates = [e["date"] for e in events if e["date"][:4] == year]
        if not candidates:
            return year, events, "title_year"
        primary = min(candidates, key=lambda d: (-len(d), d))
        return primary, events, "title_year_earliest"
    primary = structured[0]["date"] if structured else events[0]["date"]
    return primary, events, "datePublished" if structured else "initialReleaseDate"


def vote_count(value):
    if value is None:
        return None
    text = str(value).strip()
    require(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:[,，][0-9]{3})+)", text), "voters")
    return int(text.replace(",", "").replace("，", ""))


def public_fields(row, page, movie):
    """Use the displayed film data and retain its relationship to the structured record."""
    f = page.fields

    def single(key):
        found = list(dict.fromkeys(f[key]))
        require(len(found) <= 1, "ambiguous_" + key)
        return found[0] if found else None

    year = single("year")
    if year:
        year = year.strip("()（） ")
        require(re.fullmatch("[1-9][0-9]{3}", year), "title_year")
        row["title_year"] = year
    row["release"], row["release_dates"], row["release_source"] = release_info(
        f["releases"], movie.get("datePublished"), year)
    title = single("title")
    if title:
        name = " ".join((row["title"] or "").split())
        require(not name or name in title or title in name, "visible_title_mismatch")
        row["title"] = title
    if f["directors"]:
        row["directors"] = list(dict.fromkeys(f["directors"]))
    genres = f["tags"] or values(row["tags"])
    require(all(isinstance(g, str) for g in genres), "tags")
    row["genres"] = list(dict.fromkeys(t.strip() for g in genres
                                       for t in re.split(r"[/、,，]", g) if t.strip()))
    row["member_tags"] = list(dict.fromkeys(f["member_tags"]))
    row["tags"] = list(dict.fromkeys(row["genres"] + row["member_tags"]))
    summary = single("summary") or row["synopsis"]
    row["synopsis"] = excerpt(summary, 160)
    if not row["duration"] and (runtime := single("runtime")):
        minutes = re.fullmatch(r"([0-9]{1,5})(?:\s*分钟)?", runtime)
        if minutes:
            row["duration"] = f"PT{minutes[1]}M"
    if score := single("score"):
        try:
            require(row["score"] is None or Decimal(str(row["score"])) == Decimal(score), "visible_rating_mismatch")
        except InvalidOperation:
            raise ValueError("rating_number") from None
        row["score"] = score
    count = single("voters")
    structured_count = vote_count(row["voters"])
    row["voters"] = vote_count(count) if count is not None else structured_count
    if row["voters"] is not None:
        row["voter_source"] = "v:votes" if count is not None else "aggregateRating.ratingCount"
    if count is not None and structured_count is not None and structured_count != row["voters"]:
        row["structured_voters"] = structured_count
    for comment in row["reviews"]:
        comment["body"] = excerpt(comment["body"], 60)
    return row


def extract(page, subject, observed_at, synthetic=False):
    parser = MoviePage() if synthetic else DetailPage()
    parser.feed(page.decode("utf-8-sig"))
    parser.close()
    if (not synthetic and parser.blocked) or re.search(
            r"登录豆瓣|登录 - 豆瓣|安全验证|访问异常|访问受限|验证码|访问过于频繁|captcha|access denied",
            "".join(parser.title), re.I):
        raise ValueError("verification_or_login_required")
    require(len(parser.movies) == 1, "missing_or_ambiguous_movie")
    m = parser.movies[0]
    url = m.get("url") or parser.meta.get("canonical") or parser.meta.get("og:url") or ""
    if not synthetic:
        match = re.fullmatch(re.escape(BASE) + r"/subject/([1-9][0-9]{0,11})/?", urljoin(BASE, url))
        require(match and (subject is None or subject == match[1]), "subject_mismatch")
        subject = match[1]
        for key in ("canonical", "og:url"):
            if parser.meta.get(key):
                require(urljoin(BASE, parser.meta[key]).rstrip("/") == locator(subject, False).rstrip("/"),
                        "subject_mismatch")
    else:
        require(url == locator(subject, True), "subject_mismatch")
    rating = m.get("aggregateRating") or {}
    require(isinstance(rating, dict), "unexpected_rating_format")
    directors = m.get("director") or []
    if isinstance(directors, dict):
        directors = [directors]
    require(isinstance(directors, list), "unexpected_director_format")
    row = {
        "external_id": subject, "locator": locator(subject, synthetic), "observed_at": observed_at,
        "title": m.get("name") or parser.meta.get("og:title"), "release": m.get("datePublished"),
        "directors": [d.get("name") for d in directors if isinstance(d, dict)],
        "tags": m.get("genre"), "synopsis": m.get("description") or parser.meta.get("og:description"),
        "duration": m.get("duration") or None, "score": rating.get("ratingValue"),
        "minimum": rating.get("worstRating"), "maximum": rating.get("bestRating"),
        "voters": rating.get("ratingCount"), "reviews": parser.reviews,
    }
    if synthetic:
        row["page_sha256"] = digest(page)  # Preserve the historical offline fixture exactly.
        return row
    return public_fields(row, parser, m)
