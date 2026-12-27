"""Local S4 bootstrap. Only pre-checked, role-bound sessions go to the app."""
from contextlib import contextmanager, ExitStack
from getpass import GetPassWarning, getpass
import os
import sys
import warnings

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.accounts import Accounts
from .movie_io import REAL
from .movie_db import CHECK, DB, EXPECTED, HOST, PORT

AUTH, READER = "pj2_auth_writer", "pj2_app"
ROLES = (AUTH, READER)


def password_prompt(stage="S4", *, dialog=False):
    if not sys.stdin.isatty():
        raise ValueError("interactive_console_required")
    for name in list(os.environ):
        if name.startswith("PG") or name == "SSLKEYLOGFILE":
            os.environ.pop(name, None)
    print(f"PJ2 {stage} | {HOST}:{PORT}/{DB} | 本机课程测试", flush=True)
    if dialog:
        # Optional local input for Windows consoles with IME or focus issues.
        from tkinter import Tk, ttk
        root = Tk()
        root.title(f"PJ2 {stage} · PostgreSQL 本机认证")
        root.attributes("-topmost", True)
        root.resizable(False, False)
        box = ttk.Frame(root, padding=22)
        box.pack()
        ttk.Label(box, text=f"{HOST}:{PORT} / {DB}").pack(anchor="w")
        ttk.Label(box, text="请输入本机数据库管理员 postgres 密码").pack(anchor="w", pady=8)
        entry = ttk.Entry(box, show="●", width=43, exportselection=False)
        entry.pack(fill="x")
        value = None

        def accept(event=None):
            nonlocal value
            value = entry.get()
            if value:
                root.destroy()

        ttk.Button(box, text="连接并继续", command=accept).pack(anchor="e", pady=(14, 0))
        root.bind("<Return>", accept)
        root.bind("<Escape>", lambda _: root.destroy())
        root.eval("tk::PlaceWindow . center")
        root.after(150, entry.focus_force)
        root.mainloop()
        if not value:
            raise EOFError
        return value
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        value = getpass("请在此输入本机 postgres 密码并回车（不回显） > ")
    if not value:
        raise ValueError("empty_password")
    return value


def guard(conn):
    row = conn.execute(CHECK, (list(ROLES),)).fetchone()
    if row != EXPECTED | {"roles": len(ROLES)}:
        raise RuntimeError("wrong_target")
    if not conn.execute("""
        SELECT pg_get_userbyid(nspowner)='pj2_owner' AS ok FROM pg_namespace
        WHERE nspname='pj2'""").fetchone()["ok"]:
        raise RuntimeError("wrong_schema_owner")


@contextmanager
def local_connection(password):
    with psycopg.connect(
        host=HOST, hostaddr=HOST, port=PORT, dbname=DB, user="postgres", password=password,
        passfile=os.devnull, sslmode="disable", gssencmode="disable", connect_timeout=5,
        application_name="pj2_s4", autocommit=True, row_factory=dict_row, prepare_threshold=None,
        options="-c search_path=pg_catalog,pg_temp -c statement_timeout=8000 -c lock_timeout=2500",
    ) as conn:
        del password
        guard(conn)
        conn.execute("SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ COMMITTED")
        yield conn


def douban_source(conn):
    # v_reference exposes numeric IDs only. Resolve the source once at startup, never
    # from an HTTP parameter. A disabled or absent source stays invisible.
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL SESSION AUTHORIZATION pj2_admin")
        row = conn.execute("SELECT source_id FROM pj2.sources WHERE source_code=%s AND permitted",
                           (REAL,)).fetchone()
    return row["source_id"] if row else None


@contextmanager
def services(password):
    # SET SESSION (not LOCAL) survives commit. Do this once, before accepting any HTTP input.
    with ExitStack() as stack:
        handles = []
        for name in ROLES:
            conn = stack.enter_context(local_connection(password))
            if name == READER:
                source_id = douban_source(conn)
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(name)))
            check = conn.execute("""
                SELECT current_user AS actor, session_user AS login,
                       current_setting('is_superuser') AS elevated,
                       has_function_privilege(current_user,'pj2.issue_session(bigint,bytea,timestamptz)',
                                              'EXECUTE') AS can_issue,
                       has_function_privilege(current_user,'pj2.me(bytea)','EXECUTE') AS can_read
            """).fetchone()
            if check != dict(actor=name, login=name, elevated="off", can_issue=name == AUTH,
                             can_read=name == READER):
                raise RuntimeError("wrong_service_role")
            handles.append(conn)
        del password
        yield Accounts(*handles, source_id=source_id)
