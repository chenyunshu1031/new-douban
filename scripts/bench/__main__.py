"""Run from the repository root: python -m scripts.bench --create"""
import argparse
from datetime import datetime
import gzip
import os
import traceback
import sys

import psycopg

from ..movie_io import PROJECT
from .database import connect, check, prepare, snapshot, DB
from .cases import SIZES, GROUPS, WRITE, ROUNDS, queries
from .measure import sample, verify, freshness, encode


def password_prompt(retry=False):
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk()
    root.title('PJ2 S9 · PostgreSQL 本机认证')
    root.attributes('-topmost', True)
    if retry:
        ttk.Label(root, text='连接失败。请检查输入法和大小写，或按 Esc 结束。', foreground='#942000').pack(pady=10)
    ttk.Label(root, text='127.0.0.1:5432  /  postgres → new_douban_bench\n仅用于独立合成实验。请输入本机 postgres 密码。').pack(padx=26,pady=14)
    entry = ttk.Entry(root, show='●', width=44, exportselection=False)
    entry.pack()
    value = None

    def accept(*_):
        nonlocal value
        if entry.get():
            value = entry.get()
            root.destroy()
    ttk.Button(root, text='连接并运行实验', command=accept).pack(pady=14)
    root.bind('<Return>', accept)
    root.bind('<Escape>', lambda _: root.destroy())
    root.eval('tk::PlaceWindow . center')
    root.after(150, entry.focus_force)
    root.mainloop()
    if not value:
        raise SystemExit('cancelled')
    return value


def run(out, log, create):
    def save(name, value):
        (out/name).write_text(encode(value)+'\n',encoding='utf8')
    for attempt in range(2):
        try:
            connection = connect(password_prompt(attempt > 0), create)
            break
        except psycopg.OperationalError as err:
            if attempt or err.sqlstate:
                raise
            log('connection failed, waiting for one local retry')
    with connection as db:
        log('authenticated ' + DB)
        settings = db.execute("""SELECT name,setting,unit FROM pg_settings WHERE name IN
            ('server_version','max_parallel_workers_per_gather','jit','work_mem','shared_buffers',
             'block_size','random_page_cost','seq_page_cost','default_statistics_target','TimeZone',
             'effective_cache_size','track_io_timing','lc_collate','synchronous_commit') ORDER BY name""").fetchall()
        save('environment.json',dict(db=DB,python=sys.version,psycopg=psycopg.__version__,
             settings=settings,rounds=ROUNDS,synthetic=True))
        prepare(db, log)
        with gzip.open(out/'plans.jsonl.gz','wt',encoding='utf8') as plans:
            for n in SIZES:
                before, checks, refs = {}, {}, {}
                for g in GROUPS:
                    before[g] = snapshot(db,n,g)
                    check(before[g]['sha256']==before['base']['sha256'], 'different_inputs')
                    checks[g] = verify(db,n,g,refs)
                    log(f'{n} {g} input and results verified')
                save(f'inputs-{n}.json',before)
                save(f'checks-{n}.json',checks)
                save(f'queries-{n}.json',queries(n,'project') | WRITE)
                sample(db,n,plans,log)
                save(f'freshness-{n}.json',freshness(db,n))
                after = {g:snapshot(db,n,g,False)['sha256'] for g in GROUPS}
                save(f'after-{n}.json',after)
                check(all(after[g]==before[g]['sha256'] for g in GROUPS),'residue')
                log(f'{n} rollback and full row hashes verified')
        log('PASS')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--create',action='store_true',help='create only if absent')
    args = parser.parse_args()
    for name in tuple(os.environ):
        if name.upper().startswith('PG') or name.upper()=='SSLKEYLOGFILE':
            del os.environ[name]
    out = PROJECT/'02_实验过程与证据'/'S9'/datetime.now().strftime('run-%Y%m%d-%H%M%S-%f')
    out.mkdir(parents=True)

    def log(msg):
        with (out/'run.log').open('a',encoding='utf8') as handle:
            print(datetime.now().isoformat(timespec='seconds'),msg,file=handle,flush=True)
    log('waiting for local authentication')
    try:
        run(out, log, args.create)
    except Exception as exc:
        log('FAIL ' + type(exc).__name__ + ' ' + str(getattr(exc,'sqlstate',None)))
        for frame in traceback.extract_tb(exc.__traceback__):
            log(f'{frame.name} line {frame.lineno}')
        if isinstance(exc,ValueError):
            log(str(exc)[:120])
        if isinstance(exc,psycopg.Error) and exc.sqlstate and not exc.sqlstate.startswith('28'):
            log((exc.diag.message_primary or '')[:180])
        sys.exit(1)


if __name__ == '__main__':
    main()
