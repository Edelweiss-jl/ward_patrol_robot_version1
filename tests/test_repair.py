"""草案后处理规整 repair：门挂墙去重、床成行去重叠、压墙家具剔除、边界收拢、重复件删除。"""
import unittest

from ward_patrol.map_extract.repair import repair_document
from ward_patrol.maps.geometry import validate


def _floor(objects, width=20.0, height=16.0):
    return {'id': 'h1', 'name': '一层', 'width': width, 'height': height,
            'area_defined': True, 'objects': objects}


def _wall(wall_id, x, y, width, rotation=0.0, height=0.2):
    return {'id': wall_id, 'kind': 'wall', 'asset': 'wall', 'name': '墙',
            'x': x, 'y': y, 'width': width, 'height': height, 'rotation': rotation}


def _bed(bed_id, x, y, bed_id_ref=None):
    return {'id': bed_id, 'kind': 'bed', 'asset': 'bed', 'name': '病床',
            'x': x, 'y': y, 'width': 1.05, 'height': 2.1, 'rotation': 0.0,
            'bed_id': bed_id_ref}


def _furn(furn_id, x, y, asset='cabinet', width=0.6, height=0.6):
    return {'id': furn_id, 'kind': 'furniture', 'asset': asset, 'name': '家具',
            'x': x, 'y': y, 'width': width, 'height': height, 'rotation': 0.0}


def _door(door_id, wall_id, x, y, width=0.9):
    return {'id': door_id, 'kind': 'door', 'asset': 'door', 'name': '门',
            'x': x, 'y': y, 'width': width, 'height': 0.15, 'rotation': 0.0,
            'wall_id': wall_id}


class RepairDocumentTests(unittest.TestCase):
    def test_beds_in_same_row_spaced_apart(self):
        objects = [_wall('w1', 0, -7.5, 18),
                   _bed('b1', -0.3, 0.0), _bed('b2', 0.3, 0.0)]
        document, report = repair_document({'floors': [_floor(objects)]})
        beds = [o for o in document['floors'][0]['objects'] if o['kind'] == 'bed']
        self.assertEqual(len(beds), 2)
        gap = abs(beds[1]['x'] - beds[0]['x'])
        self.assertGreaterEqual(gap, 1.05 + 0.25 - 1e-6)
        self.assertGreaterEqual(report['beds_spaced'], 1)

    def test_furniture_overlapping_wall_is_dropped(self):
        objects = [_wall('w1', 0, -7.5, 18),
                   _furn('f1', 0, -7.5), _furn('f2', 3.0, 0.0)]
        document, report = repair_document({'floors': [_floor(objects)]})
        kept = [o['id'] for o in document['floors'][0]['objects'] if o['kind'] == 'furniture']
        self.assertNotIn('f1', kept)
        self.assertIn('f2', kept)
        self.assertGreaterEqual(report['dropped_furniture'], 1)

    def test_bed_pushed_off_wall(self):
        objects = [_wall('w1', 0, -7.5, 18), _bed('b1', 0.0, -7.5)]
        document, report = repair_document({'floors': [_floor(objects)]})
        self.assertGreaterEqual(report['pushed'], 1)
        check = validate(document)
        self.assertTrue(check['valid'], msg=(check['structure'] + check['geometry']))

    def test_door_reattached_to_wall_and_overlap_dropped(self):
        objects = [_wall('w1', 0, -7.5, 18),
                   _door('d1', 'w1', 0.0, -7.5),
                   _door('d2', 'w1', 0.3, -7.5)]
        document, report = repair_document({'floors': [_floor(objects)]})
        doors = [o for o in document['floors'][0]['objects'] if o['kind'] == 'door']
        self.assertEqual(len(doors), 1)
        self.assertEqual(doors[0]['wall_id'], 'w1')
        self.assertGreaterEqual(report['doors_dropped'], 1)
        check = validate(document)
        self.assertTrue(check['valid'], msg=(check['structure'] + check['geometry']))

    def test_door_without_wall_reattaches_to_nearest(self):
        objects = [_wall('w1', 0, -7.5, 18), _door('d1', None, 0.0, -7.5)]
        document, report = repair_document({'floors': [_floor(objects)]})
        doors = [o for o in document['floors'][0]['objects'] if o['kind'] == 'door']
        self.assertEqual(len(doors), 1)
        self.assertEqual(doors[0]['wall_id'], 'w1')
        self.assertEqual(report['doors_kept'], 1)

    def test_duplicate_furniture_removed(self):
        objects = [_wall('w1', 0, -7.5, 18),
                   _furn('f1', 2.0, 1.0), _furn('f2', 2.05, 1.02)]
        document, report = repair_document({'floors': [_floor(objects)]})
        kept = [o['id'] for o in document['floors'][0]['objects'] if o['kind'] == 'furniture']
        self.assertEqual(len(kept), 1)
        self.assertGreaterEqual(report['duplicates'], 1)

    def test_objects_kept_inside_boundary(self):
        objects = [_wall('w1', 0, -7.5, 18), _furn('f1', 12.0, 0.0)]
        document, _ = repair_document({'floors': [_floor(objects)]})
        furn = next(o for o in document['floors'][0]['objects'] if o['kind'] == 'furniture')
        self.assertLessEqual(furn['x'], 10.0 - 0.3 - 0.05 + 1e-6)

    def test_dangling_service_removed_when_bed_dropped(self):
        bed = _bed('b1', 0.0, 0.0)
        service = {'id': 's1', 'kind': 'service', 'asset': 'service', 'name': '服务点',
                   'x': 0.0, 'y': -1.5, 'width': 0.3, 'height': 0.3, 'rotation': 0.0,
                   'bed_id': 'b1'}
        duplicate_bed = _bed('b2', 0.02, 0.01)
        objects = [_wall('w1', 0, -7.5, 18), bed, duplicate_bed, service]
        document, _ = repair_document({'floors': [_floor(objects)]})
        kept_beds = {o['id'] for o in document['floors'][0]['objects'] if o['kind'] == 'bed'}
        services = [o for o in document['floors'][0]['objects'] if o['kind'] == 'service']
        for service in services:
            self.assertIn(service['bed_id'], kept_beds)


    def test_vlm_furniture_overlapping_wall_is_kept_and_pushed(self):
        furn = _furn('f1', 0, -7.5)
        furn['origin'] = 'vlm'
        objects = [_wall('w1', 0, -7.5, 18), furn]
        document, report = repair_document({'floors': [_floor(objects)]})
        kept = [o['id'] for o in document['floors'][0]['objects'] if o['kind'] == 'furniture']
        self.assertIn('f1', kept)
        self.assertEqual(report['dropped_furniture'], 0)

    def test_vlm_bed_still_against_wall_is_kept(self):
        bed = _bed('b1', 0.0, -7.5)
        bed['origin'] = 'vlm'
        objects = [_wall('w1', 0, -7.5, 18), bed]
        document, report = repair_document({'floors': [_floor(objects)]})
        beds = [o['id'] for o in document['floors'][0]['objects'] if o['kind'] == 'bed']
        self.assertIn('b1', beds)
        self.assertEqual(report['dropped_beds'], 0)


if __name__ == '__main__':
    unittest.main()
