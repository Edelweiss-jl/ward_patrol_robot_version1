"""Fixed-step lidar, local occupancy, and the simulated obstacle environment."""
from dataclasses import dataclass, field
import math
import random

from ward_patrol.runtime.physics.backend import bullet as p

from ward_patrol.maps.geometry import Planner
from ward_patrol.runtime.dstar_nav import DStarNavigator


CELL = .20
SENSOR_DEFAULTS = dict(range=4., frequency=10., fov=160., rays=41, noise=0., dropout=0., delay=0., ttl=1.)
SENSOR_BOUNDS = dict(range=(.5,20), frequency=(1,30), fov=(45,360), rays=(9,181),
                     noise=(0,.5), dropout=(0,1), delay=(0,3), ttl=(.25,10))
OBSTACLE_SIZES = {'cart':(.65,.55,.9), 'person':(.35,.35,1.55)}

# ---------------------------------------------------------------- 行人自主移动
# 场景里的行人只给一个初始位置就会自己走：围绕初始点挑一个空位走过去、停一下、
# 再挑下一个点。速度取成人常速，路线用"人的脚印"（0.35 m 圆）做扫掠检查，
# 所以不会穿墙、不会从床边挤过去，也不会踩到车上。
PERSON_WALK_SPEED = 1.15          # m/s
PERSON_WANDER_RADIUS = 3.2        # 以初始位置为中心的活动半径
PERSON_PAUSE_RANGE = (.35,1.6)    # 走到一个游走点后的停留时间（秒）
PERSON_MODEL = dict(id='person',name='行人',width=.35,length=.35,speed=PERSON_WALK_SPEED,
                    acceleration=2.,deceleration=2.,angular_speed=4.,margin=.02,
                    turning='differential',sensors=dict(range=2.,frequency=10.),
                    capabilities=[])

# ---------------------------------------------------------------- 推车搬运
# 推车没有自主移动能力，只能由机器人推到旁边的空位。搬家时按推车自己的
# 脚印（0.65×0.55）做扫掠检查，所以不会把车推进墙里或家具里；推的过程是
# 一帧一帧挪的（``CART_PUSH_SPEED``），看起来就是机器人在推，而不是瞬移。
CART_PUSH_SPEED = .45             # m/s 机器人推车时的推进速度
CART_PUSH_CLEARANCE = .55         # 推车挪开后要离车的通行直线至少这么远
PUSH_TRIAL_LIMIT = 8              # 最多用真规划器试算几个落点（每次约 15 ms）
PUSH_PROGRESS_MIN = .35           # 搬完之后前进不足 35 cm 就算这次搬运没用
PUSH_FAIL_LIMIT = 2               # 连着两次搬运都没换来通行就不再搬，改回等待
CART_MODEL = dict(id='cart',name='推车',width=.65,length=.55,speed=CART_PUSH_SPEED,
                  acceleration=1.,deceleration=1.,angular_speed=2.,margin=.02,
                  turning='differential',sensors=dict(range=2.,frequency=10.),
                  capabilities=[])

# ---------------------------------------------------------------- 卡死脱困
# 车对车/车对障碍的物理联锁会拦住一步位移；如果同时还"看得见堵塞"，说明车
# 已经贴住了障碍，原地转向永远换不来位移——这时必须主动退开，否则就是永远不动。
STUCK_MOVE_EPS = .01              # 一步位移小于 1 cm 视为没动
STUCK_ESCAPE_DELAY = .8           # 连续卡住 0.8 s 就尝试脱困
STUCK_ESCAPE_BACKOFF = 2.5        # 两次脱困尝试的最小间隔（秒）
STUCK_ESCAPE_LIMIT = 3            # 同一处最多连试 3 次，之后如实等待
STUCK_ESCAPE_HOLD = 10.           # 放弃脱困后至少安静等待多久（秒）
STUCK_PROGRESS_RESET = .05        # 走出 5 cm 就算恢复，重置计数


def sensor_settings(stored):
    settings = SENSOR_DEFAULTS.copy()
    for key,(low,high) in SENSOR_BOUNDS.items():
        if key not in stored:
            continue
        value = stored[key]
        if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:
            raise ValueError(f'测距参数 {key} 允许范围为 {low} 至 {high}')
        settings[key] = value
    if int(settings['rays']) != settings['rays']:
        raise ValueError('测距射线数量须为整数')
    settings['rays'] = int(settings['rays'])
    return settings


def grid_key(point):
    return tuple(math.floor(value/CELL) for value in point)


def grid_center(cell):
    return tuple(round((index+.5)*CELL,3) for index in cell)


def angle_difference(a, b):
    return (a-b+math.pi)%(2*math.pi)-math.pi


@dataclass
class Lidar:
    config: dict
    random: random.Random
    floor_id: str = None
    next_step: int = 0
    frames: list = field(default_factory=list)
    frame: dict = None
    grid: dict = field(default_factory=dict)
    decision: str = '等待测距'
    blocked_since: int = None
    visible_hits: bool = False
    first_hit_step: int = None
    first_stop_step: int = None
    next_replan: int = 0
    replan_goal: tuple = None
    braking: bool = False
    stopped: bool = False
    stuck_since: int = None
    next_escape: int = 0
    escape_count: int = 0
    interrupted_task: str = None
    unresolvable: str = None
    local_view_key: tuple = None
    local_view: dict = field(default_factory=dict)


