"""Simulated range observations on the Zhongyi navigation geometry."""
from collections import deque
import math
import random

from .pathfinding import OBSTACLE_RADIUS, Rectangle, coordinates


def body(identity, point, length, width, yaw=0):
    x, y = coordinates(point)
    return Rectangle(dict(id=identity, kind='obstacle', x=x, y=y, length=length,
                          width=width, angle=math.degrees(yaw)))


class RangeSensor:
    def __init__(self, identity, settings):
        self.settings = settings
        self.random = random.Random(identity)
        self.yaw = 0.
        self.point = None
        self.next_scan = 0.
        self.pending = deque()
        self.scan = None

    def update_pose(self, robot):
        point = tuple(robot['point'])
        if robot.get('lift') or (self.point and point[0] != self.point[0]):
            self.pending.clear()
            self.scan = None
            self.next_scan = 0.
        if self.point and self.point[0] == point[0] and point != self.point:
            self.yaw = math.atan2(point[2]-self.point[2], point[1]-self.point[1])
        self.point = point

    def observe(self, step, shapes, floor):
        settings = self.settings
        now = step/60
        if now >= self.next_scan:
            def to_ward(point):
                x, y = point
                return [round(x-floor['width']/2,3), round(floor['height']/2-y,3)]

            origin = to_ward(coordinates(self.point))
            beams = [dict(end=to_ward(point), kind=kind) for point,kind in self.beams(shapes)]
            scan = dict(step=step, floor_id=floor['id'], origin=origin, height=.32, beams=beams)
            self.pending.append((now+settings['delay'], scan))
            self.next_scan = max(now, self.next_scan+1/settings['frequency'])
        while self.pending and self.pending[0][0] <= now:
            _, self.scan = self.pending.popleft()

    def beams(self, shapes):
        x, y = coordinates(self.point)
        cfg = self.settings
        distance = cfg['range']
        candidates = [(kind, solid) for kind, solid in shapes
                      if abs(solid.x-x) <= solid.rx+distance and abs(solid.y-y) <= solid.ry+distance]
        aperture = math.radians(cfg['fov'])
        for index in range(cfg['rays']):
            if cfg['dropout'] and self.random.random() < cfg['dropout']:
                continue
            angle = self.yaw + aperture*(index/(cfg['rays']-1)-.5)
            dx, dy = math.cos(angle), math.sin(angle)
            end = (x+distance*dx, y+distance*dy)
            nearest, hit = 1., 'free'
            for kind, solid in candidates:
                fraction = solid.hit_fraction((x,y), end, clearance=0)
                if fraction is not None and fraction <= nearest:
                    nearest, hit = fraction, kind
            measured = distance*nearest
            if hit != 'free' and cfg['noise']:
                measured = max(0., min(distance, measured+self.random.gauss(0,cfg['noise'])))
            yield (x+dx*measured, y+dy*measured), hit


def moving_bodies(robots, models, sensors, blocks):
    shapes = {}
    for robot in robots:
        if robot.get('lift'):
            continue
        identity = robot['id']
        model = models[identity]
        shape = body(identity, robot['point'], model['length'], model['width'], sensors[identity].yaw)
        shapes.setdefault(robot['point'][0], []).append(('vehicle', shape))
    for index, point in enumerate(blocks):
        shape = body(f'block-{index}', point, 2*OBSTACLE_RADIUS, 2*OBSTACLE_RADIUS)
        shapes.setdefault(point[0], []).append(('obstacle', shape))
    return shapes
