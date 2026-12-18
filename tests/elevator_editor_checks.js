'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert'),crypto=require('crypto'),path=require('path');
const root=path.resolve(__dirname,'../ward_patrol_web/static');
const read=name=>fs.readFileSync(path.join(root,name),'utf8');
const context=vm.createContext({
  uid:()=>crypto.randomUUID().replaceAll('-',''),
  clone:value=>JSON.parse(JSON.stringify(value)),
  mapDisplayName:map=>map.name,
  clearCopiedPatient:()=>{}
});
vm.runInContext(read('elevators.js'),context);
context.old=JSON.parse(fs.readFileSync(0,'utf8'));
const normalized=vm.runInContext('normalizeElevatorMap(clone(old))',context);
const editor=read('editor.js');
vm.runInContext(editor.slice(editor.indexOf('function draftFromTemplate('),editor.indexOf("action('useMapTemplate'")),context);
const template=vm.runInContext('draftFromTemplate(old)',context);
assert.notStrictEqual(template.elevators[0].id,normalized.elevators[0].id);
assert(Object.keys(template.elevators[0].landings).every(fid=>template.floors.some(level=>level.id===fid)));

const furnishing=read('furnishing.js');
vm.runInContext(furnishing.slice(furnishing.indexOf('function footprintCorners('),
  furnishing.indexOf('function selectObjectsInBox(')),context);
const shaftEditor=read('ward-shaft-editor.js');
vm.runInContext(shaftEditor.slice(shaftEditor.indexOf('function elevatorFootprint('),
  shaftEditor.indexOf('async function commitWardShafts(')),context);
context.documentMap=JSON.parse(JSON.stringify(normalized));
const shaftMap=vm.runInContext(`
  const previous=documentMap.elevators[0];
  const shaft={id:previous.id,code:'LIFT-01',kind:'elevator',angle:0,
    ...elevatorFootprint({x:3.9,y:5.8},{x:6.1,y:8.2}),
    stops:[1,2],door_side:'south',door_width:1.2,door_height:2.1,
    approach_depth:1,max_load_kg:250,max_robots:1};
  const floors=documentMap.floors.map((floor,index)=>({level:index+1,length:floor.width,
    width:floor.height,height:3,objects:floor.objects}));
  if (elevatorProblem(shaft,floors,[]) || !elevatorProblem({...shaft,x:0},floors,[])) {
    throw Error('Shaft placement must check every floor and reject out-of-bounds footprints');
  }
  const oldMarkers=shaftMarkers(previous);
  const lift={...previous,name:shaft.code,shaft,default_width:shaft.door_width,capacity:shaft.max_robots,landings:{}};
  for (const floor of documentMap.floors) {
    floor.objects=floor.objects.filter(item=>!oldMarkers.has(item.id));
    const landing=shaftLanding(floor,shaft,previous.landings[floor.id]);
    if (!landing.confirmed || landing.entrance_id!==previous.landings[floor.id].entrance_id) {
      throw Error('Shaft must replace each landing and preserve its identity');
    }
    lift.landings[floor.id]=landing;
  }
  documentMap.elevators=[lift];
  documentMap
`,context);
process.stdout.write(JSON.stringify({normalized,template,shaftMap}));
