"""S5 movie reads. All values come from bound parameters or the fixed query text."""
from dataclasses import dataclass, replace
from urllib.parse import urlencode
import unicodedata
import re

PAGE_SIZE = 5
REVIEW_SIZE = 5
MAX_ID = 2**63 - 1

# Local artwork slots in the two-row illustration. Work IDs differ across imports.
ART = {pair: index for index, pair in enumerate((
    ("肖申克的救赎", "1994"), ("霸王别姬", "1993"), ("千与千寻", "2001"),
    ("美丽人生", "1997"), ("楚门的世界", "1998"), ("阿甘正传", "1994"),
    ("泰坦尼克号", "1997"), ("这个杀手不太冷", "1994"), ("星际穿越", "2014"), ("盗梦空间", "2010"),
))}


def art(work):
    return ART.get((work["title"], work["release_value"][:4]), "fallback")


def positive(value, maximum=1_000_000):
    if not (value.isascii() and value.isdecimal() and len(value) <= 19 and 1 <= int(value) <= maximum):
        raise ValueError("invalid_integer")
    return int(value)


def clean(value, limit):
    if len(value) > limit or any(unicodedata.category(c) in {"Cc", "Cs"} for c in value):
        raise ValueError("invalid_text")
    return unicodedata.normalize("NFC", value).strip()


@dataclass(frozen=True)
class Filters:
    q: str = ""
    tags: tuple[str, ...] = ()
    page: int = 1
    view: str = "grid"
    ranked: bool = False
    origin: str = ""

    @classmethod
    def parse(cls, params):
        if any(len(params.getlist(k)) > 1 for k in ("q", "page", "view", "reviews", "from")):
            raise ValueError("duplicate_option")
        tags = params.getlist("tag")
        view = params.get("view", "grid")
        if len(tags) > 32 or view not in ("grid", "list"):
            raise ValueError("invalid_option")
        selected = tuple(dict.fromkeys(s for v in tags if (s := clean(v, 80))))
        origin = params.get("from", "")
        if origin and origin not in {"ranking", "feed", "home"}:
            if re.fullmatch(r"(?:collections|people)-[0-9]{1,19}", origin):
                positive(origin.split("-")[1], MAX_ID)
            elif not re.fullmatch(r"me-(?:all|stars|body|status(?:-(?:want|doing|done))?)", origin):
                raise ValueError("invalid_origin")
        return cls(clean(params.get("q", ""), 100), selected, positive(params.get("page", "1")), view,
                   origin == "ranking", "" if origin == "ranking" else origin)

    def back(self):
        """Construct a return link from a closed set of route names, never an arbitrary URL."""
        if self.ranked:
            return "/ranking", "高分榜"
        if self.origin == "home":
            return "/", "首页"
        if self.origin == "feed":
            return "/feed", "好友动态"
        if self.origin.startswith("me-"):
            _, tab, *state = self.origin.split("-")
            return "/me?tab=" + tab + ("&state=" + state[0] if state else ""), "个人中心"
        if self.origin:
            section, key = self.origin.split("-")
            return f"/{section}/{key}", "豆列" if section == "collections" else "影友主页"
        return self.link(), "筛选结果" if self.q or self.tags else "电影库"

    def auth_suffix(self, work_id=None, reviews=1):
        prefix = f"?movie={work_id}" if work_id else "?next=/movies"
        query = self.link(work_id, reviews=reviews).partition("?")[2]
        return prefix + ("&" + query if query else "")

    def link(self, work_id=None, *, reviews=1, activity=False, **changes):
        """Construct only local links, preserving the listing when opening a film."""
        f = replace(self, **changes)
        if f.ranked and work_id is None:
            return "/ranking"
        values = {"q": f.q, "tag": f.tags, "page": f.page if f.page > 1 else None,
                  "view": f.view if f.view != "grid" else None, "reviews": reviews if reviews > 1 else None,
                  "from": ("ranking" if f.ranked else f.origin) if work_id is not None else None}
        query = urlencode([(k, v) for k, v in values.items() if v], doseq=True)
        path = "/movies" if work_id is None else f"/movies/{work_id}"
        if activity:
            path += "/activity"
        return path + ("?" + query if query else "")

    def toggle(self, key):
        tags = tuple(t for t in self.tags if t != key) if key in self.tags else (*self.tags, key)
        return self.link(tags=tags, page=1)

    def pattern(self):
        if not self.q:
            return None
        literal = self.q.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        return "%" + literal + "%"


