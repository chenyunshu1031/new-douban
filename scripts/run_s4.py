"""Shared local launcher. No database secrets in arguments, files or HTTP."""
import argparse
import asyncio
from datetime import datetime
from getpass import GetPassWarning
from pathlib import Path
import socket
import sys
import traceback

import psycopg
import uvicorn

from app.main import create_app, HOST, PORT, ORIGIN
from .s4_db import password_prompt, services


def connection_hint(exc):
    """Return a fixed diagnostic only. libpq may omit SQLSTATE during startup."""
    text = str(exc).casefold()
    if "pg_hba.conf" in text:
        return "access_rule", "服务器拒绝连接，请核对本机访问规则。"
    if exc.sqlstate == "28P01" or ("password" in text and "认证" in text and "失败" in text) or any(
            s in text for s in ("password authentication failed", "密码认证失败", "口令认证失败",
                              "密码验证失败", "password 验证失败")):
        return "authentication", "服务器拒绝了认证。请使用本机 PostgreSQL 的 postgres 账号密码。"
    if "password" in text:
        return "password", "驱动报告密码相关错误。请检查当前输入法和 postgres 账号密码。"
    if "timeout" in text or "超时" in text:
        return "timeout", "本机数据库连接超时。"
    if "refused" in text or "拒绝连接" in text:
        return "refused", "本机端口拒绝连接。"
    return "connection", "未能建立 PostgreSQL 连接，驱动未返回可识别的错误类别。"


def main(stage="S4"):
    catalog = stage in {"S5", "S6", "S7", "S8"}
    parser = argparse.ArgumentParser(description="只连接 new_douban_test 的本机新豆瓣服务")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--verify", action="store_true",
                       help="全站及跨品类实测后回滚并退出" if stage == "S8" else
                            "社区实测后退出，默认全部回滚" if stage == "S7" else
                            "片库实测后回滚并退出" if catalog else "账号实测后退出，仅清理本次生成的两组账号及会话")
    group.add_argument("--verify-and-serve", action="store_true", help="自动测试通过并清理后启动网页")
    parser.add_argument("--evidence", action="store_true", help="在课程仓库外写入本轮测试标记")
    if catalog:
        parser.add_argument("--browser", action="store_true", help="实库验证期间附加隔离 Edge 浏览器测试")
    if stage == "S7":
        parser.add_argument("--install-s7", action="store_true",
                            help="仅经授权时，为旧版测试库补两个社区函数及最小权限")
        parser.add_argument("--concurrency", action="store_true",
                            help="仅经单独授权时，临时提交并精确清理两组并发测试记录")
    if stage == "S8":
        parser.add_argument("--dialog", action="store_true", help="在本机置顶掩码窗口输入数据库密码")
    args = parser.parse_args()
    verify = args.verify or args.verify_and_serve
    if catalog and args.browser and not verify:
        parser.error("--browser 需要 --verify 或 --verify-and-serve")
    if stage == "S7" and args.concurrency and not verify:
        parser.error("--concurrency 需要 --verify 或 --verify-and-serve")
    evidence = None
    if args.evidence:
        folder = Path(__file__).resolve().parents[3] / "02_实验过程与证据" / stage
        if not folder.parent.is_dir():
            parser.error("未找到课程证据目录。独立运行时请省略 --evidence。")
        folder.mkdir(exist_ok=True)
        evidence = folder / f"{stage.lower()}-{datetime.now():%Y%m%d-%H%M%S-%f}.log"
        evidence.touch(exist_ok=False)

    def log(line):
        print(line, flush=True)
        if evidence:
            with evidence.open("a", encoding="utf-8") as out:
                out.write(line + "\n")

    try:
        log(f"PJ2 {stage} | new_douban_test | " + ("自动测试" if verify else "本地网页"))
        if not args.verify or (stage == "S5" and args.browser):
            with socket.socket() as probe:
                probe.bind((HOST, PORT))
        password = password_prompt(stage, dialog=stage == "S8" and args.dialog)
        if stage == "S8":
            from .s7_db import prepare
            while True:
                try:
                    prepare(password, log)
                    break
                except psycopg.OperationalError as exc:
                    reason, hint = connection_hint(exc)
                    del password
                    log("S8_CONNECT_FAILED category=" + reason)
                    print(hint, flush=True)
                    if reason not in ("authentication", "password", "connection"):
                        raise
                    print("可以在下一个密码提示处重新输入。若要取消，请按 Ctrl+C。", flush=True)
                    password = password_prompt(stage, dialog=args.dialog)
            if verify:
                from .verify_s8 import verify as verify_site
                asyncio.run(verify_site(password, log, edge=args.browser, shots=args.evidence),
                            loop_factory=asyncio.SelectorEventLoop)
        elif stage == "S7":
            from .s7_db import prepare
            prepare(password, log, apply=args.install_s7)
            if verify:
                from .verify_s7 import verify as verify_community
                asyncio.run(verify_community(password, log, edge=args.browser, shots=args.evidence,
                                            concurrent=args.concurrency),
                            loop_factory=asyncio.SelectorEventLoop)
        elif verify and stage == "S6":
            from .verify_s6 import verify as verify_interactions
            asyncio.run(verify_interactions(password, log, edge=args.browser, shots=args.evidence),
                        loop_factory=asyncio.SelectorEventLoop)
        elif verify and catalog:
            from .verify_s5 import verify as verify_catalog
            asyncio.run(verify_catalog(password, log, edge=args.browser),
                        loop_factory=asyncio.SelectorEventLoop)
        elif verify:
            from .verify_s4 import verify as integration_test
            asyncio.run(integration_test(password, log))
        if not args.verify:
            with services(password) as store:
                del password
                app = create_app(store)
                log(f"本机网页 {ORIGIN}/  按 Ctrl+C 停止服务。")
                # Browser tab closes can leave a Windows proactor socket pending on shutdown.
                config = uvicorn.Config(app, host=HOST, port=PORT, proxy_headers=False,
                                        access_log=False, log_level="warning", server_header=False,
                                        timeout_graceful_shutdown=5)
                asyncio.run(uvicorn.Server(config).serve(), loop_factory=asyncio.SelectorEventLoop)
            log(f"PJ2_{stage}_STOPPED")
        return 0
    except (KeyboardInterrupt, EOFError, GetPassWarning):
        log(f"PJ2_{stage}_CANCELLED")
        return 2
    except Exception as exc:
        # Do not print SQL parameters, exception text, cookies, credentials or request bodies.
        frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)
                  if Path(f.filename).parent.name in {"app", "scripts"}]
        detail = ""
        if isinstance(exc, psycopg.Error):
            detail = f" sqlstate={exc.sqlstate} constraint={exc.diag.constraint_name}"
        elif isinstance(exc, (RuntimeError, ValueError)) and str(exc).isascii() and str(exc).isidentifier():
            detail = " " + str(exc)
        elif isinstance(exc, OSError):
            detail = f" errno={exc.errno}"
        log(f"FAILED {type(exc).__name__}{detail} at {' '.join(frames)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
