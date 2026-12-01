"""地图草案 -> IFC4 BIM 模型导出（IfcOpenShell，纯开源，无 Autodesk 依赖）。

把项目自定义地图 document 里的墙、门、床、家具和楼板转换成标准 IFC 构件，
供 Revit / Bonsai / 任意 IFC 查看器打开。只导出几何与基础层级，不含 RVT/DWG。

坐标约定与地图一致：x 向东、y 向北、z 向上，原点在楼层中心；IFC 采用同一右手系。
BIM 语义尺寸（层高、门高、家具高）在地图数据里没有，用下方默认值补齐。
"""
from __future__ import annotations

import math
import tempfile
from io import BytesIO
from pathlib import Path

import numpy as np
import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.geometry
import ifcopenshell.api.project
import ifcopenshell.api.root
import ifcopenshell.api.unit
import ifcopenshell.util.placement

from ward_patrol.maps.geometry import floor_outline

# ---- BIM 默认尺寸（米），地图草案未提供这些语义高度 -------------------------
WALL_HEIGHT = 3.0        # 墙净高
DOOR_HEIGHT = 2.1         # 门高
SLAB_DEPTH = 0.15         # 楼板厚
BED_HEIGHT = 0.8          # 床高
FURN_HEIGHT = 0.6         # 普通家具高
STOREY_GAP = 4.0          # 层间标高，对齐仿真 floor_z = index * 4
MIN_WALL_THICKNESS = 0.12


def _placement_matrix(x: float, y: float, z: float, rotation_deg: float) -> np.ndarray:
    matrix = ifcopenshell.util.placement.rotation(rotation_deg or 0.0, "Z") if rotation_deg else np.eye(4)
    matrix[:, 3][0:3] = (x, y, z)
    return matrix


def _add_wall(model, body, storey, obj, elevation):
    angle = math.radians(obj.get('rotation', 0))
    half = obj['width'] / 2
    cx, sy = math.cos(angle), math.sin(angle)
    p1 = (obj['x'] - half * cx, obj['y'] - half * sy)
    p2 = (obj['x'] + half * cx, obj['y'] + half * sy)
    thickness = max(MIN_WALL_THICKNESS, float(obj.get('height') or MIN_WALL_THICKNESS))
    wall = ifcopenshell.api.root.create_entity(model, ifc_class="IfcWall", name=obj.get('name') or obj['id'])
    ifcopenshell.api.geometry.create_2pt_wall(
        model, element=wall, context=body, p1=p1, p2=p2,
        elevation=elevation, height=WALL_HEIGHT, thickness=thickness)
    ifcopenshell.api.aggregate.assign_object(model, relating_object=storey, products=[wall])


def _add_door(model, body, storey, obj, elevation):
    door = ifcopenshell.api.root.create_entity(model, ifc_class="IfcDoor", name=obj.get('name') or obj['id'])
    rep = ifcopenshell.api.geometry.add_door_representation(
        model, context=body, overall_width=float(obj.get('width') or 0.9),
        overall_height=DOOR_HEIGHT)
    if rep is not None:
        ifcopenshell.api.geometry.assign_representation(model, product=door, representation=rep)
    ifcopenshell.api.geometry.edit_object_placement(
        model, product=door, matrix=_placement_matrix(obj['x'], obj['y'], elevation, obj.get('rotation', 0)), is_si=True)
    ifcopenshell.api.aggregate.assign_object(model, relating_object=storey, products=[door])


def _add_furnishing(model, body, storey, obj, elevation):
    is_bed = obj['kind'] == 'bed'
    height = BED_HEIGHT if is_bed else FURN_HEIGHT
    element = ifcopenshell.api.root.create_entity(
        model, ifc_class="IfcFurnishingElement", name=obj.get('name') or obj['id'])
    rep = ifcopenshell.api.geometry.add_wall_representation(
        model, context=body, length=float(obj['width']),
        thickness=float(obj['height']), height=height)
    ifcopenshell.api.geometry.assign_representation(model, product=element, representation=rep)
    ifcopenshell.api.geometry.edit_object_placement(
        model, product=element, matrix=_placement_matrix(obj['x'], obj['y'], elevation, obj.get('rotation', 0)), is_si=True)
    ifcopenshell.api.aggregate.assign_object(model, relating_object=storey, products=[element])


def document_to_ifc(document: dict):
    """把草案地图 document 转成内存中的 IFC model 对象。"""
    model = ifcopenshell.api.project.create_file()
    project = ifcopenshell.api.root.create_entity(model, ifc_class="IfcProject", name=document.get('name') or '病区模型')
    ifcopenshell.api.unit.assign_unit(model)

    model3d = ifcopenshell.api.context.add_context(model, context_type="Model")
    body = ifcopenshell.api.context.add_context(
        model, context_type="Model", context_identifier="Body",
        target_view="MODEL_VIEW", parent=model3d)

    site = ifcopenshell.api.root.create_entity(model, ifc_class="IfcSite", name="Site")
    building = ifcopenshell.api.root.create_entity(model, ifc_class="IfcBuilding", name="Building")
    ifcopenshell.api.aggregate.assign_object(model, relating_object=project, products=[site])
    ifcopenshell.api.aggregate.assign_object(model, relating_object=site, products=[building])

    for index, floor in enumerate(document.get('floors', [])):
        elevation = index * STOREY_GAP
        storey = ifcopenshell.api.root.create_entity(
            model, ifc_class="IfcBuildingStorey", name=floor.get('name') or f'F{index + 1}')
        ifcopenshell.api.aggregate.assign_object(model, relating_object=building, products=[storey])

        polyline = [[float(x), float(y)] for x, y in floor_outline(floor)]
        slab = ifcopenshell.api.root.create_entity(model, ifc_class="IfcSlab", name=f"{storey.Name}-楼板")
        slab_rep = ifcopenshell.api.geometry.add_slab_representation(
            model, context=body, depth=SLAB_DEPTH, polyline=polyline)
        ifcopenshell.api.geometry.assign_representation(model, product=slab, representation=slab_rep)
        ifcopenshell.api.aggregate.assign_object(model, relating_object=storey, products=[slab])

        for obj in floor.get('objects', []):
            kind = obj.get('kind')
            if kind == 'wall':
                _add_wall(model, body, storey, obj, elevation)
            elif kind == 'door':
                _add_door(model, body, storey, obj, elevation)
            elif kind in ('bed', 'furniture'):
                _add_furnishing(model, body, storey, obj, elevation)

    return model


def export_ifc_bytes(document: dict) -> bytes:
    """导出为 IFC4 文件字节流。"""
    model = document_to_ifc(document)
    with tempfile.NamedTemporaryFile(suffix='.ifc', delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        model.write(str(tmp_path))
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)
