"""On-demand held-out simulation for the existing 3D replay viewer."""
from functools import lru_cache
from tempfile import TemporaryDirectory
from threading import Lock
from copy import deepcopy

from ward_patrol.zhongyi.scenarios import episode, scenario
from ward_patrol.maps.geometry import DEFAULT_MODELS
from ward_patrol.zhongyi import deep
from .zhongyi_runtime import ZhongyiRuntime

_lock = Lock()


def demo(suite="mixed", mode="combined"):
    if suite not in ("mixed", "maze", "rush", "crossing") or mode not in ("baseline", "previous", "combined","rules"):
        raise ValueError("未知的训练场景或对比模式")
    with _lock:
        return _demo(suite, mode)


@lru_cache(maxsize=2)
def _demo(suite, mode):
    if not deep.MODEL:
        raise ValueError("训练模型尚未加载")
    report = deep.MODEL["report"]
    if deep.MODEL["version"] == 1:
        suite = "original"
    seed = next((r["seed"] for r in report["comparison"]["combined"] if r.get("suite") == suite),
                report["evaluation_seed"])
    doc, cars, tasks, _, _ = scenario(seed, suite)
    policy = ((deep.TRAFFIC if "batch" in deep.MODEL else deep.ORIGINAL)
              if mode == "previous" else deep.MODEL)
    if not policy:
        raise ValueError("缺少对照模型")
    controller = None if mode == "baseline" else deep.Controller(policy)
    if mode == "rules":
        from ward_patrol.zhongyi.scenarios import RulesOnly
        controller = RulesOnly(policy, ("team",))
    frames, events = [], []
    with TemporaryDirectory() as folder:
        core = ZhongyiRuntime(doc, DEFAULT_MODELS, cars, folder)
        try:
            core.started = True
            core.specs = {str(i):dict(bed_id=bed, priority=p-2, duration=d/4, service="dwell",
                                      content="模拟床旁巡查") for i,(bed,p,d) in enumerate(tasks, 1)}
            def record(document, vehicles, sim, jobs):
                core.step = sim.state["tick"] * core.sim_ticks_per_step
                sim.state["deep"] = list(deep.HEADS) if controller and mode!="rules" else []
                core._observe_ranges()
                snapshot = core.snapshot()
                snapshot.pop("events", None)
                frames.append(deepcopy(snapshot))

            metrics, _ = episode(seed, controller, record, runtime=core, suite=suite)
            if suite != "original":
                metrics.update(seed=seed, suite=suite)
            for row in core.engine.conn.execute("SELECT * FROM robot_events ORDER BY id"):
                events.append(dict(event_id=row["id"], step=row["tick"]*core.sim_ticks_per_step,
                                   sim_time=row["tick"]/4, event=row["kind"], robot_id=core.aliases.get(row["robot"]),
                                   task_id=str(row["job_id"]) if row["job_id"] else None,
                                   reason=core._display_detail(row["detail"])))
        finally:
            core.close()
    return dict(map=doc, snapshots=frames, total=len(frames), start=0, events=events, mode=mode,
                input=dict(models=DEFAULT_MODELS, instances=cars), metrics=metrics)
