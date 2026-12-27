"""S10 independent setup, restart and end-to-end verification."""
import argparse
import asyncio
import getpass
import secrets
import sys
import traceback
import warnings
from pathlib import Path

import psycopg

from ..movie_io import read, require
from ..prepare_top250 import batches
from .cluster import Cluster, DB, HOST, binaries, ports, scrub
from .install import install, import_sample, services
from .checks import live, server, seven


def password(new):
    require(sys.stdin.isatty(), "use an interactive terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass("独立实例管理员密码（与原数据库无关）> ")
        require(len(value.strip()) >= 14 and value.isascii() and value.isprintable(),
                "use 14+ printable ASCII characters")
        if new:
            require(value == getpass.getpass("再次确认新密码 > "), "password confirmation mismatch")
    return value


def initialize(cluster, secret, parts):
    token = cluster.initialize()
    with cluster.running(True):
        cluster.provision(token, secret)
        del token
        with cluster.connect(secret) as db:
            print(f"PASS fresh_cluster db={DB} PostgreSQL={db.info.server_version} "
                  f"port={cluster.port} system_id_and_path=checked SCRAM=true")
            install(cluster,db)
            import_sample(cluster,db,parts)
    print("PASS committed and stopped independent PostgreSQL")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("create","serve","verify"))
    parser.add_argument("--pg-bin",type=Path,help="PostgreSQL 14 bin, defaults to PATH")
    parser.add_argument("--state",type=Path,help="private local directory, must be new for create/verify")
    parser.add_argument("--sample",type=Path,default=Path("data/sample/movies.douban.clean.json"))
    parser.add_argument("--db-port",type=int,default=55432)
    parser.add_argument("--web-port",type=int,default=18012)
    args=parser.parse_args()
    scrub()
    check=args.action=="verify"
    create=args.action!="serve"
    home=args.state or Path(".pj2-verify-"+secrets.token_hex(5) if check else ".pj2-local")
    require(not str(home).startswith(("//",chr(92)*2)), "use local private storage")
    home=home.resolve()
    require(not create or not home.exists(),"refusing to overwrite data, use serve or a fresh --state")
    ports(args.db_port,args.web_port)
    if create:
        require(args.sample.is_file(),"supply the private movies.douban.clean.json with --sample")
        parts=batches(read(args.sample))
    cluster=Cluster(home,args.db_port,binaries(args.pg_bin))
    if not create:
        cluster.stamp()
    secret=secrets.token_urlsafe(36) if check else password(create)
    if create:
        print("START private state",home.name)
        initialize(cluster,secret,parts)
        if not check:
            print("PJ2_CREATE_OK  Run serve to start the site.")
            return
    with cluster.running(False):
        with services(cluster,secret) as store:
            if check:
                with cluster.connect(secret) as db:
                    print("PASS restart from disk, role checks and SQL release validation")
                    asyncio.run(seven(cluster,db,store))
                asyncio.run(live(store,args.web_port))
            else:
                del secret
                print(f"http://{HOST}:{args.web_port}/   Ctrl+C to stop")
                server(store,args.web_port).run()
    if check:
        print("PJ2_S10_OK  7/7  private PostgreSQL and Uvicorn stopped")


if __name__=="__main__":
    try:
        main()
    except (KeyboardInterrupt,EOFError):
        sys.exit(130)
    except Exception as exc:
        # No DSNs, exception payloads, SQL parameters or passwords in evidence.
        print("FAIL",type(exc).__name__,getattr(exc,"sqlstate",None) or "")
        if type(exc) in (ValueError,RuntimeError) and len(str(exc))<100:
            print(str(exc))
        if isinstance(exc,OSError):
            print("OS error",exc.errno)
        if isinstance(exc,psycopg.OperationalError):
            print("Check local password, port, state path and private control.log.")
        for frame in traceback.extract_tb(exc.__traceback__)[-6:]:
            print(Path(frame.filename).name,frame.name,frame.lineno)
        sys.exit(1)
