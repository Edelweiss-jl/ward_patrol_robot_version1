import tempfile
import unittest
from pathlib import Path

import ifcopenshell

from ward_patrol.maps.geometry import blank_map
from ward_patrol.map_extract.bim_export import document_to_ifc, export_ifc_bytes


def _document():
    document = blank_map('病区 BIM 测试')
    floor = document['floors'][0]
    floor.update(width=12.0, height=10.0)
    floor['objects'] = [
        dict(id='W1', kind='wall', x=0, y=5.0, width=12.0, height=0.15, rotation=0),
        dict(id='D1', kind='door', wall_id='W1', x=0, y=5.0, width=0.9, height=0.15, rotation=0),
        dict(id='B1', kind='bed', x=-3.0, y=0.0, width=1.05, height=2.1, rotation=0),
        dict(id='F1', kind='furniture', asset='desk', x=3.0, y=-1.0, width=1.5, height=0.8, rotation=90),
    ]
    return document


class BimExportTests(unittest.TestCase):
    def test_ifc_contains_expected_elements(self):
        model = document_to_ifc(_document())
        self.assertEqual(len(model.by_type('IfcProject')), 1)
        self.assertEqual(len(model.by_type('IfcBuildingStorey')), 1)
        self.assertEqual(len(model.by_type('IfcSlab')), 1)
        self.assertEqual(len(model.by_type('IfcWall')), 1)
        self.assertEqual(len(model.by_type('IfcDoor')), 1)
        self.assertEqual(len(model.by_type('IfcFurnishingElement')), 2)

    def test_export_bytes_reopenable(self):
        blob = export_ifc_bytes(_document())
        self.assertIsInstance(blob, bytes)
        self.assertGreater(len(blob), 100)
        with tempfile.NamedTemporaryFile(suffix='.ifc', delete=False) as tmp:
            path = Path(tmp.name)
        try:
            path.write_bytes(blob)
            reload_model = ifcopenshell.open(str(path))
            self.assertEqual(len(reload_model.by_type('IfcWall')), 1)
            self.assertEqual(len(reload_model.by_type('IfcDoor')), 1)
            self.assertEqual(len(reload_model.by_type('IfcFurnishingElement')), 2)
        finally:
            path.unlink(missing_ok=True)

    def test_outline_polyline_maps_to_slab(self):
        document = _document()
        floor = document['floors'][0]
        floor['outline'] = [[-6, -5], [6, -5], [6, 5], [-6, 5]]
        model = document_to_ifc(document)
        slab = model.by_type('IfcSlab')[0]
        # 楼板轮廓应保留多边形顶点
        self.assertIsNotNone(slab.Representation)


if __name__ == '__main__':
    unittest.main()
