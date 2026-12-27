"""Interactive pg14 check for pj2_dev on the local postgres maintenance database."""

import os
import sys
import warnings
from getpass import GetPassWarning, getpass

import psycopg
from psycopg.rows import dict_row

HOST = "127.0.0.1"
PORT = 5432
DATABASE = "postgres"
USER = "pj2_dev"

CHECK = """
SELECT current_setting('server_version') AS version,
       current_setting('server_version_num')::integer AS version_num,
       current_setting('transaction_read_only') = 'on' AS read_only,
       current_setting('server_encoding') AS encoding,
       current_database() AS db, current_user AS actor, session_user AS login,
       host(inet_server_addr()) AS address, inet_server_port() AS port,
       r.rolsuper, r.rolcreatedb, r.rolcreaterole, r.rolreplication, r.rolbypassrls
FROM pg_catalog.pg_roles AS r WHERE r.rolname=current_user
"""


def probe(password: str) -> dict:
    if not password:
        raise ValueError("Empty password")
    with psycopg.connect(
        host=HOST, hostaddr=HOST, port=PORT, dbname=DATABASE, user=USER,
        password=password, passfile=os.devnull, connect_timeout=5,
        application_name="pj2_readonly_check",
        options="-c default_transaction_read_only=on -c search_path=pg_catalog "
                "-c statement_timeout=5000 -c lock_timeout=1500",
        autocommit=True, row_factory=dict_row, prepare_threshold=None,
    ) as conn:
        with conn.transaction(force_rollback=True):
            conn.execute("SET TRANSACTION READ ONLY")
            row = conn.execute(CHECK).fetchone()
            if not row or not (
                row["read_only"] is True
                and row["db"] == DATABASE and row["actor"] == row["login"] == USER
                and row["address"] == HOST and row["port"] == PORT
                and 140000 <= row["version_num"] < 150000
            ):
                raise ValueError("Unexpected connection")
            return row


def main() -> int:
    print(f"只读检查目标 {USER}@{HOST}:{PORT}/{DATABASE}（PostgreSQL 14）")
    if len(sys.argv) > 1:
        print("无需提供参数。仅在本机交互提示中输入密码。")
        return 0 if sys.argv[1:] in (["-h"], ["--help"]) else 2
    if not sys.stdin.isatty():
        print("需要交互式终端，拒绝从重定向输入读取密码。")
        return 2
    # Only affects this short-lived process. Never consume inherited PG service/credential options.
    for key in list(os.environ):
        if key.startswith("PG") or key == "SSLKEYLOGFILE":
            os.environ.pop(key, None)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            result = probe(getpass("确认维护库后输入密码（不回显，Ctrl+C 取消）: "))
    except (KeyboardInterrupt, EOFError, GetPassWarning, OSError):
        print("\n认证已取消或无法安全读取密码。")
        return 2
    except ValueError:
        print("密码为空或目标、身份、版本、只读状态不符合预期，已停止。")
        return 2
    except psycopg.Error as exc:
        print(f"连接或只读查询失败，SQLSTATE {exc.sqlstate or '不可用'}。请在本机核对认证和连接条件。")
        return 1

    print(f"只读查询成功，事务已回滚。PostgreSQL {result['version']}，编码 {result['encoding']}。")
    flags = ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls")
    print(" ".join(f"{name}={result[name]}" for name in flags))
    if any(result[name] for name in flags):
        print("该账号有管理属性，请勿直接用作应用账号。")
    print("本次只验证维护库连接，未检查项目库对象权限。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
