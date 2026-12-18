"""Offline contextual bandits. Only rank legal bids or choose when to replan."""
import json
import math
from pathlib import Path


MODEL = Path(__file__).resolve().parents[2] / "models" / "dispatch" / "policy_values.json"
ARMS = {
    "batch": ("nearest", "reserve", "energy"),
    "single": ("nearest", "energy"),
    "peer": ("normal", "early"),
    "cart": ("detour", "wait"),
}
LABELS = dict(nearest="最短去程", reserve="保留后续任务同层车", energy="节省往返电量",
              normal="常规等待", early="提前尝试绕行", detour="立即改道", wait="短暂停车观察")


def load(path=MODEL):
    try:
        model = json.loads(path.read_text(encoding="utf8"))
        if model["version"] != 1:
            return {}
        table = model["values"]
        for key, actions in ARMS.items():
            if set(table[key]) != set(actions) or not all(math.isfinite(table[key][a]) for a in actions):
                return {}
        return table
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        return {}


VALUES = load()


def choose(sim, context, robot=None):
    """During training the simulator receives an explicit exploration table."""
    settings = sim.state.get("learning", {})
    group = "dispatch" if context in ("batch", "single") else "avoidance"
    arms = ARMS[context]
    if not settings.get(group):
        return arms[0]
    table = getattr(sim, "training_table", VALUES)
    if context not in table:
        return arms[0]
    arm = max(arms, key=table[context].get)
    settings[group + "_count"] = settings.get(group + "_count", 0) + 1
    settings[group + "_last"] = LABELS[arm]
    sim.event("学习策略", LABELS[arm], robot["job"] if robot else None, robot["id"] if robot else None)
    return arm


def select_bid(sim, options, following):
    if len(options) < 2 or not sim.state.get("learning", {}).get("dispatch"):
        return min(options)
    arm = choose(sim, "batch" if following else "single")
    if arm == "energy":
        return min(options, key=lambda item: (item[3]["required"] - item[2]["safety_battery"], item[:2]))
    if arm == "reserve":
        # Estimate the opportunity cost of taking a car away from the next beds.
        floors = [sim.nav.objects[row["destination"]]["floor"] for row in following[:2]]
        def score(item):
            cost, identity, robot, offer = item
            floor = robot["point"][0]
            penalty = 0 if offer["finish"][0] == floor else 12 * floors.count(floor)
            return cost + penalty, identity
        return min(options, key=score)
    return min(options)
