"""Reproduce the non-neural admission and return-lane control on the published seeds."""
from statistics import mean

from tools.ward_env import episode, SUITES
from ward_patrol.zhongyi import deep


class RulesOnly(deep.Controller):
    def coordinate(self, sim, jobs):
        if sim.state["tick"] % 4:
            return
        for robot in sim.state["robots"]:
            if (robot["job"] and robot["wait"] >= 8 and not robot["lift"]
                    and not robot.get("yield_until") and not robot["blocked"]):
                self.clear_return_lane(sim, robot, sim.state["robots"])


if __name__ == "__main__":
    reference = deep.MODEL["report"]["comparison"]["combined"]
    rows = []
    for case in reference:
        result, _ = episode(case["seed"], RulesOnly(deep.MODEL, ("team",)), suite=case["suite"])
        assert not result["decisions"]
        rows.append(dict(result, suite=case["suite"]))
    for suite in ("all", *SUITES):
        group = [r for r in rows if suite == "all" or r["suite"] == suite]
        print(suite, sum(x["completed"] for x in group), mean(x["ticks"] for x in group)/4,
              sum(x["blocked"] for x in group), mean(x["waits"] for x in group)/4)