def pages(count, size):
    return max(1, (count + size - 1) // size)


def matching_works(filters):
    """One row per work, before projecting credits, tag arrays or review counts."""
    query = " FROM pj2.v_stats s WHERE s.work_type='movie'"
    args = {}
    if filters.q:
        query += " AND s.title ILIKE %(pattern)s ESCAPE '!'"
        args["pattern"] = filters.pattern()
    tags = list(dict.fromkeys(filters.tags))
    if tags:
        # Both tag_key and (work_id, tag_id) are unique. Each selected tag can
        # contribute at most one row per work, and an unknown tag cannot match.
        query += """
          AND s.work_id IN (
              SELECT wt.work_id FROM pj2.v_work_tags wt
              WHERE wt.tag_key = ANY(%(tags)s::text[])
              GROUP BY wt.work_id
              HAVING count(*) = cardinality(%(tags)s::text[])
          )"""
        args["tags"] = tags
    return query, args


# Use at most one latest approved reference for this source and work. The two review
# sets are read separately. No joins between users, tags, ratings or comments here.
FILMS = """
 SELECT c.work_id, c.title, c.original_title, c.release_value, c.runtime_min, c.cut_label,
        c.synopsis, c.credits, c.tags, c.votes, c.mean_score, c.review_count,
        c.s1, c.s2, c.s3, c.s4, c.s5,
        ref.score, ref.scale_min, ref.scale_max, ref.voter_count, ref.observed_at
 FROM pj2.v_catalog AS c
 LEFT JOIN LATERAL (
     SELECT score, scale_min, scale_max, voter_count, observed_at
     FROM pj2.v_reference
     WHERE work_id=c.work_id AND source_id=%(source)s::bigint AND namespace='movie'
     ORDER BY observed_at DESC, record_id DESC LIMIT 1
 ) AS ref ON true
"""
TAG_OPTIONS = """
 SELECT t.tag_key, count(*) AS uses
 FROM pj2.v_work_tags t JOIN pj2.v_stats s USING (work_id)
 WHERE s.work_type='movie'
 GROUP BY t.tag_key ORDER BY uses DESC, t.tag_key, min(t.tag_id)
"""
FEATURED = FILMS + """
 WHERE c.work_id = (
     SELECT s.work_id FROM pj2.v_stats s
     WHERE s.work_type='movie' AND s.title=%(title)s AND left(s.release_value,4)=%(year)s
     ORDER BY s.work_id LIMIT 1
 )"""


def listing_sql(filters):
    match, args = matching_works(filters)
    ids = "SELECT s.work_id" + match + " ORDER BY s.work_id LIMIT %(size)s OFFSET %(offset)s"
    # Limit narrow IDs first. Look up the full projections for just this page.
    rows = ("SELECT film.* FROM (" + ids + ") picked CROSS JOIN LATERAL ("
            + FILMS + " WHERE c.work_id = picked.work_id LIMIT 1) film ORDER BY film.work_id")
    return "SELECT count(*) AS n" + match, rows, args


def browse(conn, source, filters, *, home=False):
    count_sql, rows_sql, args = listing_sql(filters)
    total = conn.execute(count_sql, args).fetchone()["n"]
    count = pages(total, PAGE_SIZE)
    page = min(filters.page, count)
    rows = conn.execute(rows_sql, dict(args, source=source, size=PAGE_SIZE,
                                       offset=(page - 1) * PAGE_SIZE)).fetchall()
    options = conn.execute(TAG_OPTIONS).fetchall()
    featured = None
    if home:
        featured = conn.execute(FEATURED, dict(source=source, title="千与千寻", year="2001")).fetchone()
    return dict(films=rows, total=total, pages=count, page=page, options=options, featured=featured)


def ranking(conn):
    # Sort the full-precision local mean. Never substitute an external score or a zero.
    return conn.execute("""
        SELECT work_id, title, release_value, credits, tags, mean_score, votes
        FROM pj2.v_catalog WHERE work_type='movie' AND votes > 0
        ORDER BY mean_score DESC, votes DESC, work_id ASC
        """).fetchall()


def detail(conn, source, work_id, review_page):
    film = conn.execute(FILMS + """
        WHERE c.work_type='movie' AND c.work_id=%(work)s""", dict(source=source, work=work_id)).fetchone()
    if not film:
        return None
    count = pages(film["review_count"], REVIEW_SIZE)
    page = min(review_page, count)
    local = conn.execute("""
        SELECT author, author_id, body, created_at, updated_at, review_id, work_id, likes
        FROM pj2.v_reviews WHERE work_id=%s
        ORDER BY created_at DESC, review_id DESC LIMIT %s OFFSET %s
        """, (work_id, REVIEW_SIZE, (page-1)*REVIEW_SIZE)).fetchall()
    external = conn.execute("""
        SELECT body, observed_at FROM pj2.v_external_reviews
        WHERE work_id=%s AND source_id=%s::bigint AND namespace='movie'
        ORDER BY observed_at DESC, record_id, comment_key""", (work_id, source)).fetchall()
    return dict(film=film, local_reviews=local, external_reviews=external, review_page=page,
                review_pages=count)
