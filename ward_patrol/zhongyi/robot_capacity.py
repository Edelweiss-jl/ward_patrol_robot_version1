"""Load limits in integer milligrams for the warehouse simulation."""
from . import floorplan

MG_PER_KG = 1_000_000
PROFILES = {
    "handling": {"tare_kg": 80, "payload_kg": 30, "slots": 3, "slot_kg": 10},
    "monitor": {"tare_kg": 20, "payload_kg": 0, "slots": 0, "slot_kg": 0},
}


def profile(robot):
    return PROFILES[robot.get("type", "handling")]


def total_weight(robot, cargo=0):
    return profile(robot)["tare_kg"] * MG_PER_KG + cargo


def lift_limit(lift):
    return round(lift.get("max_load_kg", floorplan.DEFAULT_LIFT_LOAD_KG) * MG_PER_KG)


def lift_seats(lift):
    return lift.get("max_robots", floorplan.DEFAULT_LIFT_ROBOTS)
