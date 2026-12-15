"""Create a four-storey teaching ward through the existing workbench API."""
import json
import sys
import time
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from uuid import uuid4
from pathlib import Path
from tools.ward_env import scenario
from ward_patrol.maps.templates import _front, _bed, _furniture, _object
from ward_patrol_web.workspace import validate, validate_setup
from ward_patrol_web.census import service_beds
from ward_patrol_web.zhongyi_runtime import preview_routes
from ward_patrol.zhongyi.ward import WardEngine

MAP = "qinghe-4f-1215"
VISITS = [(4,1),(2,6),(4,5),(2,2),(3,4),(1,6),(3,1),(1,3),(4,6),(2,3),(1,1),(3,5)]


def build():
    doc = scenario(0,"mixed")[0]
    doc.update(id=MAP,name="清和住院楼 · 四层联动病区",version=0,template=False,
               description="四层十六间病房，东西翼、错位隔墙、护士站与共享电梯。教学仿真。")
    doc["elevators"][0]["shaft"]["x"]+=4
    for i,f in enumerate(doc["floors"],1):
        f.update(width=22,name=["一层 · 综合","二层 · 内科","三层 · 外科","四层 · 康复"][i-1])
        prefix=f["id"]
        for o in f["objects"]:
            side=o.get("boundary_side")
            if side in ("west","east"):
                o["x"]=11 if side=="east" else -11
            if side in ("north","south"):
                o["width"]=22
            if o["kind"]=="parking":
                o["y"]=-2.5
                if o["x"]>0:
                    o.update(x=8.5,name="东翼停车位")
        for sign,suffix in [(-1,"W"),(1,"E")]:
            key=prefix+"-"+suffix
            _front(f,key+"-room",sign*9,0,4,2.2)
            _object(f,"wall",key+"-partition","侧翼隔墙",sign*7,2.5,5,.2,rotation=90)
            _bed(f,key+"-bed",sign*9,3.2)
            _furniture(f,"cabinet",key+"-cabinet","床头柜",sign*10.2,4,.5,.6)
            _furniture(f,"cabinet",key+"-supply","物资柜",sign*10,-4,.9,.8)
        beds=sorted([o for o in f["objects"] if o["kind"]=="bed"],key=lambda o:o["x"])
        for j,b in enumerate(beds,1):
            label=f"{i}0{j} 床"
            b["name"]=label
            service=next(o for o in f["objects"] if o.get("bed_id")==b["id"])
            service.update(name=label+"旁")
    return doc


def jobs(doc):
    for n,(level,slot) in enumerate(VISITS):
        label=f"{level}0{slot} 床"
        service=next(o for o in doc["floors"][level-1]["objects"] if o["kind"]=="service" and o["name"]==label+"旁")
        yield dict(request_id=uuid4().hex,map_id=MAP,version=1,beds=[service["id"]],bed_labels=[label],
                   task=dict(service="dwell",priority=1-n//4,duration=5+n%3,content="清和模拟巡查 · "+label),
                   count=1,period=0,notes="模拟住院楼跨层演示")


def api(path,data=None):
    req=Request("http://127.0.0.1:8000/api/"+path,None if data is None else json.dumps(data).encode(),
                {"Content-Type":"application/json"})
    try:
        with urlopen(req,timeout=20) as r:
            return json.load(r)
    except HTTPError as e:
        raise RuntimeError(e.read().decode()) from e


def main():
    live="--prepare" in sys.argv
    doc=build()
    check=validate(doc)
    if not check["valid"]:
        raise ValueError(str(check)[:900])
    cfg=api("editor/config") if live else json.loads(Path("outputs/editor_config.json").read_text(encoding="utf8"))
    cars=cfg["instances"]
    assert [r["id"] for r in cars]==["R1","R2","R3"]
    cars[1].update(floor_id="F1",parking_id="F1-east-park",pose=[8.5,-2.5,0])
    models=cfg["models"]
    validate_setup(doc,models,cars)
    records=list(jobs(doc))
    routes=preview_routes(dict(doc,version=1),models,cars)
    assert all(r["reachable"] for r in routes),[r for r in routes if not r["reachable"]][:2]
    print("reachable",len(routes),flush=True)
    if not live:
        from ward_patrol_web.zhongyi_runtime import create_fleet
        engine=WardEngine(dict(doc,version=1),":memory:")
        list(create_fleet(engine,models,cars))
        engine.set_learning(False,False,["dispatch","local","team"])
        for n,record in enumerate(records):
            engine.queue(str(n),record["beds"][0],priority=record["task"]["priority"]+2,dwell_ticks=4*record["task"]["duration"])
        for i in range(900):
            if i in (30,75,130):
                engine.edit_scene("person",seed=i)
            engine.advance()
            if engine.conn.execute("select count(*) from robot_jobs where status='completed'").fetchone()[0]==12:
                break
        print(i,[tuple(r) for r in engine.conn.execute("select status,robot,destination from robot_jobs")])
        engine.close()
        return
    state=api("state")
    if state.get("started") and not state.get("ended") or state.get("dynamic_obstacles"):
        raise ValueError("当前场景非空闲")
    doc=api("maps/save",doc)
    assert doc["id"]==MAP and doc["version"]==1
    keys=service_beds(doc)
    for n,job in enumerate(records):
        params=dict(map_id=MAP,version=1,key=keys[job["beds"][0]])
        reg=api("bed-census",dict(params,action="register",patient=dict(name=f"教学模拟{n+1:02}",age_months=360+12*n,sex="male" if n%2 else "female")))
        api("bed-census",dict(params,action="check_in",revision=reg["patient"]["revision"]))
    api("editor/config",cfg)
    api("run",dict(map_id=MAP,version=1,models=models,instances=cars))
    for _ in range(30):
        s=api("state")
        if s.get("map_id")==MAP:
            break
        time.sleep(.2)
    assert s.get("map_id")==MAP
    api("cmd",dict(action="set_learning",dispatch=False,avoidance=False,heads=["dispatch","local","team"],run_id=s["run_id"]))
    for rec in records:
        print(api("editor/tasks",dict(action="save",record=rec))["id"],flush=True)
    print(s["run_id"],api("state")["learning"]["heads"])


if __name__=="__main__":
    main()

