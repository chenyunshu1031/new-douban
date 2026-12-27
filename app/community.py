"""Read public community views and make session-scoped changes as pj2_app."""
import unicodedata

from psycopg import errors

from .catalog import MAX_ID, positive


NOTICES = {
    "create": "豆列已创建，可以添加电影了。", "start": "已创建豆列并加入电影。",
    "edit": "豆列信息已更新。", "delete": "豆列已删除，电影和观影记录已保留。",
    "add": "电影已加入豆列。", "save": "电影已加入豆列。",
    "remove": "电影已移出豆列。", "reason": "推荐语已更新。",
    "follow": "已关注，可以在好友动态查看对方的评分和短评。", "unfollow": "已取消关注。",
}


class Problem(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def destination(path):
    if path in ("/collections", "/people", "/feed", "/following", "/followers"):
        return True
    parent, _, value = path.rpartition("/")
    return parent in ("/people", "/collections") and value.isascii() and value.isdecimal() and (
        len(value) <= 19 and 0 < int(value) <= MAX_ID)


def key(value):
    try:
        return positive(value, MAX_ID)
    except ValueError:
        raise Problem(400, "请检查电影、豆列或影友编号。") from None


def clean(value, label, limit, *, optional=False, single_line=False):
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value and optional:
        return None
    if (not any(not c.isspace() and unicodedata.category(c) != "Cf" for c in value)
            or len(value) > limit or any(unicodedata.category(c) in {"Cc", "Cs"}
            and (single_line or c not in "\n\t") for c in value)):
        raise Problem(400, f"{label}须有实际内容，最多 {limit} 个字符。")
    return value


def network(conn, digest):
    return conn.execute("""
        SELECT direction, user_id, nickname, followed_at FROM pj2.my_network(%s)
        ORDER BY followed_at DESC, user_id
        """, (digest,)).fetchall()


def library(conn, owner=None):
    # The left join in v_collections preserves an empty list as one row with NULL work_id.
    return conn.execute("""
        SELECT c.collection_id, c.owner_id, c.nickname, c.name, c.description, c.created_at,
               count(c.work_id) AS size,
               coalesce(jsonb_agg(jsonb_build_object('title', c.title, 'release_value', s.release_value)
                   ORDER BY c.added_at, c.work_id) FILTER (WHERE c.work_id IS NOT NULL), '[]') AS covers
        FROM pj2.v_collections c LEFT JOIN pj2.v_stats s USING(work_id)
        WHERE (%(owner)s::bigint IS NULL OR c.owner_id=%(owner)s)
        GROUP BY c.collection_id,c.owner_id,c.nickname,c.name,c.description,c.created_at
        ORDER BY c.created_at DESC, c.collection_id DESC
        """, {"owner": owner}).fetchall()


def choices(conn, uid, work):
    return conn.execute("""
        SELECT collection_id, name, coalesce(bool_or(work_id=%s),false) AS included
        FROM pj2.v_collections WHERE owner_id=%s
        GROUP BY collection_id,name,created_at ORDER BY created_at DESC,collection_id DESC
        """, (work, uid)).fetchall()


def mark_likes(conn, digest, rows):
    ids = [r["review_id"] for r in rows if r.get("review_id") is not None]
    if not digest or not ids:
        return
    liked = {r["review_id"] for r in conn.execute(
        "SELECT review_id FROM pj2.my_likes(%s,%s::bigint[])", (digest, ids)).fetchall()}
    for r in rows:
        r["liked"] = r.get("review_id") in liked


def like_counts(conn, digest, ids):
    rows = conn.execute("""
        SELECT review_id,likes FROM pj2.v_reviews WHERE review_id=ANY(%s::bigint[])
        ORDER BY review_id""", (ids,)).fetchall()
    mark_likes(conn, digest, rows)
    # IDs are strings in the browser to avoid losing bigint precision.
    return {str(r["review_id"]): {"total": r["likes"], "liked": r.get("liked", False)} for r in rows}


def load_collection(conn, cid, uid):
    info = conn.execute("""
        SELECT collection_id, owner_id, nickname, name, description, created_at
        FROM pj2.v_collections WHERE collection_id=%s LIMIT 1""", (cid,)).fetchone()
    if not info:
        raise Problem(404, "没有找到这个豆列。")
    entries = conn.execute("""
        SELECT v.work_id, v.title, v.reason, v.added_at, c.release_value, c.credits, c.tags
        FROM pj2.v_collections v JOIN pj2.v_catalog c USING(work_id)
        WHERE v.collection_id=%s ORDER BY v.added_at, v.work_id""", (cid,)).fetchall()
    mine = uid == info["owner_id"]
    options = []
    if mine:
        options = conn.execute("""
            SELECT work_id,title,release_value FROM pj2.v_stats s
            WHERE work_type='movie' AND NOT EXISTS (
                SELECT FROM pj2.v_collections c WHERE c.collection_id=%s AND c.work_id=s.work_id)
            ORDER BY s.work_id""", (cid,)).fetchall()
    return dict(collection=info, entries=entries, owner=mine, options=options)


def read(conn, digest, section, target=None):
    person = None
    if digest:
        person = conn.execute("SELECT user_id, nickname FROM pj2.me(%s)", (digest,)).fetchone()
    uid = person["user_id"] if person else None
    links = network(conn, digest) if person else []
    following = {r["user_id"] for r in links if r["direction"] == "following"}
    followers = {r["user_id"] for r in links if r["direction"] == "follower"}
    data = dict(person=person, following=following, followers=followers, section=section)
    if section == "collections":
        data["lists"] = library(conn)
    elif section == "collection":
        data.update(load_collection(conn, target, uid))
    elif section == "people":
        data["people"] = conn.execute("""
            SELECT user_id,nickname FROM pj2.v_people ORDER BY user_id DESC""").fetchall()
    elif section in ("following", "followers"):
        direction = "follower" if section == "followers" else section
        data["people"] = [r for r in links if r["direction"] == direction]
    elif section == "user":
        user = conn.execute("SELECT user_id,nickname FROM pj2.v_people WHERE user_id=%s",
                            (target,)).fetchone()
        if not user:
            raise Problem(404, "没有找到这位影友。")
        reviews = conn.execute("""
            SELECT r.review_id,r.work_id,r.body,r.created_at,r.likes,r.author_id,
                   s.title,s.release_value FROM pj2.v_reviews r JOIN pj2.v_stats s USING(work_id)
            WHERE r.author_id=%s ORDER BY r.created_at DESC,r.review_id DESC""", (target,)).fetchall()
        mark_likes(conn, digest, reviews)
        data.update(member=user, lists=library(conn, target), reviews=reviews)
    elif section == "feed":
        # The function selects current follows and original publication times. Repeat the
        # full ordering after joining the display metadata, including the two tie breakers.
        events = conn.execute("""
            SELECT f.*, s.release_value, r.review_id,r.likes,r.author_id
            FROM pj2.my_feed(%s,30) f JOIN pj2.v_stats s USING(work_id)
            LEFT JOIN pj2.v_reviews r ON f.kind='review' AND r.review_id=f.event_id
            ORDER BY f.created_at DESC, f.kind DESC, f.event_id DESC""", (digest,)).fetchall()
        mark_likes(conn, digest, events)
        data["events"] = events
    else:
        raise Problem(404, "没有找到这个页面。")
    return data

# HTTP field sets are exact. In particular an actor, author or follower ID cannot be posted.
FORMS = {
    "/collections": ("create", {"name","description"}),
    "/collections/{cid}/edit": ("edit", {"name","description"}),
    "/collections/{cid}/delete": ("delete", {"confirm"}),
    "/collections/{cid}/items": ("add", {"movie","reason"}),
    "/collections/{cid}/items/{movie}/edit": ("reason", {"reason"}),
    "/collections/{cid}/items/{movie}/remove": ("remove", set()),
    "/movies/{movie}/collections": ("save", {"collection","reason"}),
    "/movies/{movie}/collections/new": ("start", {"name","description","reason"}),
    "/movies/{movie}/reviews/{review}/like": ("react", {"op","via"}),
    "/people/{member}/follow": ("connect", {"op","via"}),
}


def require_movie(conn, movie):
    if not conn.execute("SELECT 1 FROM pj2.v_stats WHERE work_type='movie' AND work_id=%s",
                        (movie,)).fetchone():
        raise Problem(404, "电影不存在或已下架。")


def change_collection(conn, digest, kind, ids, fields):
    cid = ids.get("cid")
    if kind in ("create", "edit", "start"):
        name = clean(fields["name"], "豆列名称", 160, single_line=True)
        about = clean(fields["description"], "豆列简介", 2000)
        if kind in ("create", "start"):
            cid = conn.execute("SELECT pj2.create_collection(%s,%s,%s) AS id",
                               (digest, name, about)).fetchone()["id"]
            if kind == "start":
                # Keep the new collection and first item in the same transaction.
                require_movie(conn, ids["movie"])
                reason = clean(fields["reason"], "推荐语", 1000, optional=True)
                conn.execute("SELECT pj2.collection_item(%s,%s,%s,'add',%s)",
                             (digest, cid, ids["movie"], reason))
        else:
            conn.execute("SELECT pj2.edit_collection(%s,%s,%s,%s)", (digest, cid, name, about))
    elif kind == "delete":
        if fields["confirm"] != "yes":
            raise Problem(400, "请确认删除豆列。")
        conn.execute("SELECT pj2.delete_collection(%s,%s)", (digest, cid))
        return "/me?tab=lists"
    else:
        if kind == "save":
            cid = key(fields["collection"])
        movie = key(fields["movie"]) if kind == "add" else ids["movie"]
        require_movie(conn, movie)
        op = {"add":"add", "save":"add", "reason":"edit", "remove":"remove"}[kind]
        reason = clean(fields.get("reason",""), "推荐语", 1000, optional=True)
        conn.execute("SELECT pj2.collection_item(%s,%s,%s,%s,%s)",
                     (digest, cid, movie, op, reason))
    return f"/collections/{cid}"


def connect(conn, digest, target, fields):
    op, via = fields["op"], fields["via"]
    back = {"people": "/people", "following": "/following", "followers": "/followers",
            "user": f"/people/{target}", "feed": "/feed"}
    if op not in ("follow", "unfollow") or via not in back:
        raise Problem(400, "关注操作无效。")
    conn.execute("SELECT pj2.set_follow(%s,%s,%s)", (digest, target, op == "follow"))
    return back[via]


def react(conn, digest, ids, fields):
    movie, review = ids["movie"], ids["review"]
    op, via = fields["op"], fields["via"]
    if op not in ("like", "unlike") or via not in ("movie", "user", "feed"):
        raise Problem(400, "点赞操作无效。")
    # Only a published local review matching this movie may be targeted. External
    # observation identifiers and private client-side assertions are never consulted.
    row = conn.execute("""
        SELECT r.author_id FROM pj2.v_reviews r JOIN pj2.v_stats s USING(work_id)
        WHERE r.review_id=%s AND r.work_id=%s AND s.work_type='movie'
        """, (review, movie)).fetchone()
    if row is None:
        raise Problem(404, "没有找到对应的本站短评。")
    conn.execute("SELECT pj2.interact(%s,%s,%s,NULL)", (digest, op, review))
    if via == "feed":
        return "/feed"
    if via == "user" and row["author_id"]:
        return f"/people/{row['author_id']}"
    return f"/movies/{movie}#local-reviews"


def write(conn, digest, kind, ids, fields):
    try:
        if kind == "connect":
            return connect(conn, digest, ids["member"], fields)
        if kind == "react":
            return react(conn, digest, ids, fields)
        return change_collection(conn, digest, kind, ids, fields)
    except errors.UniqueViolation as exc:
        messages = {"pk_collection_items":"这部电影已在豆列中。", "pk_review_likes":"你已赞过这条短评。",
                    "pk_follows":"你已经关注了这位影友。"}
        if exc.diag.constraint_name in messages:
            raise Problem(409, messages[exc.diag.constraint_name]) from None
        raise
    except errors.InsufficientPrivilege as exc:
        if exc.diag.message_primary == "Not your collection":
            raise Problem(403, "只能管理自己的豆列。") from None
        if exc.diag.message_primary == "No own row":
            raise Problem(409, "你还没有赞过这条短评。") from None
        raise  # Accounts handles an expired session.
    except errors.CheckViolation as exc:
        if exc.diag.constraint_name == "tr_review_likes_guard":
            raise Problem(403, "不能给自己的短评点赞。") from None
        if exc.diag.message_primary == "Invalid follow request":
            raise Problem(403, "不能关注自己。") from None
        if exc.diag.message_primary in ("Unavailable account", "Unavailable work", "Unavailable"):
            raise Problem(404, "相关记录已不可用。") from None
        raise
    except (errors.NoDataFound, errors.ForeignKeyViolation):
        raise Problem(404, "相关记录已不存在，请刷新后重试。") from None
