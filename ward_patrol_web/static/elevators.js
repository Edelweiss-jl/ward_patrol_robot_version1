'use strict';
// The catalog owns stops; floor objects only own placement and local references.
const liftPlacementSignatures = new Map();
function normalizeElevatorMap(map) {
  map.schema=Math.max(3,map.schema||2);map.elevators ||= [];
  const groups=new Map(),floorIds=new Set(map.floors.map(level=>level.id));
  for(const level of map.floors) for(const object of level.objects) {
    if(object.kind!=='elevator'||object.lift_id) continue;
    const key=object.shaft_id?.trim()||object.id;
    if(!groups.has(key)) groups.set(key,[]);
    groups.get(key).push([level.id,object]);
  }
  // Reserve explicitly named legacy lifts before assigning names to unlinked ones.
  const names=new Set(map.elevators.map(lift=>lift.name.toLowerCase()));
  for(const [key,items] of groups) if(items[0][1].shaft_id?.trim()) names.add(key.toLowerCase());
  for(const [key,items] of groups) {
    if(map.elevators.some(lift=>lift.id===key)) throw Error('旧电梯编号与现有电梯冲突，请重新关联入口');
    if(new Set(items.map(([fid])=>fid)).size!==items.length) throw Error('同一电梯在一层存在多个入口');
    let number=1;while(names.has('e'+number)) number++;
    const name=items[0][1].shaft_id?.trim()?key:'E'+number;names.add(name.toLowerCase());
    const lift={id:key,name,served_floors:[],default_width:items[0][1].width,landings:{}};
    if(!(lift.default_width>=.4&&lift.default_width<=5)) lift.default_width=1.8;
    const connections={};
    for(const [fid,object] of items) {
      for(const id of [fid,...(object.service_floors||[])])
        if(floorIds.has(id)&&!lift.served_floors.includes(id)) lift.served_floors.push(id);
      lift.landings[fid]={entrance_id:object.id,waiting_id:object.waiting_id,exit_id:object.exit_id,confirmed:true};
      connections[fid]=items.filter(([other,target])=>other!==fid&&(object.service_floors||[]).includes(other)&&
        (target.service_floors||[]).includes(fid)).map(([other])=>other);
      object.lift_id=key;
    }
    if(items.length>1&&Object.values(connections).some(others=>others.length!==items.length-1)) {
      lift.legacy_connections=connections;
      lift.migration_warning='旧入口的停靠设置不一致，已保留原通行关系；请在统一面板确认停靠楼层。';
    }
    for(const [,object] of items) {delete object.shaft_id;delete object.service_floors;}
    map.elevators.push(lift);
  }
  return map;
}
function ensureElevatorCatalog() {
  normalizeElevatorMap(documentMap);
  const floorIds=new Set(documentMap.floors.map(level=>level.id));
  for(const lift of documentMap.elevators) {
    lift.served_floors=lift.served_floors.filter(id=>floorIds.has(id));
    for(const fid of Object.keys(lift.landings)) {
      if(!lift.served_floors.includes(fid)) {delete lift.landings[fid];continue;}
      const level=documentMap.floors.find(item=>item.id===fid),landing=lift.landings[fid];
      const entry=level.objects.find(item=>item.id===landing.entrance_id);
      if(!entry) {
        if(landing.entrance_id) lift.landings[fid]={confirmed:false};
        continue;
      }
      if(entry.waiting_id!==landing.waiting_id||entry.exit_id!==landing.exit_id) landing.confirmed=false;
      landing.waiting_id=entry.waiting_id;landing.exit_id=entry.exit_id;
    }
    if(lift.legacy_connections) {
      for(const fid of Object.keys(lift.legacy_connections)) {
        if(!floorIds.has(fid)) delete lift.legacy_connections[fid];
        else lift.legacy_connections[fid]=lift.legacy_connections[fid].filter(id=>floorIds.has(id));
      }
    }
  }
  documentMap.elevators=documentMap.elevators.filter(lift=>lift.served_floors.length);
  rememberLiftPlacements(false);
}
function rememberLiftPlacements(invalidate) {
  if(!documentMap) return;
  for(const lift of documentMap.elevators||[]) for(const [fid,landing] of Object.entries(lift.landings)) {
    if (lift.shaft) continue;
    const level=documentMap.floors.find(item=>item.id===fid);
    const entry=level?.objects.find(item=>item.id===landing.entrance_id);
    const signature=JSON.stringify([entry,...['waiting_id','exit_id'].map(key=>
      level?.objects.find(item=>item.id===entry?.[key])),level?.objects.filter(item=>['wall','door','furniture','forbidden','one_way'].includes(item.kind))]);
    const key=documentMap.id+':'+lift.id+':'+fid;
    if(invalidate&&liftPlacementSignatures.has(key)&&liftPlacementSignatures.get(key)!==signature) landing.confirmed=false;
    liftPlacementSignatures.set(key,signature);
  }
}
function remapTemplateLifts(draft,floorIds,objectIds) {
  const liftIds=new Map((draft.elevators||[]).map(lift=>[lift.id,uid()]));
  for(const level of draft.floors) for(const entry of level.objects)
    if(liftIds.has(entry.lift_id)) entry.lift_id=liftIds.get(entry.lift_id);
  for(const lift of draft.elevators||[]) {
    lift.id=liftIds.get(lift.id);lift.served_floors=lift.served_floors.map(id=>floorIds.get(id));
    lift.landings=Object.fromEntries(Object.entries(lift.landings).map(([fid,landing])=>[floorIds.get(fid),
      {...landing,...Object.fromEntries(['entrance_id','waiting_id','exit_id'].map(key=>[key,objectIds.get(fid).get(landing[key])]))}]));
    if(lift.legacy_connections) lift.legacy_connections=Object.fromEntries(Object.entries(lift.legacy_connections)
      .map(([fid,targets])=>[floorIds.get(fid),targets.map(id=>floorIds.get(id))]));
  }
}