class PerceptionExecution:
    def configure_perception(self):
        self.lidars = {robot.robot_id:Lidar(sensor_settings(self.models[self.robot_instances[robot.robot_id]['model_id']]['sensors']),
                                           random.Random('1000:'+robot.robot_id)) for robot in self.robots}
        self.scene_obstacles = {}
        self.obstacle_bodies = {}
        self.road_closures = {}
        self.observed_blockages = {}
        self._observed_planners = {}
        self.truth_guard_active = set()
        # 行人自主移动：按楼层缓存"人用"的几何检查器，随机源固定种子便于复现
        self._people_planners = {}
        self._cart_planners = {}
        self._people_random = random.Random('people:1000')
        # 机器人正在处理障碍（交涉/搬运）期间原地不动，处理完再继续原队列
        self.handling_until = {}
        self._push_marks = {}
        self.perception_metrics = {robot.robot_id:dict(min_clearance=None, contact_steps=0, truth_interventions=0,
                                                       vehicle_guard_steps=0, escapes=0, blocks=0,
                                                       negotiated=0, pushed=0)
                                   for robot in self.robots}
        self.configure_dstar()

    def configure_dstar(self):
        """D* Lite 执行路径的每车状态。

        每个机器人一个 ``DStarNavigator``（自带栅格与 D* Lite 实例），
        楼层或车型变化时按需重建；统计量按机器人汇总进快照，供前端显示。
        """
        self.dstar_navs = {}
        self.dstar_metrics = {robot.robot_id:dict(legs=0, rebuilds=0, replans=0, expansions=0,
                                                  fallbacks=0, last_expanded=0, last_ms=0.,
                                                  last_rebuild_expanded=0, last_reason='',
                                                  dynamic_cells=0, path_len=0,
                                                  floor_id=self.robot_floors[robot.robot_id])
                              for robot in self.robots}

    def _sample_lidar(self, robot, lidar):
        settings = lidar.config
        yaw = self.headings[robot.robot_id]
        half_fov = math.radians(settings['fov']/2)
        origin = (*robot.xy,self.floor_z[lidar.floor_id]+.32)
        angles = [yaw-half_fov+2*half_fov*i/(settings['rays']-1) for i in range(settings['rays'])]
        radius = settings['range']
        ends = [(origin[0]+radius*math.cos(angle),origin[1]+radius*math.sin(angle),origin[2]) for angle in angles]
        p.setCollisionFilterGroupMask(robot.body,-1,0,0, physicsClientId=self.client)
        try:
            hits = p.rayTestBatch([origin]*len(angles),ends,physicsClientId=self.client)
        finally:
            p.setCollisionFilterGroupMask(robot.body,-1,1,-1, physicsClientId=self.client)
        beams = []
        for angle, hit in zip(angles,hits):
            if settings['dropout'] and lidar.random.random()<settings['dropout']:
                continue
            identity, fraction = hit[0],hit[2]
            kind = self.obstacle_bodies.get(identity,'solid' if identity>=0 else 'free')
            distance = radius*fraction
            if settings['noise'] and identity>=0:
                distance = max(0.,min(radius,distance+lidar.random.gauss(0,settings['noise'])))
            point = (origin[0]+distance*math.cos(angle),origin[1]+distance*math.sin(angle))
            beams.append(dict(angle=angle,end=point,kind=kind,distance=distance))
        return dict(step=self.step, floor_id=lidar.floor_id, origin=origin[:2], yaw=yaw, beams=beams)

    def _apply_lidar_frame(self, robot, lidar, frame):
        lidar.frame = frame
        occupied, clear = {}, set()
        x,y = frame['origin']
        for beam in frame['beams']:
            distance, angle, kind = beam['distance'],beam['angle'],beam['kind']
            samples = max(0,math.floor((distance-(CELL if kind!='free' else 0))/CELL))
            for index in range(1,samples+1):
                clear.add(grid_key((x+index*CELL*math.cos(angle),y+index*CELL*math.sin(angle))))
            if kind!='free':
                occupied[grid_key(beam['end'])] = kind
        for key in clear.difference(occupied):
            lidar.grid[key] = ('free',frame['step'])
        for key,kind in occupied.items():
            lidar.grid[key] = (kind,frame['step'])
        visible = any(kind in OBSTACLE_SIZES for kind in occupied.values())
        if visible and not lidar.visible_hits:
            if lidar.first_hit_step is None:
                lidar.first_hit_step = self.step
            self.emit('obstacle_detected',robot,self.task_for(robot),floor_id=lidar.floor_id,
                      scan_step=frame['step'],reason='测距首次看到动态障碍')
        lidar.visible_hits = visible

    def tick_perception(self):
        self._advance_people()
        self.observed_blockages = {identity:report for identity,report in self.observed_blockages.items()
                                  if self.step<report['expires_step']}
        for robot in self.robots:
            lidar = self.lidars[robot.robot_id]
            floor_id = self.robot_floors[robot.robot_id]
            if floor_id != lidar.floor_id:
                lidar.floor_id,lidar.frame,lidar.next_step = floor_id,None,self.step
                lidar.frames.clear()
                lidar.grid.clear()
                lidar.blocked_since = None
                lidar.replan_goal = None
                lidar.stuck_since = None
                lidar.next_escape = 0
                lidar.escape_count = 0
            if floor_id is None:
                continue
            if self.step>=lidar.next_step:
                latency = round(lidar.config['delay']/self.sim_dt)
                lidar.frames.append((self.step+latency,self._sample_lidar(robot,lidar)))
                lidar.next_step = self.step+max(1,round(1/(lidar.config['frequency']*self.sim_dt)))
            while lidar.frames and lidar.frames[0][0]<=self.step:
                self._apply_lidar_frame(robot,lidar,lidar.frames.pop(0)[1])
            max_age = round((lidar.config['ttl']+lidar.config['delay'])/self.sim_dt)
            lidar.grid = {key:value for key,value in lidar.grid.items() if self.step-value[1]<=max_age}
            report = self.observed_blockages.get(robot.robot_id)
            if report and not any(lidar.grid.get(key,('unknown',))[0] in OBSTACLE_SIZES for key in report['cells']):
                del self.observed_blockages[robot.robot_id]

    def _observed_cells(self, lidar):
        return [key for key,(kind,_) in lidar.grid.items() if kind in OBSTACLE_SIZES]

    def _planner_cells(self, robot, lidar):
        """给规划器用的观测格。

        这里**不做**"去掉脚下格子"的处理：真正被堵死的场景（车贴着推车、
        前方是唯一门洞）恰恰需要规划器如实报告"起点就在障碍里、没有路"，
        再由脱困动作先退开、从空位重新规划。若把脚下方格抹掉，规划器会
        给出"从障碍里钻出去"的直线，车一步也开不了。
        """
        return set(self._observed_cells(lidar))

    def perception_speed_limit(self, robot, task, model, direction, desired):
        lidar = self.lidars[robot.robot_id]
        frame = lidar.frame
        if not frame or not frame['beams'] or self.step-frame['step']>(lidar.config['ttl']+lidar.config['delay'])/self.sim_dt:
            lidar.decision = '等待有效测距'
            return 0.
        forward = (math.cos(direction),math.sin(direction))
        margin = self.planners[robot.robot_id].radius+CELL*.75
        beams = [beam for beam in frame['beams'] if abs(angle_difference(beam['angle'],direction))<=math.radians(12)]
        if not beams:
            lidar.decision = '转向完成后确认前方视野'
            return 0.
        age = (self.step-frame['step'])*self.sim_dt
        travel = math.dist(robot.xy,frame['origin'])
        # The visible range also caps speed near occluding geometry.
        visible_beam = min(beams,key=lambda beam:abs(angle_difference(beam['angle'],direction)))
        clear = visible_beam['distance']-travel-margin
        dynamic_clear = math.inf
        for key in self._observed_cells(lidar):
            x,y = grid_center(key)
            dx,dy = x-robot.xy[0],y-robot.xy[1]
            ahead,side = dx*forward[0]+dy*forward[1], dx*forward[1]-dy*forward[0]
            if ahead>=0 and abs(side)<=margin:
                dynamic_clear = min(dynamic_clear,ahead-math.sqrt(max(0.,margin*margin-side*side)))
        # Keep static A* wall following usable at tight corners. Static hits limit lookahead
        # speed, while the known-map swept-footprint check remains the stopping guard.
        if visible_beam['kind']=='free':
            visibility_limit = max(0.,clear)
        else:
            visibility_limit = max(.12,clear)
        response = age+1/lidar.config['frequency']+self.sim_dt
        brake = model['deceleration']
        gap = max(0.,min(visibility_limit,dynamic_clear))
        limit = max(0.,math.sqrt((brake*response)**2+2*brake*gap)-brake*response)
        limited = min(desired,limit)
        braking = dynamic_clear<=visibility_limit and limited<desired-1e-6
        if braking and not lidar.braking:
            self.emit('obstacle_braking',robot,task,floor_id=lidar.floor_id,reason='已测到的障碍进入制动区')
        lidar.braking = braking
        blocked = dynamic_clear<=.06 and desired>0
        if blocked:
            if lidar.blocked_since is None:
                lidar.blocked_since = self.step
            lidar.decision = '停止并等待障碍通行'
            if self.velocities[robot.robot_id]<=.02 and not lidar.stopped:
                if lidar.first_stop_step is None:
                    lidar.first_stop_step = self.step
                lidar.stopped = True
                self.emit('obstacle_stopped',robot,task,floor_id=lidar.floor_id,reason='车辆按测距停车')
        else:
            if lidar.blocked_since is not None:
                self.emit('obstacle_clear',robot,task,floor_id=lidar.floor_id,reason='当前参考方向脱离已观测的堵塞区')
            lidar.blocked_since = None
            lidar.stopped = False
            lidar.decision = '按可见距离限速' if limited<desired-1e-6 else '沿参考路线行驶'
        return limited

    def _cell_boxes(self, cells):
        """观测格 → 规划用的障碍方块。

        方块比格子本身放大到 1.5 倍（0.2 → 0.3 m）。原因：规划器只按车身半径
        0.37 m 膨胀，而测距制动用的是 ``半径 + 0.75 格`` ≈ 0.52 m。两边的余量
        不一致时，规划器会给出"数学上能过、车实际不敢过"的缝（实测在 1.9 m
        门洞里反复倒车），车就在门口来回蹭。把观测格按同样的余量撑开，
        规划出来的每一条路才真的是车能开的路。
        """
        width = CELL*1.5
        return [dict(id=f'scan-{key[0]}-{key[1]}',x=grid_center(key)[0],y=grid_center(key)[1],
                     width=width,height=width,rotation=0) for key in sorted(cells)]

    def closures_on(self, floor_id):
        return [data for data in self.road_closures.values() if data['floor_id']==floor_id]

    def planning_on(self, floor_id, model, baseline=None):
        cells = {key for report in self.observed_blockages.values() if report['floor_id']==floor_id
                 for key in report['cells']}
        if not cells:
            return baseline or self.planner_on(floor_id,model)
        baseline = baseline or self.planner_on(floor_id,model)
        key = floor_id,model['id']
        signature = baseline,frozenset(cells)
        cached = self._observed_planners.get(key)
        if cached is None or cached[0]!=signature:
            cached = signature,Planner(self.floors[floor_id],model,
                extra_rectangles=[*self.closures_on(floor_id),*self._cell_boxes(cells)])
            self._observed_planners[key] = cached
        return cached[1]

    # ------------------------------------------------------ D* Lite 执行路径
    def dstar_navigator(self, robot):
        """取（必要时新建）这台车在当前楼层的 D* Lite 衔接器。"""
        identity = robot.robot_id
        floor_id = self.robot_floors[identity]
        model_id = self.robot_instances[identity]['model_id']
        entry = self.dstar_navs.get(identity)
        if entry is None or entry['floor_id']!=floor_id or entry['model_id']!=model_id:
            entry = dict(floor_id=floor_id, model_id=model_id,
                         nav=DStarNavigator(self.floors[floor_id], self.models[model_id]))
            self.dstar_navs[identity] = entry
        return entry['nav']

    def dstar_route(self, robot, goal):
        """用 D* Lite 算当前楼层的一段执行路径。

        观测到的动态障碍（``observed_blockages``，可能是本车也可能是他车上报的）
        会先被压进栅格，再走增量更新，因此"机器人前进"和"多看见一个障碍"
        都只修复受影响的那几格，不重搜全图。

        任何失败（不连通、折线过不了安全校验、算法异常）都只返回空路径，
        由调用方回退原有 A*；本函数不会抛异常打断仿真。
        """
        identity = robot.robot_id
        floor_id = self.robot_floors[identity]
        model = self.models[self.robot_instances[identity]['model_id']]
        nav = self.dstar_navigator(robot)
        observed = [grid_center(cell) for report in self.observed_blockages.values()
                    if report['floor_id']==floor_id for cell in report['cells']]
        try:
            result = nav.route(robot.xy, goal, self.planning_on(floor_id, model), observed)
        except (ValueError, RuntimeError) as exc:
            result = dict(path=[], stats=dict(expanded=0, ms=0.), source='dstar', reason=str(exc))
        metrics = self.dstar_metrics[identity]
        metrics.update(nav.metrics)
        metrics['last_expanded'] = result['stats'].get('expanded', 0)
        metrics['last_ms'] = result['stats'].get('ms', 0.)
        metrics['last_reason'] = result['reason']
        metrics['floor_id'] = floor_id
        return result

    def dstar_refine_leg(self, robot):
        """任务分发刚把一条腿交给车辆时，先把 D* Lite 的搜索状态"预热"。

        只建实例、算一次完整搜索，**不改动** ``robot.path``：

        - 首次路由沿用原有 A*，与调度估算完全一致；
        - 电梯进出、窄通道让行、回充对接这些特殊流程都依赖原路径的形状
          （例如出梯段只有 1 个路点，到达判定用的是放宽半径），
          换掉会改变这些联锁的时序，属于不必要的行为变更。

        预热的价值在于：真正遇到动态障碍时，实例的终点没变、栅格已建好，
        只剩 ``move_start`` + ``update_cells``，也就是纯增量重规划。
        没有预热的话，第一次避障就从零搜全图，增量优势等于不存在。
        """
        if not robot.path or self.robot_floors[robot.robot_id] is None:
            return
        if robot.robot_id in self.elevator_requests or self.robot_has_passage(robot.robot_id):
            return
        floor = self.floors[self.robot_floors[robot.robot_id]]
        if abs(robot.xy[0])>floor['width']/2 or abs(robot.xy[1])>floor['height']/2:
            # 车辆还在电梯井里或跨层途中，坐标不属于这张图，预热没有意义
            return
        goal = tuple(robot.path[-1])
        if math.dist(robot.xy, goal)<.02:
            return
        self.dstar_route(robot, goal)

    # ------------------------------------------------------ 卡死检测与脱困
    def perception_note_motion(self, robot, moved):
        """记录一步的实际位移，用来发现"有路径却一步也走不动"的卡死。

        只在"看得到堵塞 + 真的没位移"时计时：差速车在原地对准下一个路点时
        也不产生位移，那是正常动作，不能当成卡死。
        """
        lidar = self.lidars[robot.robot_id]
        if moved>STUCK_MOVE_EPS:
            lidar.stuck_since = None
            if moved>STUCK_PROGRESS_RESET:
                lidar.escape_count = 0
            return
        if lidar.blocked_since is None:
            lidar.stuck_since = None
            return
        if lidar.stuck_since is None:
            lidar.stuck_since = self.step

    def _point_clear_of_obstacles(self, robot, point, ignore=None):
        """静默版的动态障碍间距检查：试算候选点时不写 truth_intervention 指标。

        ``ignore`` 用于"要挪走的那件障碍自己"——否则永远算它离自己太近。
        """
        floor_id = self.robot_floors[robot.robot_id]
        radius = self.planners[robot.robot_id].radius
        for item in self.scene_obstacles.values():
            if item is ignore or item['floor_id']!=floor_id:
                continue
            x,y = item['xy']
            w,h = item['size'][:2]
            if math.hypot(max(abs(point[0]-x)-w/2,0),max(abs(point[1]-y)-h/2,0))-radius<=.02:
                return False
        return True

    def _point_clear_of_vehicles(self, robot, point):
        floor_id = self.robot_floors[robot.robot_id]
        for other in self.robots:
            if other is robot or self.robot_floors[other.robot_id]!=floor_id:
                continue
            if math.dist(point,other.xy)<=self.planners[robot.robot_id].radius+self.planners[other.robot_id].radius:
                return False
        return True

    # ------------------------------------------------------ 障碍处置流程
    def blocking_obstacle(self, robot):
        """找出这台车正前方挡路的那个场景障碍（够近才算）。"""
        identity = robot.robot_id
        floor_id = self.robot_floors[identity]
        heading = self.headings[identity]
        reach = self.planners[identity].radius+1.1
        best = None
        for data in self.scene_obstacles.values():
            if data['floor_id']!=floor_id:
                continue
            dx,dy = data['xy'][0]-robot.xy[0],data['xy'][1]-robot.xy[1]
            distance = math.hypot(dx,dy)
            if distance>reach+max(data['size'][:2])/2:
                continue
            if distance>1e-6 and dx*math.cos(heading)+dy*math.sin(heading)<-0.1:
                continue                       # 在车后面，不算挡路
            if best is None or distance<best[0]:
                best = (distance,data)
        return best[1] if best else None

    def remaining_visits(self, task):
        """这项任务所属巡查还剩几床没做——用于"断点续跑"的进度显示。"""
        spec = self.task_specs.get(task.task_id, {})
        patrol = spec.get('patrol_id')
        if not patrol:
            return None
        return sum(1 for item in self.tasks
                   if self.task_specs.get(item.task_id,{}).get('patrol_id')==patrol
                   and item.status!='completed')

    def note_interrupted(self, robot, task):
        """把"任务被障碍打断、当前床位进度保留"这件事记到事件里。"""
        lidar = self.lidars[robot.robot_id]
        if lidar.interrupted_task==task.task_id:
            return
        lidar.interrupted_task = task.task_id
        self.emit('task_interrupted',robot,task,remaining=self.remaining_visits(task),
                  reason='通路被堵，本床任务暂停，进度保留')

    def note_resumed(self, robot, task):
        """障碍解除后恢复执行：任务单与队列顺序都没动，从断点继续。"""
        lidar = self.lidars[robot.robot_id]
        if lidar.interrupted_task!=task.task_id:
            return
        lidar.interrupted_task = None
        self.emit('task_resumed',robot,task,remaining=self.remaining_visits(task),
                  reason='障碍已处置，回到原任务队列从断点继续')

    def _free_spot_near(self, floor_id, origin, radius, prefer, avoid=(), tries=24):
        """在 origin 附近找一个能站人/能放推车的空位。"""
        planner = self.people_planner(floor_id)
        for index in range(tries):
            angle = prefer+(index%2- .5)*0.9*(1+index//2)
            offset = radius*(1+0.12*(index//4))
            point = (round(origin[0]+offset*math.cos(angle),3),
                     round(origin[1]+offset*math.sin(angle),3))
            if not planner.free(point) or not planner.segment(origin,point):
                continue
            if any(math.dist(point,item)<.45 for item in avoid):
                continue
            return point
        return None

    def _negotiate_person(self, robot, task, data):
        """行人：可交涉对象——说一声就自己让开，走到旁边继续走。"""
        identity = robot.robot_id
        heading = self.headings[identity]
        spot = self._free_spot_near(data['floor_id'],robot.xy,1.9,heading+math.pi/2,
                                    avoid=[robot.xy])
        if spot is None:
            return False
        data['target'] = spot
        data['wander'] = False
        data['wander_goal'] = None
        data['pause_until'] = 0
        data['handled_at'] = self.step
        self._clear_observed(identity)
        # 行人让行要时间（走路 1.15 m/s）：这段时间车原地等，不然 0.8 s 后就
        # 又判定"贴住了"，一遍一遍重复交涉同一个行人。
        walk = math.dist(data['xy'],spot)/PERSON_WALK_SPEED
        hold = round((walk+1.2)/self.sim_dt)
        self.handling_until[identity] = self.step+max(4,hold)
        robot.path = []
        self._set_dispatch_wait(task,'正在与挡路的行人交涉，对方让行后按原队列继续')
        self.note_interrupted(robot,task)
        self.perception_metrics[identity]['negotiated'] += 1
        self.emit('obstacle_negotiated',robot,task,obstacle_id=data['id'],
                  floor_id=data['floor_id'],to=list(spot),
                  reason='已与行人交涉，行人自行让行')
        return True

    def cart_planner(self, floor_id):
        """推车的几何检查器：用推车自己的脚印判墙体、家具和禁行区。"""
        planner = self._cart_planners.get(floor_id)
        if planner is None:
            planner = Planner(self.floors[floor_id],CART_MODEL,resolution=.1)
            self._cart_planners[floor_id] = planner
        return planner

    def _obstacle_planner(self, data):
        return self.cart_planner(data['floor_id']) if data['kind']=='cart' else self.people_planner(data['floor_id'])

    def _clear_of_travel_line(self, point, origin, goal):
        """point 离 origin→goal 这条通行直线有多远（够远才算把路让开）。"""
        if goal is None:
            return 0.
        dx,dy = goal[0]-origin[0],goal[1]-origin[1]
        length = math.hypot(dx,dy)
        if length<1e-6:
            return math.dist(point,origin)
        span = min(length,4.)
        ux,uy = dx/length,dy/length
        reach = max(0.,min(span,(point[0]-origin[0])*ux+(point[1]-origin[1])*uy))
        return math.dist(point,(origin[0]+reach*ux,origin[1]+reach*uy))

    def _push_cart(self, robot, task, data, goal=None):
        """推车：可移动物体——由机器人把它推到旁边不会挡路的空位。

        候选点按位移从小到大试，第一个"推过去之后车确实能走通"的位置就是
        答案：门洞口的推车往侧边挪几十厘米，缝隙就够车过了，不需要推到 2 m
        开外。判"能不能走通"用的是真规划器 + 把推车当成一块新障碍重算一次
        路线，所以不会出现"推完还挡着、过两秒再推一遍"的反复搬运。
        所有候选都不行就如实返回 False，交给等待流程。
        """
        identity = robot.robot_id
        floor_id = data['floor_id']
        planner = self.cart_planner(floor_id)
        radius = planner.radius
        origin = tuple(robot.xy)
        # 连着搬了几次都没换来通行（比如整条走廊只有一条道）：不再反复折腾，
        # 如实退回"原地等待"，提示人工把推车挪走。
        mark = self._push_marks.get(identity)
        if mark is None:
            self._push_marks[identity] = (origin,0)
        elif math.dist(mark[0],origin)<PUSH_PROGRESS_MIN:
            self._push_marks[identity] = (mark[0],mark[1]+1)
            if mark[1]+1>=PUSH_FAIL_LIMIT:
                self.emit('obstacle_unresolvable',robot,task,obstacle_id=data['id'],floor_id=floor_id,
                          kind='cart',reason='推车挪了几次仍然过不去，改回原地等待（可人工移走推车）')
                return False
        else:
            self._push_marks[identity] = (origin,0)
        target = goal or (robot.path[-1] if robot.path else None) or tuple(task.goal)
        # 车只有"往前推"这一个动作：只能把推车往远离自己的方向送，
        # 不能把它往自己身上拉——否则推到一半就顶在自己身上了。
        span = math.dist(data['xy'],robot.xy)
        if span>1e-6:
            away = ((data['xy'][0]-robot.xy[0])/span,(data['xy'][1]-robot.xy[1])/span)
        else:
            away = (math.cos(self.headings[identity]),math.sin(self.headings[identity]))
        candidates = []
        for index in range(24):
            angle = index*math.pi/12
            if math.cos(angle)*away[0]+math.sin(angle)*away[1]<-.15:
                continue
            for distance in (.7,1.,1.3,1.6,1.95,2.3):
                point = (round(data['xy'][0]+distance*math.cos(angle),3),
                         round(data['xy'][1]+distance*math.sin(angle),3))
                if math.dist(point,data['xy'])<radius*.85:
                    continue
                if math.dist(point,robot.xy)<radius+self.planners[identity].radius+.1:
                    continue
                if not self._point_clear_of_obstacles(robot,point,ignore=data):
                    continue
                if not self._point_clear_of_vehicles(robot,point):
                    continue
                if not self._obstacle_can_stand(data,point,reachable_from=data['xy']):
                    continue
                # 位移最小优先；同样距离时挑让得更干净的（离通行直线更远的）
                candidates.append((distance,-round(min(self._clear_of_travel_line(point,origin,target),4.),2),angle,point))
        if not candidates:
            return False
        candidates.sort(key=lambda item:(item[0],item[1]))
        model = self.models[self.robot_instances[identity]['model_id']]
        chosen = None
        for distance,_,angle,point in candidates[:PUSH_TRIAL_LIMIT]:
            # 试算时把推车当障碍并额外放大 0.3 m：留出余量，免得"勉强算得通"
            # 的落点到了物理仿真里又被车蹭住。
            box = dict(kind='wall',x=point[0],y=point[1],
                       width=max(data['size'][:2])+.3,height=min(data['size'][:2])+.3,
                       rotation=math.degrees(angle),z=0.)
            trial = Planner(self.floors[floor_id],model,
                            extra_rectangles=[*self.closures_on(floor_id),box])
            if trial.route(robot.xy,target)['path']:
                chosen = (distance,angle,point)
                break
        if chosen is None:
            return False
        distance,angle,point = chosen
        data['target'] = point
        data['wander'] = False
        data['wander_goal'] = None
        data['pause_until'] = 0
        data['pushed_by'] = identity
        data['heading'] = angle
        data['handled_at'] = self.step
        self._clear_observed(identity)
        # 搬运期间车原地不动：推车是一帧一帧挪过去的（见 _advance_cart），
        # 车要是同时往前开就会撞上去，看起来像两个物体互相穿模。
        hold = max(4,round(distance/CART_PUSH_SPEED/self.sim_dt)+4)
        self.handling_until[identity] = self.step+hold
        robot.path = []
        self._set_dispatch_wait(task,'正在搬运挡路的推车，搬完按原队列从断点继续')
        self.note_interrupted(robot,task)
        self.perception_metrics[identity]['pushed'] += 1
        self.emit('obstacle_pushed',robot,task,obstacle_id=data['id'],floor_id=floor_id,
                  to=list(point),distance=round(distance,2),
                  reason='机器人把推车推到旁边的空位，通路恢复')
        return True

    def _move_obstacle_body(self, data, point):
        data['xy'] = point
        z = self.floor_z[data['floor_id']]+data['size'][2]/2
        yaw = data.get('heading') or 0.
        p.resetBasePositionAndOrientation(data['body'],[*point,z],
            p.getQuaternionFromEuler([0,0,yaw]),physicsClientId=self.client)

    def _clear_observed(self, identity):
        """障碍被处理掉以后，把它的观测证据立刻作废（栅格格点等 TTL 自然过期）。"""
        self.observed_blockages.pop(identity,None)
        lidar = self.lidars[identity]
        lidar.stuck_since = None
        lidar.blocked_since = None
        lidar.replan_goal = None
        lidar.escape_count = 0
        lidar.next_replan = self.step

    def note_unresolvable(self, robot, task, kind, reason):
        """把"这类障碍靠车自己解决不了"如实报一次（同一原因不刷屏）。"""
        lidar = self.lidars[robot.robot_id]
        if lidar.unresolvable==reason:
            return
        lidar.unresolvable = reason
        self.emit('obstacle_unresolvable',robot,task,kind=kind,
                  floor_id=self.robot_floors[robot.robot_id],reason=reason)

    def resolve_obstacle(self, robot, task, goal=None):
        """机器人遇到障碍时的处置入口：按类型分流。

        - 行人：可交涉，说一声自己走开；
        - 推车：可移动，机器人把它推到旁边；
        - 管理封路：固定障碍，搬不动也谈不动，只能原地等待解除。

        处置成功返回 True，调用方随即重新规划，任务保持原分配不变，
        因此恢复后仍是"从断点继续执行剩余床位"。
        """
        if getattr(self,'obstacle_response','auto')=='off':
            return False
        block = self.blocking_obstacle(robot)
        if block is None:
            closure = any(item['floor_id']==self.robot_floors[robot.robot_id]
                          for item in self.road_closures.values())
            if closure:
                self.note_unresolvable(robot,task,'closure',
                                       '管理封路是固定障碍，搬不动也谈不动，只能等待解除')
            return False
        if block.get('pending'):
            return False
        if block['kind']=='person':
            return self._negotiate_person(robot,task,block)
        if block['kind']=='cart':
            return self._push_cart(robot,task,block,goal)
        return False

    def escape_maneuver(self, robot, task, goal):
        """贴住障碍又一步都走不动时的脱困动作。

        本项目的车辆只有"转向 + 前进"，没有倒车档：一旦冲进门洞才发现门口
        被推车占了，能做的只有先掉头开出去再重新规划。所以这里按
        "后方 → 斜后方 → 左右侧"的顺序找第一个能站住、能开过去的空位，
        把它当成临时路点（有解的话后面顺接一条到目标的新路线）。

        连续试 ``STUCK_ESCAPE_LIMIT`` 次都脱不了困，就不再来回蹭：如实报告
        「通路被堵、原地等待」，把原因摆到任务队列上，障碍移走后会自动恢复。
        """
        identity = robot.robot_id
        lidar = self.lidars[identity]
        if self.step<lidar.next_escape:
            return False
        if lidar.escape_count>=STUCK_ESCAPE_LIMIT:
            lidar.next_escape = self.step+round(STUCK_ESCAPE_HOLD/self.sim_dt)
            self.perception_metrics[identity]['blocks'] += 1
            self._set_dispatch_wait(task,'前方通路被堵，原地等待可通行路线')
            robot.status = 'waiting'
            self.emit('route_blocked',robot,task,floor_id=self.robot_floors[identity],
                      reason='贴身堵塞且已无退让空间，原地等待通行')
            return False
        heading = self.headings[identity]
        planner = self.planners[identity]
        floor_id = self.robot_floors[identity]
        model = self.models[self.robot_instances[identity]['model_id']]
        routing = self.planning_on(floor_id,model)
        for turn in (math.pi,math.pi-.7,math.pi+.7,math.pi/2,-math.pi/2):
            for distance in (.6,1.):
                angle = heading+turn
                point = (round(robot.xy[0]+distance*math.cos(angle),3),
                         round(robot.xy[1]+distance*math.sin(angle),3))
                if not planner.segment(robot.xy,point):
                    continue
                if not self._point_clear_of_obstacles(robot,point):
                    continue
                if not self._point_clear_of_vehicles(robot,point):
                    continue
                tail = routing.route(point,goal)['path'] if goal else []
                robot.path = [point]+[tuple(waypoint) for waypoint in tail[1:]]
                robot.status = 'moving'
                lidar.escape_count += 1
                lidar.stuck_since = None
                lidar.blocked_since = None
                lidar.replan_goal = None
                lidar.next_replan = self.step
                lidar.next_escape = self.step+round(STUCK_ESCAPE_BACKOFF/self.sim_dt)
                self.perception_metrics[identity]['escapes'] += 1
                self.emit('escape_maneuver',robot,task,floor_id=floor_id,to=point,
                          reason='前方被贴身堵塞，先退开让出空间再重新规划')
                if tail:
                    self.wait_reasons.pop(task.task_id,None)
                    self.emit('route_replanned',robot,task,planner='astar',
                              reason='退开 %d cm 后按观测到的障碍重新绕行'%round(distance*100))
                return True
        lidar.next_escape = self.step+round(STUCK_ESCAPE_BACKOFF/self.sim_dt)
        return False

    def replan_observed_path(self, robot, task):
        lidar = self.lidars[robot.robot_id]
        if not task or robot.robot_id in self.elevator_requests or robot.robot_id in self.yield_paths or self.robot_has_passage(robot.robot_id):
            return
        # 正在处理障碍（交涉行人 / 搬运推车）：车停在原地，等处理动作做完再重算路线。
        hold = self.handling_until.get(robot.robot_id)
        if hold is not None:
            if self.step<hold:
                return
            self.handling_until.pop(robot.robot_id,None)
        if self.step<lidar.next_replan:
            return
        # 只有"看得到堵塞"或"手上有没算完的目标"时才重规划；但车有任务却
        # 连一条路径都没有时也必须每秒重试一次——否则退开之后一旦清掉了
        # 堵塞标记，就会永远停在那里等一个不会到来的路线。
        if lidar.blocked_since is None and lidar.replan_goal is None and robot.path:
            return
        if lidar.blocked_since is not None and (self.step-lidar.blocked_since)*self.sim_dt<.6:
            return
        goal = lidar.replan_goal or (robot.path[-1] if robot.path else tuple(task.goal))
        if goal is None or math.dist(robot.xy,goal)<.05:
            return
        # 原地转向对准下一个路点时先别换路线：差速车对准要 0.8~1.5 s，这期间
        # 雷达看不到正前方以外的东西，观测格会忽有忽无，每次重规划都会算出
        # 一条不同方向的路——车就一直在原地来回掉头（实测能转到天荒地老）。
        if robot.path and self.velocities[robot.robot_id]<.05:
            lead = robot.path[0]
            if math.dist(robot.xy,lead)>1e-6:
                delta = angle_difference(math.atan2(lead[1]-robot.xy[1],lead[0]-robot.xy[0]),
                                         self.headings[robot.robot_id])
                if abs(delta)>.3:
                    lidar.next_replan = self.step+round(.4/self.sim_dt)
                    return
        # 判定"贴住了"：看得见堵塞 + 一步也没挪。这时不再做"局部接回参考路线"
        # （那只是把同一段过不去的缝再算一遍），先让 D* Lite 用最新观测重算；
        # 算不出新路、或算出来还是原来那条，才退开让出空间。
        wedged = (lidar.stuck_since is not None and
                  (self.step-lidar.stuck_since)*self.sim_dt>=STUCK_ESCAPE_DELAY)
        previous_lead = tuple(robot.path[0]) if robot.path else None
        model = self.models[self.robot_instances[robot.robot_id]['model_id']]
        lidar.next_replan = self.step+round(1/self.sim_dt)
        cells = set(self._planner_cells(robot,lidar))
        if cells and lidar.blocked_since is not None:
            report = dict(floor_id=lidar.floor_id,cells=sorted(cells),expires_step=self.step+round(2/self.sim_dt))
            if robot.robot_id not in self.observed_blockages:
                self.emit('blockage_reported',robot,task,**report,reason='持续测得堵塞，向规划器发布局部观测证据')
                self.emit('route_invalidated',robot,task,reason='测距证据与参考路线冲突')
            self.observed_blockages[robot.robot_id] = report
        # First try reconnecting to a nearby reference waypoint, then replan the full floor leg.
        cells.update(key for report in self.observed_blockages.values() if report['floor_id']==lidar.floor_id
                     for key in report['cells'])
        planner = Planner(self.floors[lidar.floor_id],model,extra_rectangles=[*self.closures_on(lidar.floor_id),*self._cell_boxes(cells)])
        for index,waypoint in enumerate(robot.path[:-1] if not wedged else ()):
            if math.dist(robot.xy,waypoint)>2.5:
                break
            suffix = robot.path[index:]
            if not all(planner.segment(a,b) for a,b in zip(suffix,suffix[1:])):
                continue
            local = planner.route(robot.xy,waypoint)['path']
            if local:
                robot.path = local+suffix[1:]
                self.emit('route_replanned',robot,task,reason='局部绕行后接回参考路线')
                self.wait_reasons.pop(task.task_id,None)
                lidar.replan_goal = None
                lidar.blocked_since = None
                return
        # D* Lite 优先：格子增量重规划；只有它算不出来时才用 A* 全图重搜兜底。
        route = self.dstar_route(robot,goal)
        source = 'dstar_lite'
        path = route['path']
        if not path:
            path = planner.route(robot.xy,goal)['path']
            source = 'astar'
        if path and wedged and previous_lead is not None and math.dist(path[0],previous_lead)<.05:
            # 卡住的时候还算出"一样的下一个路点"：这条路已经证明过不去，
            # 再来一次只会得到同样的结果，直接进入脱困。
            path = []
        if path:
            robot.path = path
            if source=='dstar_lite':
                self.emit('route_replanned',robot,task,
                          reason='D* Lite 增量重规划（本次扩展 %d 个节点）'%route['stats'].get('expanded',0),
                          planner='dstar_lite',expanded=route['stats'].get('expanded',0))
            else:
                self.emit('route_replanned',robot,task,reason='根据已发布管理事件和观测证据重规划楼层路线',
                          planner='astar')
            self.wait_reasons.pop(task.task_id,None)
            lidar.replan_goal = None
            lidar.blocked_since = None
            self.note_resumed(robot,task)
        elif wedged:
            if self.resolve_obstacle(robot,task,goal):
                # 障碍处置成功：保留原任务与队列顺序，处理动作做完后立即重算路线
                lidar.replan_goal = tuple(goal)
                lidar.next_replan = max(self.step,self.handling_until.get(robot.robot_id,self.step))
                lidar.escape_count = 0
            elif not self.escape_maneuver(robot,task,goal):
                lidar.replan_goal = tuple(goal)
                self._set_dispatch_wait(task,'前方通路被堵，原地等待可通行路线')
                self.note_interrupted(robot,task)
        else:
            lidar.replan_goal = tuple(goal)
            if any(item['floor_id']==lidar.floor_id for item in self.road_closures.values()):
                self.note_unresolvable(robot,task,'closure',
                                       '管理封路是固定障碍，搬不动也谈不动，只能等待解除')
            self._set_dispatch_wait(task,'已知堵塞或封路，等待可通行路线')

    def _scene_pose(self, data, size):
        floor_id = data.get('floor_id')
        x,y = data.get('x'),data.get('y')
        if floor_id not in self.floors or any(type(v) not in (int,float) or not math.isfinite(v) for v in (x,y)):
            raise ValueError('请选择楼层并填写有效的米制坐标')
        floor = self.floors[floor_id]
        if abs(x)+size[0]/2>floor['width']/2 or abs(y)+size[1]/2>floor['height']/2:
            raise ValueError('障碍物必须放在楼层范围内')
        return floor_id,(x,y)

    def _scene_overlaps_robot(self, floor_id, point, size):
        radius = math.hypot(*size[:2])/2
        return any(self.robot_floors[robot.robot_id]==floor_id and
                   math.dist(robot.xy,point)<radius+self.planners[robot.robot_id].radius
                   for robot in self.robots)

    def perception_command(self, command):
        if command.get('run_id',self.run_id)!=self.run_id:
            raise ValueError('巡查运行已切换，请刷新视图')
        identity = command.get('id')
        if not isinstance(identity,str) or not identity.strip() or len(identity)>32:
            raise ValueError('障碍或封路编号须为 1 至 32 个字符')
        action = command['action']
        if action in ('set_road_closure','clear_road_closure'):
            self._change_road_closure(command,identity)
            return
        previous = self.scene_obstacles.get(identity)
        if action=='remove_obstacle':
            if previous:
                p.removeBody(previous['body'],physicsClientId=self.client)
                del self.obstacle_bodies[previous['body']]
                del self.scene_obstacles[identity]
                self.emit('obstacle_removed',obstacle_id=identity,floor_id=previous['floor_id'],reason='场景操作移除障碍')
            return
        kind = command.get('kind',previous['kind'] if previous else 'cart')
        if kind not in OBSTACLE_SIZES:
            raise ValueError('仅支持推车和行人')
        size = OBSTACLE_SIZES[kind]
        floor_id,point = self._scene_pose(command,size)
        if self._scene_overlaps_robot(floor_id,point,size):
            raise ValueError('障碍位置与当前车辆重叠')
        if any(item['floor_id']==floor_id and Planner.inside(point,item['geometry'],max(size[:2])/2)
               for item in self.physics_geometry):
            raise ValueError('障碍位置与墙体或家具重叠')
        target = None
        if kind=='person' and command.get('target') is not None:
            target_data = command['target']
            if not isinstance(target_data,list) or len(target_data)!=2:
                raise ValueError('请输入行人终点 X 和 Y')
            _,target = self._scene_pose(dict(floor_id=floor_id,x=target_data[0],y=target_data[1]),size)
        if previous:
            p.removeBody(previous['body'],physicsClientId=self.client)
            del self.obstacle_bodies[previous['body']]
        body = self.body((*point,self.floor_z[floor_id]+size[2]/2),size,
                         (1,.56,.13,1) if kind=='cart' else (.7,.3,.65,1))
        # 行人：只给初始位置也让它自己走。target 是"顺路先去一下"的可选终点，
        # wander 缺省为"没有终点就自主徘徊"；显式给 wander=False 才完全静止。
        wander = command.get('wander')
        if not isinstance(wander,bool):
            wander = kind=='person' and target is None
        self.scene_obstacles[identity] = dict(id=identity,kind=kind,floor_id=floor_id,xy=point,
                                              size=size,body=body,target=target,home=point,
                                              wander=wander,wander_goal=None,pause_until=0,
                                              heading=0.,handled_at=0)
        self.obstacle_bodies[body] = kind
        self.emit('obstacle_moved' if previous else 'obstacle_added',obstacle_id=identity,
                  floor_id=floor_id,xy=point,kind=kind,reason='场景真值已更新，等待车辆扫描发现')

    # ------------------------------------------------------ 行人自主移动
    def people_planner(self, floor_id):
        """行人的几何检查器：用 0.35 m 的"脚印"判墙、家具和床。"""
        planner = self._people_planners.get(floor_id)
        if planner is None:
            planner = Planner(self.floors[floor_id],PERSON_MODEL,resolution=.1)
            self._people_planners[floor_id] = planner
        return planner

    def _obstacle_can_stand(self, data, point, reachable_from=None, margin=.15):
        """这个障碍（人/推车）用自己的身体能不能站到、走到 point。"""
        planner = self._obstacle_planner(data)
        if reachable_from is not None and not planner.segment(reachable_from,point):
            return False
        if not planner.free(point):
            return False
        half = max(data['size'][:2])/2
        for other in self.scene_obstacles.values():
            if other is data or other['floor_id']!=data['floor_id']:
                continue
            if math.dist(point,other['xy'])<half+max(other['size'][:2])/2:
                return False
        return not any(self.robot_floors[robot.robot_id]==data['floor_id'] and
                       math.dist(point,robot.xy)<half+self.planners[robot.robot_id].radius+margin
                       for robot in self.robots)

    def person_blocked(self, data, point, reachable_from=None):
        """行人能不能走到/站在 point：墙体家具、其他障碍、车辆都算阻挡。"""
        return not self._obstacle_can_stand(data,point,reachable_from,margin=0.)

    def person_wander_goal(self, data):
        """在初始位置附近挑一个走得到、站得下的点；挑不到就这一轮原地停一下。"""
        home = data['home']
        for _ in range(24):
            angle = self._people_random.uniform(-math.pi,math.pi)
            distance = self._people_random.uniform(.9,PERSON_WANDER_RADIUS)
            point = (round(home[0]+distance*math.cos(angle),3),
                     round(home[1]+distance*math.sin(angle),3))
            if not self.person_blocked(data,point,reachable_from=data['xy']):
                return point
        return None

    def _people_pause(self, data, low, high):
        data['pause_until'] = self.step+max(1,round(self._people_random.uniform(low,high)/self.sim_dt))

    def _advance_people(self):
        """推进场景里的动态障碍：行人自己走，推车被推着走。

        行人规则很简单，但能保证"给了初始位置就会动"：

        1. 有 ``target``（用户在界面上填了终点）就先走到终点；
        2. 到终点或本来就没有终点——只要 ``wander`` 为真——就围绕初始位置
           随机挑一个空位走过去，到了停 0.35~1.6 s，再挑下一个；
        3. 每一步都先做扫掠检查：穿墙、撞家具、踩到车、撞到别的障碍都会
           让这一步作废并重新选点，所以行人不会把别的模块搞乱。

        推车没有自主移动能力：只有被机器人推（``_push_cart`` 设了 ``target``）
        时才一帧一帧挪过去；中途被挡住就停下并如实报告搬运失败。
        """
        for data in list(self.scene_obstacles.values()):
            if data['kind']=='person':
                self._advance_person(data)
            elif data.get('target') is not None:
                self._advance_cart(data)

    def _advance_person(self, data):
        if self.step<data.get('pause_until',0):
            return
        if data['target'] is None and not data.get('wander'):
            return
        goal = data['target'] if data['target'] is not None else data.get('wander_goal')
        if goal is not None and math.dist(data['xy'],goal)<=1e-6:
            goal = None
        if goal is None:
            if data['target'] is not None:      # 走到用户给的终点了
                data['target'] = None
                if not data.get('wander'):
                    return
            goal = data['wander_goal'] = self.person_wander_goal(data)
            if goal is None:
                self._people_pause(data,.4,.8)
                return
        start = data['xy']
        travelled = math.dist(start,goal)
        step = min(travelled,PERSON_WALK_SPEED*self.sim_dt)
        fraction = step/max(travelled,1e-9)
        point = (start[0]+(goal[0]-start[0])*fraction,start[1]+(goal[1]-start[1])*fraction)
        if self.person_blocked(data,point,reachable_from=start):
            # 半路被占（车停过来、别人走过来）：放弃这一轮，停一下再选点。
            # 连续 1.5 s 都被挡（比如给的终点在墙另一边）就转成自主徘徊，
            # 免得行人在原地傻站着不动。
            if data.get('blocked_at') is None:
                data['blocked_at'] = self.step
            data['wander_goal'] = None
            if (self.step-data['blocked_at'])*self.sim_dt>1.5:
                data['target'] = None
                data['wander'] = True
                data['blocked_at'] = None
            self._people_pause(data,.3,.8)
            return
        data['blocked_at'] = None
        data['heading'] = math.atan2(goal[1]-start[1],goal[0]-start[0])
        self._move_obstacle_body(data,point)
        if fraction>=1.:
            if data['target'] is not None and math.dist(point,data['target'])<=1e-6:
                data['target'] = None
            else:
                data['wander_goal'] = None
                self._people_pause(data,*PERSON_PAUSE_RANGE)

    def _advance_cart(self, data):
        """被机器人推着走的推车：按 ``CART_PUSH_SPEED`` 逐帧推进。"""
        start,goal = data['xy'],tuple(data['target'])
        travelled = math.dist(start,goal)
        if travelled<=1e-6:
            data['target'] = None
            return
        step = min(travelled,CART_PUSH_SPEED*self.sim_dt)
        fraction = step/travelled
        point = (start[0]+(goal[0]-start[0])*fraction,start[1]+(goal[1]-start[1])*fraction)
        if not self._obstacle_can_stand(data,point,reachable_from=start,margin=0.):
            data['target'] = None
            self.emit('obstacle_push_aborted',obstacle_id=data['id'],floor_id=data['floor_id'],
                      reason='推车半路被挡住，停止搬运，等下一轮重新规划')
            return
        self._move_obstacle_body(data,point)
        if fraction>=1.:
            data['target'] = None

    def _change_road_closure(self, command, identity):
        old = self.road_closures.get(identity)
        if command['action']=='clear_road_closure':
            if old is None:
                return
            del self.road_closures[identity]
            floors = {old['floor_id']}
        else:
            width,height = command.get('width'),command.get('height')
            if any(type(value) not in (int,float) or not math.isfinite(value) or value<=0 for value in (width,height)):
                raise ValueError('封路范围须为正数')
            floor_id,point = self._scene_pose(command,(width,height))
            if self._scene_overlaps_robot(floor_id,point,(width,height)):
                raise ValueError('封路范围不能覆盖当前车辆')
            floors = {floor_id} | ({old['floor_id']} if old else set())
            self.road_closures[identity] = dict(id=identity,floor_id=floor_id,x=point[0],y=point[1],
                                                width=width,height=height,rotation=0)
        self.floor_planners = {key:planner for key,planner in self.floor_planners.items() if key[0] not in floors}
        self.emit('road_closure_changed',closure_id=identity,floor_ids=sorted(floors),
                  blocked=identity in self.road_closures,reason='管理封路立即更新已知通行规则')
        for robot in self.robots:
            floor_id = self.robot_floors[robot.robot_id]
            if floor_id not in floors:
                continue
            model = self.models[self.robot_instances[robot.robot_id]['model_id']]
            self.planners[robot.robot_id] = self.planner_on(floor_id,model)
            if robot.path and robot.robot_id not in self.elevator_requests and not self.robot_has_passage(robot.robot_id):
                lidar = self.lidars[robot.robot_id]
                lidar.replan_goal = tuple(robot.path[-1])
                lidar.next_replan = self.step
                self.emit('route_invalidated',robot,self.task_for(robot),reason='管理事件改变通行状态')

    def dynamic_safety_clear(self, robot, task, position):
        """Simulator interlock only. Contacts and guards do not feed either planner or lidar."""
        if position==robot.xy:
            return True
        floor_id = self.robot_floors[robot.robot_id]
        radius = self.planners[robot.robot_id].radius
        for item in self.scene_obstacles.values():
            if item['floor_id']!=floor_id:
                continue
            x,y = item['xy']
            w,h = item['size'][:2]
            gap = math.hypot(max(abs(position[0]-x)-w/2,0),max(abs(position[1]-y)-h/2,0))-radius
            if gap<=0:
                self._truth_intervention(robot,task,'truth_interventions','物理安全层拦截可能碰撞的动态障碍')
                self.lidars[robot.robot_id].decision = '物理安全拦截'
                return False
        self.truth_guard_active.discard((robot.robot_id,'truth_interventions'))
        return True

    def vehicle_safety_clear(self, robot, task, position):
        identity = robot.robot_id
        floor_id = self.robot_floors[identity]
        for other in self.robots:
            if other is robot or self.robot_floors[other.robot_id]!=floor_id:
                continue
            radius = self.planners[identity].radius+self.planners[other.robot_id].radius
            if math.dist(position,other.xy)<=radius:
                if position!=robot.xy:
                    self._truth_intervention(robot,task,'vehicle_guard_steps','原有多车物理间距联锁')
                return False
        self.truth_guard_active.discard((identity,'vehicle_guard_steps'))
        return True

    def _truth_intervention(self, robot, task, metric, reason):
        identity = robot.robot_id
        self.perception_metrics[identity][metric] += 1
        key = identity, metric
        if key not in self.truth_guard_active:
            self.truth_guard_active.add(key)
            self.emit('truth_intervention',robot,task,floor_id=self.robot_floors[identity],guard=metric,reason=reason)

    def audit_obstacle_clearance(self):
        for robot in self.robots:
            floor_id = self.robot_floors[robot.robot_id]
            metrics = self.perception_metrics[robot.robot_id]
            for obstacle in self.scene_obstacles.values():
                if obstacle['floor_id']!=floor_id:
                    continue
                x,y = obstacle['xy']
                w,h = obstacle['size'][:2]
                gap = math.hypot(max(abs(robot.xy[0]-x)-w/2,0),max(abs(robot.xy[1]-y)-h/2,0))-self.planners[robot.robot_id].radius
                if metrics['min_clearance'] is None or gap<metrics['min_clearance']:
                    metrics['min_clearance'] = round(gap,4)
                if p.getClosestPoints(robot.body,obstacle['body'],0,physicsClientId=self.client):
                    metrics['contact_steps'] += 1

    def perception_snapshot(self):
        observations = {}
        for identity,lidar in self.lidars.items():
            frame = lidar.frame
            key = (frame['step'] if frame else None,len(lidar.grid))
            if lidar.local_view_key != key:
                scan = None if not frame else dict(step=frame['step'],floor_id=frame['floor_id'],
                    origin=tuple(round(value,3) for value in frame['origin']),beams=[
                        dict(end=tuple(round(value,3) for value in beam['end']),kind=beam['kind']) for beam in frame['beams']])
                lidar.local_view = dict(scan=scan,cell_size=CELL,
                    occupied=[grid_center(cell) for cell in self._observed_cells(lidar)],
                    free=[grid_center(cell) for cell,(kind,_) in lidar.grid.items() if kind=='free'])
                lidar.local_view_key = key
            observations[identity] = dict(lidar.local_view,decision=lidar.decision,
                first_hit_step=lidar.first_hit_step,first_stop_step=lidar.first_stop_step)
        return observations
