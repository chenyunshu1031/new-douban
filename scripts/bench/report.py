"""Offline inspection and charts for a completed S9 run, no database access."""
import csv
from collections import defaultdict, Counter
import gzip
from html import escape
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys

from .cases import GROUPS, SIZES, queries, WRITE
from .database import check


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def table(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def walk(node):
    yield node
    for child in node.get('Plans',[]):
        yield from walk(child)


def describe(record):
    p = record['plan']
    root = p['Plan']
    nodes = list(walk(root))
    # The top node already includes descendants. Do not add child buffers again.
    return dict(size=record['size'],group=record['group'],query=record['query'],cycle=record['cycle'],
                ms=p['Execution Time'],planning_ms=p['Planning Time'],
                hit=root['Shared Hit Blocks'],disk_read=root['Shared Read Blocks'],
                temp_read=root['Temp Read Blocks'],temp_written=root['Temp Written Blocks'],
                wal_bytes=root['WAL Bytes'],heap_fetches=sum(n.get('Heap Fetches',0) for n in nodes),
                estimated=root['Plan Rows'],actual=root['Actual Rows'],
                sorts=' | '.join(n['Sort Method'] for n in nodes if 'Sort Method' in n),
                path=' → '.join(n['Node Type']+(' '+n['Index Name'] if 'Index Name' in n else
                               ' '+n.get('Relation Name','')).rstrip() for n in nodes))


def summarize(run):
    check((run/'run.log').read_text(encoding='utf8').strip().endswith('PASS'), 'incomplete')
    rounds = read(run/'environment.json')['rounds']
    groups, samples, selected = defaultdict(list), [], {}
    with gzip.open(run/'plans.jsonl.gz','rt',encoding='utf8') as fh:
        for line in fh:
            rec = json.loads(line)
            row = describe(rec)
            key = row['size'],row['group'],row['query']
            groups[key].append((row,rec['plan']))
            samples.append(row)
    check(set(groups)=={(n,g,q) for n in SIZES for g in GROUPS for q in (queries(n,g)|WRITE)},'groups')
    table(run/'samples.csv',samples)
    summary = []
    for key, pairs in sorted(groups.items()):
        check([r['cycle'] for r,_ in pairs]==list(range(rounds+1)), 'cycles')
        data = sorted(pairs[1:],key=lambda p:p[0]['ms'])
        row, p = data[len(data)//2]
        selected[key] = p
        n,g,q = key
        summary.append(dict(size=n,group=g,query=q,repeats=rounds,
            median_ms=median(r['ms'] for r,_ in data),p95_ms=data[ceil(.95*rounds)-1][0]['ms'],
            min_ms=data[0][0]['ms'],max_ms=data[-1][0]['ms'],
            **{k:median(r[k] for r,_ in data) for k in ('planning_ms','hit','disk_read','wal_bytes','heap_fetches')},
            plans=len(Counter(r['path'] for r,_ in data)),median_cycle=row['cycle'],path=row['path']))
    table(run/'summary.csv',summary)
    paths = run/'plans'
    paths.mkdir(exist_ok=True)
    nodes = []
    for (n,g,q),p in selected.items():
        (paths/f'{n}-{g}-{q}.json').write_text(json.dumps(p,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
        for seq,node in enumerate(walk(p['Plan'])):
            nodes.append(dict(size=n,group=g,query=q,seq=seq,**{k:node.get(k,'') for k in (
                'Node Type','Join Type','Strategy','Relation Name','Index Name','Plan Rows','Actual Rows',
                'Actual Loops','Rows Removed by Filter','Heap Fetches','Sort Method','Sort Space Type',
                'Sort Space Used','Shared Hit Blocks','Shared Read Blocks','Temp Written Blocks',
                'WAL Bytes','Actual Total Time')}))
    table(run/'nodes.csv',nodes)
    freshness = []
    space = []
    for n in SIZES:
        inputs = read(run/f'inputs-{n}.json')
        after = read(run/f'after-{n}.json')
        for g in GROUPS:
            check(after[g]==inputs[g]['sha256']==inputs['base']['sha256'],'digest')
            space.append(dict(size=n,group=g,indexes=len(inputs[g]['indexes']),bytes=inputs[g]['bytes'],
                              extra_bytes=inputs[g]['bytes']-inputs['base']['bytes']))
        f = read(run/f'freshness-{n}.json')
        for op in WRITE:
            data = [r for r in f['events'] if r['cycle'] and r['op']==op]
            check(len(data)==rounds and all(r['live']==r['delta']==r['after_refresh']!=r['before_refresh']
                                             for r in data),'trace')
            stats = {}
            for k in data[0]:
                if k.endswith('_ms'):
                    vals=sorted(r[k] for r in data)
                    stats[k]=median(vals)
                    stats['p95_'+k]=vals[ceil(.95*rounds)-1]
            freshness.append(dict(size=n,op=op,**stats,**f['space']))
    table(run/'freshness.csv',freshness)
    table(run/'space.csv',space)
    return summary,space,freshness


LABELS = {'bad_join':'多表直接连接','cross':'跨作品放大','empty':'零票左连接','skew':'单部非等倍',
          'catalog':'目录核对','vote':'普通电影评分','hot_vote':'热门电影评分','reviews':'热门短评前 5',
          'title':'精确片名','contains':'片名子串','tag1':'稀有标签','tag2':'中频标签','tag3':'热门标签',
          'feed':'原动态','feed_top':'分支取前 30','stats':'项目实时视图','cte':'公共表表达式','chart':'高分榜前 10',
          'lateral':'逐作品聚合','array':'目录数组筛选','exists':'标签半连接',
          'insert':'新增 100 票','update':'改分 100 票','delete':'删除 100 票'}
COLORS = ('#687889','#c07434','#117361')
NAMES = ('仅约束','单列','项目')


def figure(path, title, subtitle, panels, note):
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="732" viewBox="0 0 1120 732">',
           '<rect width="1120" height="732" fill="#f5f5ef"/>',
           '<g font-family="Microsoft YaHei, PingFang SC, sans-serif" fill="#153b36">']
    def text(x,y,label,size=16,attr=''):
        out.append(f'<text x="{x}" y="{y}" font-size="{size}" {attr}>{escape(str(label))}</text>')
    text(43,48,title,28,'font-weight="bold"')
    text(43,82,subtitle,16)
    for i,(heading,unit,values) in enumerate(panels):
        x=36+i%2*536
        y=108+i//2*189
        out.append(f'<rect x="{x}" y="{y}" width="514" height="173" rx="12" fill="white"/>')
        text(x+21,y+34,heading,19,'font-weight="bold"')
        text(x+490,y+34,unit,14,'text-anchor="end" fill="#566b66"')
        high=max(v for _,v in values) or 1
        for j,(name,v) in enumerate(values):
            cy=y+70+j*36
            text(x+21,cy,name,15)
            out.append(f'<rect x="{x+138}" y="{cy-12}" width="{260*v/high:.3f}" height="13" rx="2" fill="{COLORS[j]}"/>')
            text(x+490,cy,f'{v:,.3f}',16,'text-anchor="end"')
    text(43,704,note,15)
    out.append('</g></svg>')
    path.write_text('\n'.join(out),encoding='utf8')


def render(run):
    rows,space,fresh=summarize(run)
    validate_joins(run)
    times={(r['size'],r['group'],r['query']):r['median_ms'] for r in rows}
    def panel(key, n=10000):
        return LABELS[key], 'ms', [(name,times[n,g,key]) for name,g in zip(NAMES,GROUPS)]
    note='各面板独立线性刻度，从零起算。数字为 PostgreSQL 执行时间中位数，不含规划、网络传输和页面渲染。'
    figure(run/'indexes.svg','01   索引收益取决于查询方式','10,000 部合成电影    /    同一批数据    /    预热后 11 轮',
           [panel(q) for q in ('vote','reviews','tag1','tag3','title','contains')],note)
    def compare(name,keys):
        return name,'ms',[(LABELS[k],times[10000,'project',k]) for k in keys]
    figure(run/'shapes.svg','02   相同结果，不同执行路径','前三图对照 10,000 部合成电影的查询写法，后三图对照不同数据规模的索引收益。组内均已核对有序结果。',
           [compare('全部作品评分',['stats','cte','lateral']),compare('稀有标签筛选',['array','exists','tag1']),
            compare('好友动态',['feed','feed_top']),
            *[(f'评分点查 · {n:,} 部作品','ms',panel('vote',n)[2]) for n in SIZES]],
           '前三图固定项目索引。各面板独立线性刻度，从零起算，数字为执行时间中位数。')
    figure(run/'costs.svg','03   索引空间与写入代价','10,000 部合成电影    /    写入仅操作预留的 100 条记录，每轮回滚',
           [panel(q) for q in WRITE]+[('全部索引体积','MiB',[(name,r['bytes']/1048576)
               for name,r in zip(NAMES,[v for v in space if v['size']==10000])])]+[
            (LABELS[q]+' · WAL','KiB',[(name,next(r['wal_bytes'] for r in rows if
                 (r['size'],r['group'],r['query'])==(10000,g,q))/1024) for name,g in zip(NAMES,GROUPS)])
            for q in ('insert','update')], '各图独立线性刻度。时间与 WAL 取中位数，空间为写入前关系大小。回滚不会撤销已经产生的 WAL。')
    index_page(run,rows)


def validate_joins(run):
    observations = []
    for n in SIZES:
        for g, checks in read(run/f'checks-{n}.json').items():
            first,second,empty,fourth = checks['catalog']['example']
            for key,correct in [('bad_join',first),('empty',empty),('skew',fourth),
                                ('cross',dict(votes=first['votes']+second['votes'],mean_score=3.25))]:
                result = checks[key]['example'][0]
                observations.append(dict(size=n,group=g,query=key,expected_votes=correct['votes'],
                    joined=result['joined'],expected_mean=correct['mean_score'],naive_mean=result['mean'],
                    distinct_mean=result.get('dedup_mean'),non_null_ratings=result.get('votes')))
    table(run/'joins.csv',observations)
    c=read(run/'checks-10000.json')['project']
    first,second,empty,fourth=c['catalog']['example']
    a,b,d=[c[k]['example'][0] for k in ('bad_join','cross','skew')]
    def v(x):
        return float(x['mean_score'])
    correct=(first['votes']*v(first)+second['votes']*v(second))/(first['votes']+second['votes'])
    figure(run/'joins.svg','04   为什么只看平均分会漏掉错误','10,000 部合成电影中的 4 个固定反例    /    每图独立线性刻度    /    由实测结果生成',
        [('01    两标签 × 两短评','票数',[('连接后计数',a['votes']),('原始人数',first['votes'])]),
         ('02    每张票等倍复制','星',[('连接均分',float(a['mean'])),('分值去重',float(a['dedup_mean'])),('原始均分',v(first))]),
         ('03    跨作品复制倍数不同','票数',[('连接后计数',b['votes']),('原始人数之和',first['votes']+second['votes'])]),
         ('04    不同作品混合平均','星',[('连接均分',float(b['mean'])),('逐票均分',correct)]),
         ('05    同一作品内复制倍数不同','星',[('连接均分',float(d['mean'])),('原始均分',v(fourth))]),
         ('06    无人评分的作品','行或票',[('COUNT(*)',c['empty']['example'][0]['joined']),('真实票数',empty['votes'])])],
         '按作品独立聚合评分，再关联标签与短评。分值相同的两张票都应保留。零票作品的均分为 NULL。')


def index_page(run, rows):
    import html
    blocks = []
    for r in sorted(rows,key=lambda r:(-r['size'],list(LABELS).index(r['query']),GROUPS.index(r['group']))):
        n,g,key = r['size'],r['group'],r['query']
        link = f'plans/{n}-{g}-{key}.json'
        query = read(run/f'queries-{n}.json')[key]
        blocks.append(f"""<tr data-n="{n}" data-k="{key}"><td>{LABELS[key]}<br><small>{key}</small></td>
          <td>{NAMES[GROUPS.index(g)]}</td><td>{r['median_ms']:.3f}</td><td>{r['p95_ms']:.3f}</td>
          <td>{r['hit']:,} / {r['disk_read']:,}</td><td><a href="{link}">第 {r['median_cycle']} 轮 ↗</a>
          <details><summary>SQL 和节点</summary><pre>{html.escape(query)}</pre>{html.escape(r['path'])}</details></td></tr>""")
    choices=''.join(f'<option value="{k}">{label}</option>' for k,label in LABELS.items())
    page="""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>新豆瓣 · S9 实验图表</title>
    <style>
    *{box-sizing:border-box}body{margin:0 auto;padding:28px 16px;max-width:1152px;background:#f5f5ef;color:#153b36;font:16px/1.65 "Microsoft YaHei",sans-serif}
    h1,h2{line-height:1.35}h1{margin:12px 0}a{color:#0c715a;text-underline-offset:4px}
    nav{display:flex;gap:22px;flex-wrap:wrap}img{display:block;width:100%;min-width:740px}
    section{overflow-x:auto;margin:24px 0}table{border-collapse:collapse;width:100%;min-width:850px;background:white;font-variant-numeric:tabular-nums}
    td,th{text-align:left;border-bottom:1px solid #d9e5de;padding:12px 14px;vertical-align:top}
    th{background:#153b36;color:white}td:last-child{width:35%}small{color:#546c67}
    select{padding:9px;background:white;border:1px solid #99afa5;border-radius:6px;font:inherit;margin:4px 8px 4px 0}
    summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.5 Consolas,monospace}
    </style><header><small>新豆瓣　 /　 S9　 /　 POSTGRESQL 14　 /　 合成数据</small>
    <h1>评分统计与索引实验</h1>
    <nav><a href="#plans">查执行计划 ↓</a><a href="summary.csv">汇总表</a><a href="samples.csv">逐轮样本</a>
    <a href="nodes.csv">节点明细</a><a href="freshness.csv">刷新与增量</a><a href="space.csv">索引体积</a><a href="run.log">运行日志</a></nav></header>
    <section><img src="indexes.svg" alt="点查、短评、标签和标题的三组索引耗时对比">
    <img src="shapes.svg" alt="相同结果的多种查询写法和评分规模对比">
    <img src="costs.svg" alt="100 行写入、空间与预写日志成本">
    <img src="joins.svg" alt="评分与多重连接的行数、均值和空集反例"></section>
    <h2 id="plans">按查询查看计划</h2>
    <p>单位为毫秒。第 0 轮仅预热，余下 11 轮的最近秩 P95 即最大值。块数取根节点的中位数，读取块可能由操作系统缓存满足。</p>
    <label>作品数 <select id="size"><option value="10000">10,000</option><option>1000</option><option>100</option></select></label>
    <label>查询 <select id="key"><option value="">全部</option>""" + choices + """</select></label>
    <section><table><thead><tr><th>查询</th><th>索引</th><th>中位数</th><th>P95</th><th>命中 / 读取</th><th>中位样本计划</th></tr></thead>
    <tbody>""" + ''.join(blocks) + """</tbody></table></section><script>
    const size=document.querySelector('#size'),key=document.querySelector('#key');
    function filter(){for(const r of document.querySelectorAll('tbody tr')){
    r.hidden=r.dataset.n!==size.value || (key.value!=='' && r.dataset.k!==key.value)}}
    size.onchange=key.onchange=filter;filter()
    </script></html>"""
    (run/'index.html').write_text(page,encoding='utf8')


if __name__=='__main__':
    render(Path(sys.argv[1]).resolve())
