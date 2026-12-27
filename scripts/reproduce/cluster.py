"""Own only a freshly initialized private cluster, never accept an existing DB URL."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess

import psycopg
from psycopg.rows import dict_row
from psycopg import sql

from ..movie_io import require

HOST = "127.0.0.1"
DB = "new_douban_repro"
MARK = "PJ2:S10:REPRO:v1"
RELEASE = "PJ2:24:R2:1"
ROLES = ("pj2_owner", "pj2_guard", "pj2_app", "pj2_auth_writer", "pj2_ingest", "pj2_admin")


def scrub():
    for k in tuple(os.environ):
        if k.upper().startswith("PG") or k.upper() == "SSLKEYLOGFILE":
            del os.environ[k]


def binaries(path):
    ext = ".exe" if os.name == "nt" else ""
    tools = {}
    for name in ("initdb", "pg_ctl", "postgres"):
        cmd = Path(path) / (name + ext) if path else Path(shutil.which(name) or "")
        require(cmd.is_file(), "PostgreSQL 14 binaries missing, pass --pg-bin")
        tools[name] = cmd.resolve()
        version = subprocess.check_output([cmd, "--version"], stderr=subprocess.STDOUT)
        require(re.search(rb"\b14\.\d+\b", version), "PostgreSQL 14.x required")
    require(len({p.parent for p in tools.values()}) == 1, "mixed PostgreSQL bin directories")
    return tools


def ports(db_port, web_port):
    require(db_port != web_port and 5432 not in (db_port, web_port), "reserved or overlapping ports")
    for port in (db_port, web_port):
        require(1024 <= port <= 65535, "invalid port")
        with socket.socket() as sock:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((HOST, port))


def private_dir(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=False)
    if os.name == "nt":
        sid = re.search(rb"S-1-[0-9-]+", subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"]))
        require(sid is not None, "cannot identify local user")
        subprocess.run(["icacls", str(home), "/inheritance:r", "/grant:r",
                        "*" + sid[0].decode("ascii") + ":(OI)(CI)F"],
                       stdout=subprocess.DEVNULL, check=True)


@dataclass(frozen=True)
class Cluster:
    home: Path
    port: int
    tools: dict

    @property
    def identity(self):
        return self.home / "identity.json"

    def command(self, *args):
        with (self.home / "control.log").open("ab") as out:
            proc = subprocess.run([self.tools[args[0]], *args[1:]], cwd=self.home, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=out)
        require(proc.returncode == 0, args[0] + " failed, see private control.log")

    def initialize(self):
        private_dir(self.home)
        # Only a one-time random bootstrap value reaches initdb. Never write the user's password.
        token = secrets.token_urlsafe(36)
        temp = self.home / "bootstrap.tmp"
        try:
            with temp.open("x", encoding="ascii") as f:
                f.write(token + "\n")
            self.command("initdb", "-D", "pgdata", "-U", "postgres", "-E", "UTF8", "--locale=C",
                         "--auth=scram-sha-256", "--pwfile=bootstrap.tmp")
        finally:
            temp.unlink(missing_ok=True)
        with (self.home / "pgdata/postgresql.conf").open("a", encoding="ascii") as config:
            config.write(f"\nlisten_addresses='127.0.0.1'\nport={self.port}\n"
                         "unix_socket_directories=''\npassword_encryption='scram-sha-256'\n"
                         "log_statement='none'\nlog_min_error_statement=panic\n"
                         "log_parameter_max_length_on_error=0\n")
        return token

    def stamp(self):
        value = json.loads(self.identity.read_text(encoding="ascii"))
        require(value["marker"] == MARK and value["port"] == self.port
                and value["home"] == str(self.home) and value["system_id"].isdigit(), "wrong cluster stamp")
        return value

    @contextmanager
    def running(self, fresh):
        if not fresh:
            self.stamp()
        data = self.home / "pgdata"
        require(data.resolve() == data and (data/"PG_VERSION").read_text().strip() == "14"
                and not (data/"postmaster.pid").exists(), "not a stopped dedicated PG14 cluster")
        self.command("pg_ctl", "-D", "pgdata", "-l", "server.log", "-w", "-t", "40", "start")
        try:
            yield
        finally:
            self.command("pg_ctl", "-D", "pgdata", "-m", "fast", "-w", "-t", "40", "stop")

    def guard(self, conn, dbname=DB, initial=False):
        row = conn.execute("""
            SELECT current_database() db, current_user actor, session_user login,
                   host(inet_server_addr()) address, inet_server_port() port,
                   current_setting('server_version_num')::int version,
                   current_setting('server_encoding') enc, textsend(current_setting('data_directory')) path,
                   current_setting('listen_addresses') listeners, pg_is_in_recovery() replica,
                   (pg_control_system()).system_identifier::text sysid,
                   pg_get_userbyid(datdba) owner, shobj_description(oid,'pg_database') marker
            FROM pg_database WHERE datname=current_database()""").fetchone()
        # PG14 on Windows can report data_directory in the OS code page even on UTF8 databases.
        try:
            directory = row["path"].decode("utf-8")
        except UnicodeDecodeError:
            if os.name != "nt":
                raise
            directory = row["path"].decode("mbcs")
        require(row["db"] == dbname and row["actor"] == row["login"] == row["owner"] == "postgres",
                "wrong database identity")
        require(row["address"] == row["listeners"] == HOST and row["port"] == self.port,
                "wrong loopback endpoint")
        require(140000 <= row["version"] < 150000 and row["enc"] == "UTF8" and not row["replica"],
                "wrong PostgreSQL release or encoding")
        require(Path(directory).resolve() == self.home / "pgdata", "wrong data directory")
        if initial:
            require(dbname == "postgres" and not self.identity.exists(), "not a fresh installation")
            with self.identity.open("x", encoding="ascii") as out:
                json.dump(dict(marker=MARK, system_id=row["sysid"], port=self.port, home=str(self.home)), out)
        else:
            require(row["sysid"] == self.stamp()["system_id"] and row["marker"] == MARK
                    and dbname == DB, "wrong cluster identity or database")
        return row["version"]

    @contextmanager
    def connect(self, secret, *, initial=False):
        name = "postgres" if initial else DB
        with psycopg.connect(hostaddr=HOST, host=HOST, port=self.port, user="postgres", dbname=name,
                             password=secret, sslmode="disable", gssencmode="disable", passfile=os.devnull,
                             connect_timeout=5, prepare_threshold=None, row_factory=dict_row, autocommit=True,
                             options="-c search_path=pg_catalog,pg_temp -c lock_timeout=4000 "
                                     "-c statement_timeout=60000",
                             application_name="pj2_s10") as conn:
            self.guard(conn, name, initial)
            yield conn

    def provision(self, token, password):
        with self.connect(token, initial=True) as conn:
            require(not conn.execute("""SELECT 1 FROM pg_database WHERE NOT datistemplate AND datname<>'postgres'
                UNION ALL SELECT 1 FROM pg_roles WHERE rolname !~ '^pg_' AND rolname<>'postgres'""").fetchone(),
                    "nonempty instance")
            conn.execute("CREATE DATABASE new_douban_repro TEMPLATE template0 ALLOW_CONNECTIONS false")
            with conn.transaction():
                conn.execute("REVOKE ALL ON DATABASE new_douban_repro FROM PUBLIC")
                conn.execute(sql.SQL("COMMENT ON DATABASE new_douban_repro IS {}").format(sql.Literal(MARK)))
                for role in ROLES:
                    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
                                         "NOCREATEROLE NOREPLICATION NOBYPASSRLS").format(sql.Identifier(role)))
                conn.execute("ALTER DATABASE new_douban_repro ALLOW_CONNECTIONS true")
                verifier = conn.pgconn.encrypt_password(password.encode(), b"postgres", b"scram-sha-256")
                conn.execute(sql.SQL("ALTER ROLE postgres PASSWORD {}").format(sql.Literal(verifier.decode())))
