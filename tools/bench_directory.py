"""Isolated joint load fixture: 9,999 distinct visible conversations, 1M dated messages."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if "desk" not in sys.modules:
    sys.path.insert(0,str(ROOT))
from wsa import store, messages

N = 9999
TOTAL = 1_000_000
def name(i):
    return f"模拟好友{i:04d}"


def seed(db):
    if db.exists():
        raise FileExistsError(db)
    store.init_db(db,upgrade=True)
    now=datetime.now().astimezone().replace(microsecond=0)
    start=time.monotonic()
    with store.connect(db) as conn:
        conn.execute("pragma cache_size=-65536")
        for i in range(1,N+1):
            count=TOTAL//N + (i<=TOTAL%N)
            stamp=now-timedelta(seconds=i*60)
            person=name(i)
            rows=[]
            for j in range(count):
                at=stamp-timedelta(minutes=count-j)
                when=at.isoformat()
                clock=at.strftime("%Y-%m-%d %H:%M:%S")
                speaker=person if j%2==0 else "我"
                text=("周末会面安排已收到" if i==N and j==0 else
                      "报价方案已收到" if j==50 and i%19==0 else
                      "下次开会讨论" if j==35 else "进度确认")+f" 编号{i:04d}-{j:03d}"
                rows.append((i,j+1,"消息","",text,when,speaker,clock,0,0,messages.key(messages.display(f"{speaker} · {clock}\n{text}"))))
            body="\n".join(f"{r[6]} {r[7]}\n{r[4]}" for r in rows)
            ts=stamp.isoformat()
            conn.execute("insert into people(id,name,created_at,updated_at,last_interaction_at) values(?,?,?,?,?)",(i,person,ts,ts,ts))
            conn.execute("""insert into captures(id,person_id,captured_at,source,raw_text,clean_text,text_hash,created_at)
                         values(?,?,?,'manual',?,?,?,?)""",(i,i,ts,body,body,hashlib.sha256(body.encode()).hexdigest(),ts))
            conn.execute("insert into capture_interactions values(?,?)",(i,ts))
            rows.insert(0,(i,0,"正文","",body,None,"","",0,0,messages.key(body)))
            conn.executemany("""insert into library_documents
                (capture_id,slot,zone,title,body,message_at,speaker,stamp,occurrence,reviewed,terms)
                values(?,?,?,?,?,?,?,?,?,?,?)""",rows)
            if not i%500:
                conn.commit()
                print("seed",i,round(time.monotonic()-start,1),flush=True)
        conn.commit()
        assert conn.execute("select count(*) from library_documents where zone='消息'").fetchone()[0]==TOTAL
        assert conn.execute("select count(*) from people").fetchone()[0]==N
        assert not conn.execute("pragma foreign_key_check").fetchone()
    print("ready",db.stat().st_size,flush=True)


def run(db, rounds=3):
    import http.client
    import sqlite3
    import threading
    import statistics
    from contextlib import closing
    from urllib.parse import quote
    from wsa import workbuddy, directory_index
    if "desk" not in sys.modules:
        sys.path.insert(0,str(ROOT/"agent/workbuddy/haina-wechat-social-expert/skills/wsa-runtime/scripts"))
    import desk
    measurements={}
    results={"contacts":N,"messages":TOTAL,"rounds":rounds,"samples_ms":measurements}
    names={name(i) for i in range(1,N+1)}
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        assert set(r[0] for r in c.execute("select name from people"))==names
        assert c.execute("select count(*) from library_documents where zone='消息'").fetchone()[0]==TOTAL
        assert directory_index.valid(c)
        assert c.execute("select count(*) from directory_search").fetchone()[0]==TOTAL
    def bench(key,fn):
        start=time.perf_counter()
        value=fn()
        measurements.setdefault(key,[]).append(round(1000*(time.perf_counter()-start),2))
        return value
    for i in range(rounds):
        with desk.Desk(db,port=0) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            def get(url,params=None):
                headers={"X-WSA-Desk":server.key}
                if params is not None:
                    headers["X-WSA-Query"]=quote(json.dumps(params))
                with closing(http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=15)) as client:
                    client.request("GET",url,headers=headers)
                    r=client.getresponse()
                    assert r.status==200,r.status
                    return r.read()
            try:
                raw=bench("first",lambda:get("/directory",{"first":True}))
                results["first_bytes"]=len(raw)
                first=json.loads(raw)["crm"]
                assert first["total"]==N and len(first["contacts"])==50
                all_rows=bench("directory",lambda:get("/directory"))
                results["roster_bytes"]=len(all_rows)
                cards=json.loads(all_rows)["crm"]["contacts"]
                assert len(cards)==N and {c["name"] for c in cards}==names
                assert first["contacts"]==cards[:50]
                assert all_rows==bench("repeat_directory",lambda:get("/directory"))
                for pos in (0,4999,9998):
                    item=cards[pos]
                    assert item["name"]==name(pos+1)
                    endpoint="/person/"+item["ref"]
                    raw=bench("detail",lambda:get(endpoint,{}))
                    c=json.loads(raw)["contact"]
                    assert c["name"]==item["name"] and len(c["timeline"])==30
                    assert raw==bench("repeat_detail",lambda:get(endpoint,{}))
                    timeline=c["timeline"]
                    while c["window"]["earlier"]:
                        ref=timeline[0]["evidence_id"]
                        c=json.loads(get(endpoint,{"before":ref}))["contact"]
                        timeline=c["timeline"]+timeline
                    assert len(timeline)==100+(pos<100)
                    assert all(e["summary"].endswith(f"{pos+1:04d}-{n:03d}") for n,e in enumerate(timeline))
                for query,page,expected in (("周末会面",1,1),("报价",1,526),("开会",1,N),
                        ("进度确认",1,989474),("模拟好友9999",1,100),("我",1,499950),
                        ("没有这个关键词",1,0),("开会",2000,N),("进度",100000,989474)):
                    response=bench("search",lambda:workbuddy.call(db,"search_messages",dict(query=query,page=page)))
                    assert response["total"]==expected,(query,response["total"],expected)
                    assert response["more"]==(page*5<expected)
                    assert len(response["items"])==min(5,max(0,expected-(page-1)*5))
                    for row in response["items"]:
                        assert query in row["excerpt"] or query in (row["name"],row["speaker"])
                    if query=="周末会面":
                        assert response["items"][0]["name"]==name(N)
                    if query=="开会" and page==2000:
                        assert response["items"][-1]["name"]==name(N)
            finally:
                server.shutdown()
    limits={"first":1000,"directory":1000,"detail":200,"search":300,"repeat_detail":50,"repeat_directory":50}
    results["metrics"]={k:dict(median=round(statistics.median(v),2),maximum=max(v),limit=limits[k],passed=max(v)<=limits[k])
                        for k,v in measurements.items()}
    return results


if __name__=='__main__':
    import argparse
    from wsa import directory_index
    parser=argparse.ArgumentParser()
    parser.add_argument("database",type=Path,help="New isolated database, never the user database")
    parser.add_argument("--reuse",action="store_true",help="Read an existing synthetic fixture")
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--runtime",type=Path,help="Unpacked expert folder for package acceptance")
    args=parser.parse_args()
    if args.runtime:
        scripts=args.runtime.resolve()/"skills/wsa-runtime/scripts"
        if not (scripts/"runtime/wsa/directory_index.py").is_file():
            parser.error("Runtime does not include the large-directory module")
        import subprocess
        command=[sys.executable,"-B","-c",
                 "import sys, runpy; sys.path[:0]=sys.argv[1:3]; del sys.argv[:3]; import desk; runpy.run_path(sys.argv[0],run_name='__main__')",
                 str(scripts/"runtime"),str(scripts),str(Path(__file__).resolve()),str(args.database),"--report",str(args.report)]
        if args.reuse:
            command.append("--reuse")
        raise SystemExit(subprocess.call(command))
    db=args.database.resolve()
    if not args.reuse:
        seed(db)
        directory_index.rebuild(db)
    result=run(db)
    with args.report.open("x") as out:
        json.dump(result,out,indent=2)
    print(result["metrics"])
    if not all(v["passed"] for v in result["metrics"].values()):
        raise SystemExit(1)
