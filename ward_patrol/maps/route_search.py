"""Graph search adapted from zhongyi services/pathfinding.py Navigation.route."""
from heapq import heappop, heappush
from itertools import count


def search(starts, is_goal, neighbors, estimate, add_cost):
    """Return the starting node, total cost and ordered edge payloads."""
    sequence = count()
    queue = []
    costs = {}
    previous = {}
    for node, cost in starts:
        costs[node] = cost
        heappush(queue, (add_cost(cost, estimate(node)), cost, next(sequence), node))

    while queue:
        _, cost, _, here = heappop(queue)
        if costs[here] != cost:
            continue
        if is_goal(here):
            path = []
            while here in previous:
                here, action = previous[here]
                path.append(action)
            path.reverse()
            return here, cost, path
        for point, weight, action in neighbors(here):
            new_cost = add_cost(cost, weight)
            if point not in costs or new_cost < costs[point]:
                costs[point] = new_cost
                previous[point] = here, action
                priority = add_cost(new_cost, estimate(point))
                heappush(queue, (priority, new_cost, next(sequence), point))
    return None
