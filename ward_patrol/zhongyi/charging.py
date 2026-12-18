"""Shared docks for the Zhongyi engine. Reservations live on the persisted robot."""
from . import dispatch, robot_capacity

TICK_SECONDS = .25
CHARGE_TRIGGER_MARGIN = 5.0
CHARGE_TARGET = 80.0
DOCK_RESERVE = 1.0


def charge_target(reserve):
    return min(100., max(CHARGE_TARGET, reserve + 2 * CHARGE_TRIGGER_MARGIN))


def destination(robot):
    return tuple(robot['dock']['point'] if robot.get('dock') else robot['home'])


def release(sim, robot, reason):
    dock = robot.pop('dock')
    sim.remove_requests(robot)
    robot.update(path=[], wait=0)
    sim.event('释放充电桩', dock['number'] + ' · ' + reason, robot=robot['id'])


def reserve(sim, robot, nav):
    state = sim.state
    occupied = {r['dock']['id'] for r in state['robots'] if r.get('dock')}
    private = {r['parking_id'] for r in state['robots'] if r is not robot and r.get('parking_id')}
    traffic = dispatch.blockers(state, robot)
    options = []
    weight = robot_capacity.total_weight(robot)
    for key, site in nav.chargers.items():
        if key in private or key in occupied or site.get('models') and (robot.get('model') or {}).get('id') not in site['models']:
            continue
        solution = dispatch.route(nav, state, robot['point'], nav.points(key), traffic, weight)
        if not solution:
            continue
        cost, path = solution
        energy = dispatch.movement_energy(path)
        if path and energy + DOCK_RESERVE > robot['battery']:
            continue
        end = dispatch.endpoint(robot['point'], path)
        back = dispatch.route(nav, state, end, (tuple(robot['home']),), weight=weight)
        if not back:
            continue
        need = dispatch.movement_energy(back[1]) + robot['safety_battery']
        if need > 100:
            continue
        options.append((site['floor'] != robot['point'][0], cost, key, end, path, need))
    if not options:
        robot.pop('waiting_home', None)
        # While all docks are busy, use the assigned ordinary parking spot if
        # returning still leaves enough energy for a subsequent trip to a dock.
        home = tuple(robot['home'])
        if occupied and tuple(robot['point']) != home:
            back = dispatch.route(nav, state, robot['point'], (home,), traffic, weight)
            if back:
                remaining = robot['battery'] - dispatch.movement_energy(back[1])
                for key in occupied:
                    later = dispatch.route(nav, state, home, nav.points(key), weight=weight)
                    if later and remaining >= dispatch.movement_energy(later[1]) + DOCK_RESERVE:
                        robot.update(path=back[1], retry_at=state['tick']+12, waiting_home=True)
                        robot['charge_wait'] = '充电桩占用，返回停车位等待'
                        return
        robot['charge_wait'] = ('未配置共享充电桩' if not nav.chargers else
                                '充电桩占用、路线受阻或电量不足以到桩')
        robot['retry_at'] = state['tick'] + 12
        return
    _, _, key, end, path, need = min(options)
    site = nav.chargers[key]
    # Cover the return leg without immediately triggering another trip back to the dock.
    target = min(100., max(charge_target(robot['safety_battery']), robot.get('charge_target', 0),
                           need + CHARGE_TRIGGER_MARGIN + 1))
    if key==robot.get('parking_id'):
        target = 100.
    robot['dock'] = dict(site['charger'], id=key, point=end, phase='to_charger', target=target)
    sim.remove_requests(robot)
    robot.pop('charge_wait', None)
    robot.pop('waiting_home', None)
    robot.pop('yield_lift', None)
    robot.update(path=path, wait=0, status='前往充电桩')
    sim.event('预约充电桩', f"{end[0]}F · {site['charger']['number']}", robot=robot['id'])


def advance(sim, robot, nav):
    """Return True if waiting or connected. Transit uses native movement and lift queues."""
    reserve_level = robot['safety_battery']
    trigger = min(charge_target(reserve_level)-1, reserve_level + CHARGE_TRIGGER_MARGIN)
    if robot.get('parking_id') in nav.chargers and tuple(robot['point'])==tuple(robot['home']):
        trigger = max(trigger,robot.get('parking_charge_percent',50))
    if not robot.get('dock') and ((nav.chargers and robot['battery'] < 100 and robot['battery'] <= trigger) or robot.get('charge_target',0)>robot['battery']):
        if sim.state['tick'] >= robot.get('retry_at', 0):
            reserve(sim, robot, nav)
        if not robot.get('dock'):
            if robot.get('waiting_home') and robot['path']:
                return False
            robot['status'] = '等待充电'
            return True
    dock = robot.get('dock')
    if not dock or tuple(robot['point']) != destination(robot):
        return False
    if dock['phase'] != 'charging':
        dock['phase'] = 'charging'
        sim.event('开始充电', dock['number'], robot=robot['id'])
    robot['status'] = '充电中'
    robot['battery'] = min(dock['target'], robot['battery'] + dock['rate'] * TICK_SECONDS / 60)
    if robot['battery'] + 1e-9 >= dock['target']:
        robot['battery'] = dock['target']
        sim.event('充电完成', f"{dock['number']} · {dock['target']:g}%", robot=robot['id'])
        release(sim, robot, '充电完成')
        robot.pop('charge_target', None)
        robot.update(inspection_continue=True, status='待命')
    return True
