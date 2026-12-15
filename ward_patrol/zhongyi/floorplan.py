"""Geometry shared by the Zhongyi navigation and elevator runtime."""
import math


RACK_DEFAULTS = {"length": 1.2, "width": .65, "height": 2.0, "levels": 3}
DEFAULT_LIFT_LOAD_KG = 250
DEFAULT_LIFT_ROBOTS = 1
FIXTURE_DIMENSIONS = {"parking": (1.15, 1.15), "column": (.45, .45),
                      "conveyor": (3.0, .85), "workbench": (1.8, .8)}
ELEVATOR_DOORS = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
ELEVATOR_APPROACH_DEPTH = 1.0


def fixture_dimensions(obj):
    if obj["kind"] == "rack":
        return tuple(obj.get(key, RACK_DEFAULTS[key]) for key in ("length", "width"))
    if obj["kind"] in {"elevator", "obstacle", "area"}:
        return obj["length"], obj["width"]
    if obj["kind"] == "wall":
        return obj["size"], obj.get("width", .18)
    defaults = FIXTURE_DIMENSIONS[obj["kind"]]
    return obj.get("length", defaults[0]), obj.get("width", defaults[1])


def elevator_portal(lift):
    dx, dy = ELEVATOR_DOORS[lift["door_side"]]
    edge = (lift["length"] if dx else lift["width"]) / 2
    door = {"x": lift["x"] + dx * edge, "y": lift["y"] + dy * edge}
    offset = min(.65, lift.get("approach_depth", ELEVATOR_APPROACH_DEPTH) * .75)
    approach = {"x": door["x"] + dx * offset, "y": door["y"] + dy * offset}
    return door, approach


def _wall_solids(wall):
    angle = math.radians(wall["angle"])
    start = 0
    for low, high, *_ in [*wall["doors"], (wall["size"], wall["size"])]:
        if low > start:
            offset = (start + low - wall["size"]) / 2
            yield {**wall, "size": low - start, "x": wall["x"] + math.cos(angle) * offset,
                   "y": wall["y"] + math.sin(angle) * offset}
        start = high
