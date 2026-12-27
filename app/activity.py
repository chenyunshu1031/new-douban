"""Movie actions. Actor and ownership are resolved inside PostgreSQL from the session."""
import unicodedata

from psycopg import errors

STATUS = {"want": "想看", "doing": "在看", "done": "看过"}
REVIEW_LIMIT = 4000
MESSAGES = {
    "status": "已更新观影状态", "clear": "已取消标记",
    "rate": "已保存评分", "rerate": "已更新评分", "unrate": "已删除评分",
    "review": "短评已发表", "edit": "短评已更新", "erase": "短评已删除",
}


class UnavailableMovie(Exception):
    pass


class NoOwnRecord(Exception):
    pass


class DuplicateRecord(Exception):
    pass


def validate(op, value):
    if op == "status" and value in STATUS:
        return value
    if op in ("clear", "unrate", "erase") and value == "":
        return None
    if op in ("rate", "rerate"):
        if value not in ("1", "2", "3", "4", "5"):
            raise ValueError("评分须为 1 到 5 的整数。")
        return value
    if op in ("review", "edit"):
        body = value.replace("\r\n", "\n").replace("\r", "\n").strip()
        if (not 1 <= len(body) <= REVIEW_LIMIT
                or any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cs"} for c in body)
                or not any(not c.isspace() and unicodedata.category(c) != "Cf" for c in body)):
            raise ValueError("短评须有实际内容，最多 4000 个字符。")
        return body
    raise ValueError("请选择有效的观影操作。")


def apply(conn, digest, work_id, op, value):
    # Do not expose the other operations of pj2.interact through this route.
    data = validate(op, value)
    if not conn.execute("""
            SELECT 1 FROM pj2.v_stats WHERE work_id=%s AND work_type='movie'
            """, (work_id,)).fetchone():
        raise UnavailableMovie
    try:
        if op in ("status", "clear"):
            conn.execute("SELECT pj2.set_status(%s,%s,%s)", (digest, work_id, data))
        else:
            conn.execute("SELECT pj2.interact(%s,%s,%s,%s)", (digest, op, work_id, data))
    except errors.UniqueViolation as exc:
        if exc.diag.constraint_name in {"uq_ratings", "uq_reviews"}:
            raise DuplicateRecord from None
        raise
    except errors.InsufficientPrivilege as exc:
        if exc.diag.message_primary == "No own row":
            raise NoOwnRecord from None
        raise  # Let Accounts translate an expired session.
    except errors.CheckViolation as exc:
        if exc.diag.message_primary in {"Unavailable", "Unavailable work"}:
            raise UnavailableMovie from None
        raise
