"""Offline Information comparison. Run only against fresh disposable instances.
See information-architecture.zh-CN.md for shell setup and commands.
"""

import json
import math
import os
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / ".runs/info/fixture.json"
NEO = os.getenv("ML_NEO", "ml-info-neo3-e8e9")
OG = os.getenv("ML_OG", "ml-info-lite-e8e9")


def fixture():
    from moiraloom.world import WorldRef
    from scenarios.real_estate.market import TRADE_MARKET

    root = TRADE_MARKET.build(WorldRef("market", "main")).world.head()
    docs = []

    def add(body, level=0, scope="market/main", rev=1):
        k = len(docs) + 1
        # Fixed keyword features, deliberately independent from external embedding APIs.
        v = [
            float(sum(t in body for t in terms))
            for terms in (
                ("漏水", "渗漏", "霉斑", "水管", "维修", "受潮", "报修", "检测"),
                ("报价", "挂牌", "全款", "预算"),
                ("地铁", "通勤", "交通"),
            )
        ] + [1.0]
        grams = sorted(
            {
                body[i : i + 2]
                for i in range(len(body) - 1)
                if all("\u4e00" <= c <= "\u9fff" for c in body[i : i + 2])
            }
        )
        docs.append(
            {
                "k": k,
                "body": body,
                "terms": " ".join(grams),
                "lvl": level,
                "scope": scope,
                "rev": rev,
                "v": v,
            }
        )

    for n in range(1, 7):
        h = "H" + str(n)
        title = root.relation(next(iter(root.members("in", h, "owns"))))
        add(
            f"{h} {title.source} "
            + json.dumps(
                dict(root.component(h, "listing").data),
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    add("厨房漏水，物业报修", 1)
    add("更换下水管，维修完成", 1)
    add("维修发票 WX-1024", 1)
    add("楼下住户投诉漏水", 2)
    add("橱柜受潮有霉斑", 1, rev=3)
    add("检测证实水管仍有渗漏", 2, rev=5)
    for level, scope, rev in [
        (2, "market/main", 1),
        (1, "other/main", 1),
        (1, "market/fork", 1),
        (1, "market/main", 9),
    ]:
        add("漏水渗漏霉斑水管维修受潮报修检测", level, scope, rev)
    for run in (1, 2):
        report = json.loads(
            (ROOT / f"docs/research/deepseek-market-{run}.json").read_text(
                encoding="utf8"
            )
        )
        for c in report["commits"]:
            if c["action"] != "wait":
                add(
                    json.dumps(c, ensure_ascii=False, sort_keys=True),
                    2,
                    f"legacy{run}/main",
                    c["revision"],
                )
    DATA.parent.mkdir(parents=True, exist_ok=True)
    DATA.write_text(
        json.dumps(
            {
                "docs": docs,
                "edges": [[2, 7], [7, 8], [8, 9], [7, 10], [2, 11], [11, 12]],
            },
            ensure_ascii=False,
        ),
        encoding="utf8",
    )
    print(len(docs))


def run(args, stdin):
    p = subprocess.run(
        args, input=stdin.encode(), capture_output=True, timeout=90, check=False
    )
    if p.returncode:
        raise RuntimeError((p.stderr + p.stdout).decode(errors="replace")[-900:])
    return p.stdout.decode()


def neo(q, params=None):
    payload = json.dumps(
        {"statements": [{"statement": q, "parameters": params or {}}]},
        ensure_ascii=False,
    )
    raw = run(
        [
            "docker",
            "exec",
            "-i",
            NEO,
            "bash",
            "-c",
            "wget -qO- --header='Content-Type: application/json' --post-data=\"$(cat)\" http://127.0.0.1:7474/db/neo4j/tx/commit",
        ],
        payload,
    )
    r = json.loads(raw)
    if r["errors"]:
        raise RuntimeError(str(r["errors"])[:550])
    return [d["row"][0] for d in r["results"][0]["data"]]


def og(q):
    sql = (
        "set client_min_messages=warning; load 'age'; set search_path=ag_catalog,public;\n"
        + q
    )
    raw = run(
        [
            "docker",
            "exec",
            "-i",
            "-u",
            "omm",
            OG,
            "bash",
            "-c",
            "export GAUSSHOME=/usr/local/opengauss; export LD_LIBRARY_PATH=$GAUSSHOME/lib; $GAUSSHOME/bin/gsql -X -qAt -v ON_ERROR_STOP=1 -p 15432 -d postgres",
        ],
        sql,
    )
    if "ERROR:" in raw:
        raise RuntimeError(raw[-500:])
    return [int(s) for s in raw.splitlines() if s.strip().isdigit()]


def cypher(q):
    return "cypher('mlinfo',$$ " + q + " $$) AS c(k agtype)"


def literal(s):
    return "'" + s.replace("'", "''") + "'"


def prepare_og(docs, edges):
    values = ",".join(
        f"({d['k']},{literal(d['body'])},{literal(d['terms'])},{d['lvl']},{literal(d['scope'])},{d['rev']},'{d['v']}')"
        for d in docs
    )
    node = ", ".join(
        f"(n{d['k']}:Item {{k:{d['k']}, lvl:{d['lvl']}, rev:{d['rev']}, scope:'{d['scope']}'}})"
        for d in docs
    )
    rel = ", ".join(f"(n{a})-[:LINK]->(n{b})" for a, b in edges)
    og(f"""begin;
    create table public.ml(k int primary key,body text,terms text,lvl int,scope varchar(50),rev int,v vector(4));
    insert into public.ml values {values};
    select create_graph('mlinfo');
    select * from {cypher("CREATE " + node + ", " + rel)};
    create index mlvec on public.ml using hnsw(v vector_l2_ops) with (m=16,ef_construction=64);
    create index mlterms on public.ml using gin(to_tsvector('simple',terms));
    commit;""")


def prepare_neo(docs, edges):
    neo("CREATE CONSTRAINT mlkey FOR (n:Item) REQUIRE n.k IS UNIQUE")
    neo("UNWIND $docs AS d CREATE (n:Item) SET n=d", {"docs": docs})
    neo(
        "UNWIND $edges AS e MATCH (a:Item {k:e[0]}),(b:Item {k:e[1]}) CREATE (a)-[:LINK]->(b)",
        {"edges": edges},
    )
    neo(
        "CREATE FULLTEXT INDEX mlterms FOR (d:Item) ON EACH [d.terms] OPTIONS {indexConfig: {\u0060fulltext.analyzer\u0060:'whitespace'}}"
    )
    neo(
        "CREATE VECTOR INDEX mlvec FOR (n:Item) ON n.v OPTIONS {indexConfig:{\u0060vector.dimensions\u0060:4,\u0060vector.similarity_function\u0060:'euclidean'}}"
    )
    neo("CALL db.awaitIndexes(120)")


def prepare_sqlite(docs, edges):
    db = sqlite3.connect(":memory:")
    db.executescript("""create table ml(k integer primary key,body,terms,lvl,scope,rev,v);
        create table edge(a,b,primary key(a,b));
        create virtual table ft using fts5(terms);
        create index visible on ml(scope,lvl,rev);""")
    db.executemany(
        "insert into ml values(:k,:body,:terms,:lvl,:scope,:rev,:v)",
        [dict(d, v=json.dumps(d["v"])) for d in docs],
    )
    db.executemany("insert into edge values(?,?)", edges)
    db.execute("insert into ft(rowid,terms) select k,terms from ml")
    db.commit()
    db.create_function("dist", 1, lambda s: math.dist(json.loads(s), [8, 0, 0, 1]))
    return db


def acl(alias):
    return f"{alias}.scope='market/main' AND {alias}.lvl<=1 AND {alias}.rev<=5"


V = "[8.0,0.0,0.0,1.0]"
PATH3 = (
    "MATCH (a:Item {k:2})-[:LINK]->(b:Item)-[:LINK]->(c:Item)-[:LINK]->(d:Item) WHERE "
    + " AND ".join(map(acl, "abcd"))
)
og_path = cypher(PATH3 + " RETURN d.k")
og_dist = "m.v <-> '" + V + "'::vector"
neo_dist = f"vector.similarity.euclidean(m.v,{V})"
sql_path = (
    " FROM ml a JOIN edge x ON x.a=a.k JOIN ml b ON b.k=x.b JOIN edge y ON y.a=b.k JOIN ml c ON c.k=y.b JOIN edge z ON z.a=c.k JOIN ml d ON d.k=z.b WHERE a.k=2 AND "
    + " AND ".join(map(acl, "abcd"))
)
queries = {
    "sqlite": [
        "select count(*) from ml",
        "select k from ml m where " + acl("m") + " order by k",
        "select d.k" + sql_path,
        "select k from ml m join ft on ft.rowid=m.k where ft match '维修' and "
        + acl("m")
        + " order by k",
        "select k from ml m where " + acl("m") + " order by dist(v),k limit 3",
        "select d.k" + sql_path + " order by dist(d.v),d.k limit 3",
    ],
    "og": [
        "select count(*) from public.ml;",
        "select k from public.ml m where " + acl("m") + " order by k;",
        f"select c.k::text from {og_path};",
        "select k from public.ml m where to_tsvector('simple',terms) @@ to_tsquery('simple','维修') and "
        + acl("m")
        + " order by k;",
        "with eligible as (select * from public.ml m where "
        + acl("m")
        + " offset 0) select k from eligible m order by "
        + og_dist
        + ",k limit 3;",
        f"select m.k from public.ml m join {og_path} on m.k::text=c.k::text where {acl('m')} order by {og_dist},m.k limit 3;",
    ],
    "neo": [
        "MATCH (m:Item) RETURN count(m)",
        "MATCH (m:Item) WHERE " + acl("m") + " RETURN m.k ORDER BY m.k",
        PATH3 + " RETURN d.k",
        "CALL db.index.fulltext.queryNodes('mlterms','维修') YIELD node AS m WHERE "
        + acl("m")
        + " RETURN m.k ORDER BY m.k",
        "MATCH (m:Item) WHERE "
        + acl("m")
        + " RETURN m.k ORDER BY "
        + neo_dist
        + " DESC,m.k LIMIT 3",
        PATH3
        + " RETURN d.k ORDER BY "
        + neo_dist.replace("m.v", "d.v")
        + " DESC,d.k LIMIT 3",
    ],
}


def warm(data):
    # Same 3-hop operation, 5 warmups and 30 serial measurements.
    import re

    db = prepare_sqlite(**data)
    samples = []
    for _ in range(35):
        start = time.perf_counter()
        assert db.execute(queries["sqlite"][-1]).fetchall() == [(9,)]
        samples.append((time.perf_counter() - start) * 1000)
    sql = (
        "set client_min_messages=warning;load 'age';set search_path=ag_catalog,public;\n\\timing on\n"
        + (queries["og"][-1] + "\n") * 35
    )
    out = run(
        [
            "docker",
            "exec",
            "-i",
            "-u",
            "omm",
            OG,
            "bash",
            "-c",
            "export GAUSSHOME=/usr/local/opengauss; export LD_LIBRARY_PATH=$GAUSSHOME/lib; LC_ALL=C $GAUSSHOME/bin/gsql -X -qAt -v ON_ERROR_STOP=1 -p 15432 -d postgres",
        ],
        sql,
    )
    assert out.splitlines().count("9") == 35, out[:300]
    times = [float(t) for t in re.findall(r"Time: ([\d.]+) ms", out)]
    script = """import http.client,json,time
c=http.client.HTTPConnection('127.0.0.1',7474,timeout=15)
payload=json.dumps({'statements':[{'statement':QUERY}]}).encode()
for i in range(35):
    start=time.perf_counter()
    c.request('POST','/db/neo4j/tx/commit',payload,{'Content-Type':'application/json'})
    result=json.loads(c.getresponse().read())
    assert result['results'][0]['data'][0]['row']==[9]
    print((time.perf_counter()-start)*1000)
""".replace("QUERY", repr(queries["neo"][-1]))
    neo_times = run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "container:" + NEO,
            "--entrypoint",
            "python3",
            "opengauss:7.0.0",
            "-",
        ],
        script,
    )
    result = {}
    for name, raw in [
        ("sqlite", samples),
        ("og", times),
        ("neo", list(map(float, neo_times.splitlines()))),
    ]:
        assert len(raw) == 35
        values = [round(x, 5) for x in raw[5:]]
        result[name] = {
            "ms": values,
            "median": statistics.median(values),
            "p95": sorted(values)[28],
        }
    return result


