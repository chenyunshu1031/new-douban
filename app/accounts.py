"""Parameterized calls through the two S2 service roles, never through raw account tables."""
from contextlib import contextmanager
from threading import Lock

from psycopg import errors
from psycopg.pq import TransactionStatus

from . import activity, catalog, community

from .security import HASHER, LIFETIME, new_token, password_matches, session_digest


class DuplicateUser(Exception):
    pass


class InvalidLogin(Exception):
    pass


class InvalidSession(Exception):
    pass


class Accounts:
    def __init__(self, auth, reader, source_id=None, *, database="new_douban_test"):
        if database not in ("new_douban_test", "new_douban_repro"):
            raise ValueError("Unexpected application database")
        self._database = database
        self._source_id = source_id
        self._auth = auth
        self._reader = reader
        self._auth_lock = Lock()
        self._read_lock = Lock()

    @contextmanager
    def _transaction(self, *, auth=False, snapshot=False, lock_session=False):
        conn, lock, role = ((self._auth, self._auth_lock, "pj2_auth_writer") if auth
                            else (self._reader, self._read_lock, "pj2_app"))
        # A connection may serve multiple worker threads. Keep whole transactions together.
        with lock, self._scope(conn, snapshot, lock_session):
            identity = conn.execute("SELECT current_user AS actor, session_user AS login, "
                                    "current_database() AS db").fetchone()
            if identity != {"actor": role, "login": role, "db": self._database}:
                raise ConnectionError("Unexpected database identity")
            try:
                yield conn
            except errors.InsufficientPrivilege as exc:
                if exc.diag.message_primary == "Invalid session":
                    raise InvalidSession from None
                raise

    @staticmethod
    @contextmanager
    def _scope(conn, snapshot, lock_session):
        # A test may already own an outer transaction. Never alter its transaction mode.
        fresh = snapshot and conn.info.transaction_status == TransactionStatus.IDLE
        with conn.transaction():
            if fresh and lock_session:
                # pj2.actor verifies a live session with FOR SHARE. It cannot run READ ONLY.
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            elif fresh:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield

    def viewer(self, digest):
        # me() locks the session briefly. Keep this separate from the read-only catalog snapshot.
        with self._transaction() as conn:
            return conn.execute("SELECT nickname FROM pj2.me(%s)", (digest,)).fetchone()

    def browse(self, filters, *, home=False):
        with self._transaction(snapshot=True) as conn:
            return catalog.browse(conn, self._source_id, filters, home=home)

    def ranking(self):
        with self._transaction(snapshot=True) as conn:
            return catalog.ranking(conn)

    def movie(self, work_id, review_page, digest=None):
        with self._transaction(snapshot=True, lock_session=digest is not None) as conn:
            result = catalog.detail(conn, self._source_id, work_id, review_page)
            if result and digest is not None:
                result["person"] = conn.execute("""
                    SELECT m.user_id, m.nickname, r.status, r.stars::integer, r.review_id, r.body
                    FROM pj2.me(%s) m LEFT JOIN pj2.my_records(%s) r ON r.work_id=%s
                    """, (digest, digest, work_id)).fetchone()
                result["choices"] = community.choices(conn, result["person"]["user_id"], work_id)
                community.mark_likes(conn, digest, result["local_reviews"])
            return result

    def social(self, digest, section, target=None):
        with self._transaction(snapshot=True, lock_session=digest is not None) as conn:
            return community.read(conn, digest, section, target)

    def social_change(self, digest, kind, ids, fields):
        with self._transaction() as conn:
            return community.write(conn, digest, kind, ids, fields)

    def reactions(self, digest, ids):
        with self._transaction(snapshot=True, lock_session=digest is not None) as conn:
            return community.like_counts(conn, digest, ids)

    def change(self, digest, work_id, op, value):
        with self._transaction() as conn:
            activity.apply(conn, digest, work_id, op, value)

    @staticmethod
    def _issue(conn, user_id):
        token = new_token()
        conn.execute("""SELECT pj2.issue_session(%s, %s,
                      statement_timestamp() + %s * interval '1 second')""",
                     (user_id, session_digest(token), LIFETIME))
        return token

    def register(self, key, name, password):
        encoded = HASHER.hash(password)
        try:
            with self._transaction(auth=True) as conn:
                uid = conn.execute("SELECT pj2.register_account(%s,%s,%s) AS uid",
                                   (key, name, encoded)).fetchone()["uid"]
                # If issuance fails, the new user is rolled back as well.
                return self._issue(conn, uid)
        except errors.UniqueViolation as exc:
            if exc.diag.constraint_name == "uq_users":
                raise DuplicateUser from None
            raise

    def login(self, key, password):
        with self._transaction(auth=True) as conn:
            account = conn.execute("SELECT uid, ph FROM pj2.login_lookup(%s)", (key,)).fetchone()
        if not password_matches(account["ph"] if account else None, password):
            raise InvalidLogin
        try:
            with self._transaction(auth=True) as conn:
                # guard_session rechecks the enabled flag under a row lock.
                return self._issue(conn, account["uid"])
        except errors.CheckViolation as exc:
            if exc.diag.constraint_name == "tr_sessions_guard":
                raise InvalidLogin from None
            raise

    def logout(self, digest, every_device=False):
        with self._transaction(auth=True) as conn:
            conn.execute("SELECT pj2.logout(%s,%s)", (digest, every_device))

    def profile(self, digest):
        with self._transaction(snapshot=True, lock_session=True) as conn:
            person = conn.execute("SELECT * FROM pj2.me(%s)", (digest,)).fetchone()
            records = conn.execute("""
                SELECT r.*, w.release_value, v.likes
                FROM pj2.my_records(%s) r JOIN pj2.v_stats w USING(work_id)
                LEFT JOIN pj2.v_reviews v ON r.review_id=v.review_id
                ORDER BY r.work_id DESC
                """, (digest,)).fetchall()
            lists = community.library(conn, person["user_id"])
            links = community.network(conn, digest)
            person["following"] = sum(r["direction"] == "following" for r in links)
            person["followers"] = len(links) - person["following"]
        return person, records, lists
