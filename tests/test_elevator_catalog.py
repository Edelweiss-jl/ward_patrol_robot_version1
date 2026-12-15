"""Building-wide lift editing, conservative migration, and runtime integration."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from ward_patrol.maps.elevators import catalog_errors, normalize_elevators
from ward_patrol.maps.geometry import MapStore, copy_floor, validate
from ward_patrol.maps.templates import elevator_demo_map
from ward_patrol.runtime.editable import EditableRuntime
from ward_patrol.runtime.elevator import build_elevators
from tests.test_stage4 import advance_until, setup



class ElevatorCatalogTests(unittest.TestCase):
    def test_legacy_migration_keeps_identity_and_does_not_mutate_input(self):
        old=elevator_demo_map()
        old['schema']=2
        original=deepcopy(old)
        document=normalize_elevators(old)
        self.assertEqual(old,original)
        self.assertEqual(document['schema'],3)
        self.assertEqual(len(document['elevators']),1)
        lift=document['elevators'][0]
        self.assertEqual((lift['id'],lift['name']),('E1','E1'))
        self.assertEqual(set(lift['served_floors']),{'F1','F2'})
        self.assertNotIn('legacy_connections',lift)
        self.assertTrue(validate(document)['valid'])
        self.assertEqual(normalize_elevators(document),document)
        for floor in document['floors']:
            entry=next(o for o in floor['objects'] if o['kind']=='elevator')
            self.assertEqual(entry['lift_id'],'E1')
            self.assertNotIn('service_floors',entry)
            self.assertNotIn('shaft_id',entry)

    def test_inconsistent_legacy_stops_preserve_restrictions(self):
        old=elevator_demo_map()
        entry=next(o for o in old['floors'][1]['objects'] if o['kind']=='elevator')
        entry['service_floors']=['F2']
        document=normalize_elevators(old)
        lift=document['elevators'][0]
        self.assertIn('migration_warning',lift)
        self.assertEqual(lift['legacy_connections'],{'F1':[],'F2':[]})
        floors={f['id']:f for f in document['floors']}
        self.assertEqual(build_elevators(floors,document['elevators'])['E1'].landings['F1'].entrance['service_floors'],[])

    def test_unlinked_legacy_entrances_are_not_guessed_to_be_the_same_lift(self):
        old=elevator_demo_map()
        for floor in old['floors']:
            next(o for o in floor['objects'] if o['kind']=='elevator').pop('shaft_id')
        result=normalize_elevators(old)
        self.assertEqual(len(result['elevators']),2)
        self.assertEqual(len({lift['name'] for lift in result['elevators']}),2)
        self.assertTrue(all(len(lift['landings'])==1 for lift in result['elevators']))
        legacy=build_elevators({floor['id']:floor for floor in old['floors']})
        self.assertEqual({key:lift.name for key,lift in legacy.items()},
                         {lift['id']:lift['name'] for lift in result['elevators']})

    def test_pending_stops_do_not_create_phantom_runtime_landings(self):
        document=normalize_elevators(elevator_demo_map())
        lift=document['elevators'][0]
        pending=lift['landings'].pop('F2')
        level=document['floors'][1]
        level['objects']=[obj for obj in level['objects'] if obj['id'] not in pending.values()]
        self.assertTrue(validate(document)['valid'])
        lifts=build_elevators({f['id']:f for f in document['floors']},document['elevators'])
        self.assertEqual(set(lifts['E1'].landings),{'F1'})

    def test_copied_floor_retains_lift_binding_but_requires_confirmation(self):
        document=copy_floor(normalize_elevators(elevator_demo_map()),'F1')
        new=document['floors'][-1]
        lift=document['elevators'][0]
        self.assertIn(new['id'],lift['served_floors'])
        self.assertFalse(lift['landings'][new['id']]['confirmed'])
        self.assertTrue(validate(document)['valid'])

    def test_duplicate_and_unknown_bindings_are_rejected(self):
        document=normalize_elevators(elevator_demo_map())
        lift=document['elevators'][0]
        document['elevators'].append(dict(deepcopy(lift),id='other',name='另一部梯'))
        self.assertTrue(catalog_errors(document))
        document=normalize_elevators(elevator_demo_map())
        entry=next(o for o in document['floors'][0]['objects'] if o['kind']=='elevator')
        entry['lift_id']=['bad']
        self.assertTrue(catalog_errors(document))

    def test_incomplete_import_returns_validation_errors(self):
        document=normalize_elevators(elevator_demo_map())
        entry=next(o for o in document['floors'][0]['objects'] if o['kind']=='elevator')
        entry.pop('kind')
        self.assertFalse(validate(document)['valid'])

    def test_save_writes_schema3_as_a_new_version_without_rewriting_history(self):
        with TemporaryDirectory() as root:
            store=MapStore(root)
            old=elevator_demo_map();old.update(schema=2,version=1)
            path=Path(root)/old['id']/'1.json';path.parent.mkdir()
            path.write_text(json.dumps(old),encoding='utf-8');before=path.read_bytes()
            saved=store.save(old)
            self.assertEqual((saved['version'],saved['schema']),(2,3))
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(len(saved['elevators']),1)

    def test_canonical_catalog_executes_a_cross_floor_task_after_renaming(self):
        document,models,instances=setup()
        document=normalize_elevators(document)
        document['elevators'][0]['name']='住院楼东梯'
        with TemporaryDirectory() as root:
            core=EditableRuntime(document,models,instances,output=root)
            try:
                self.assertEqual(core.elevators['E1'].snapshot()['name'],'住院楼东梯')
                core.submit(dict(action='create_task',bed='F2-bed-service',task=dict(robot_id='R1',service='dwell',duration=0)))
                advance_until(core,lambda: bool(core.tasks) and core.tasks[0].status=='completed')
                self.assertEqual(core.robot_floors['R1'],'F2')
            finally:
                core.close()

    @unittest.skipUnless(shutil.which('node'),'Node is needed for the editor data contract checks')
    def test_editor_shaft_placement_and_template_copy_match_backend(self):
        result=subprocess.run(['node',str(Path(__file__).with_name('elevator_editor_checks.js'))],
            input=json.dumps(elevator_demo_map()),text=True,encoding='utf-8',capture_output=True,check=True)
        maps=json.loads(result.stdout)
        self.assertEqual(maps['normalized'],normalize_elevators(elevator_demo_map()))
        for document in maps.values():
            self.assertTrue(validate(document)['valid'],validate(document))


if __name__=='__main__':
    unittest.main()