def benchmark():
    data = json.loads(DATA.read_text(encoding="utf8"))
    db = prepare_sqlite(**data)
    report = {"sqlite_version": sqlite3.sqlite_version}
    expected = [[90], [1, 2, 3, 4, 5, 6, 7, 8, 9, 11], [9], [8, 9], [7, 8, 11], [9]]
    for backend, execute in [
        ("sqlite", lambda sql: [r[0] for r in db.execute(sql)]),
        ("og", og),
        ("neo", neo),
    ]:
        out = []
        for q, want in zip(queries[backend], expected, strict=True):
            actual = execute(q)
            assert actual == want, (backend, q, actual, want)
            out.append(actual)
        times = []
        for _ in range(7):
            start = time.perf_counter()
            assert execute(queries[backend][-1]) == [9]
            times.append(round(1000 * (time.perf_counter() - start), 4))
        report[backend] = {
            "results": out,
            "hybrid_ms": times,
            "median": statistics.median(times),
        }
    report["og_ann"] = og(
        f"set enable_seqscan=off; select k from public.ml m order by {og_dist} limit 4;"
    )
    report["neo_ann"] = neo(
        f"CALL db.index.vector.queryNodes('mlvec',4,{V}) YIELD node RETURN node.k"
    )
    truth = [k for k in range(13, 17)]
    report["global_exact"] = [
        r[0] for r in db.execute("select k from ml order by dist(v),k limit 4")
    ]
    assert report["global_exact"] == truth
    for key, fn, q in [
        (
            "og_ann",
            og,
            f"set enable_seqscan=off; select k from public.ml m order by {og_dist} limit 4;",
        ),
        (
            "neo_ann",
            neo,
            f"CALL db.index.vector.queryNodes('mlvec',4,{V}) YIELD node RETURN node.k",
        ),
    ]:
        samples = [report[key]] + [fn(q) for _ in range(4)]
        report[key] = {
            "trials": samples,
            "recall": [len(set(t) & set(truth)) / 4 for t in samples],
            "postfilter": [[k for k in t if k in expected[1]] for t in samples],
        }
    report["neo_version"] = neo(
        "CALL dbms.components() YIELD versions RETURN versions[0]"
    )
    report["og_joint"] = og("""begin;
    select m.k from public.ml m join cypher('mlinfo',$$MATCH (a:Item {k:2})-[:LINK]->(b:Item)-[:LINK]->(d:Item) RETURN d.k$$) AS c(k agtype)
    on c.k::text=m.k::text order by m.v <-> '[8,0,0,1]'::vector,m.k;
    commit;""")
    assert report["og_joint"] == [12, 8, 10], report["og_joint"]
    report["og_rollback"] = og("""begin;
    insert into public.ml values(999,'test','test',0,'market/main',1,'[0,0,0,1]');
    select * from cypher('mlinfo',$$CREATE (:Item {k:999})$$) AS (n agtype);
    select count(*) from public.ml m join cypher('mlinfo',$$MATCH(n:Item {k:999}) RETURN n.k$$) as c(k agtype) on c.k::text=m.k::text;
    rollback;
    select count(*) from public.ml where k=999;
    select count(*) from cypher('mlinfo',$$MATCH(n:Item {k:999}) RETURN n.k$$) as c(k agtype);""")
    assert report["og_rollback"] == [1, 0, 0], report
    report["warm"] = warm(data)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    if sys.argv[1:] == ["fixture"]:
        fixture()
    elif sys.argv[1:] == ["init"]:
        data = json.loads(DATA.read_text(encoding="utf8"))
        prepare_og(**data)
        prepare_neo(**data)
    elif sys.argv[1:] == ["run"]:
        benchmark()
    else:
        sys.exit("usage: fixture | init (fresh disposable DBs only) | run")
