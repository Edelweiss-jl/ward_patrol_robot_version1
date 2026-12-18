'use strict';

const wardRobotPresets={
  compact:{label:'低底盘',height:.48,color:'#377d91'},
  mast:{label:'立杆测距',height:1.10,color:'#307b69'},
  utility:{label:'箱体巡检',height:.78,color:'#986b47'}
};

function wardRobotBody(record) {
  const width=record.width||.51, length=record.length||.59;
  const appearance=record.appearance;
  const body=wardRobotPresets[appearance?.body]?appearance.body:Math.max(width,length)>=.8?'mast':'compact';
  const fallback=wardRobotPresets[body];
  return {body,width,length,height:appearance?.height??fallback.height,color:appearance?.color??fallback.color};
}

function drawWardModelPreview(canvas, model) {
  const robotBody=wardRobotBody(model);
  const size=Math.max(1.3,robotBody.width*1.25,robotBody.length*1.25);
  const scene=ZhongyiFloorplan.createScene(canvas,true);
  scene.resize();
  const view={is3D:true};
  ZhongyiFloorplan.resetView(view);
  view.zoom=1.9;
  scene.draw({level:1,length:size,width:size,height:2.4,objects:[
    {id:model.id,x:size/2,y:size/2,angle:0,kind:'robot',robot_type:'monitor',robotBody}
  ]},view,new Set());
}

function visibleScans(snapshot,source) {
  if(!source)return [];
  return Object.entries(snapshot?.perception||{}).flatMap(([id,reading])=>{
    if(source!=='*' && source!==id)return [];
    const scan=reading?.scan, robot=snapshot.robots?.find(r=>r.id===id);
    return scan && !robot?.elevator_id && (!robot || robot.floor_id===scan.floor_id)?[scan]:[];
  });
}

function wardSceneDispatch(map,snapshot,scanRobotId='*') {
  const levels=new Map(map.floors.map((level,index)=>[level.id,index+1]));
  const scans=visibleScans(snapshot,scanRobotId).flatMap(scan=>{
    const level=levels.get(scan.floor_id),floor=map.floors[level-1];
    if(!floor)return [];
    const translate=([x,y])=>({x:x+floor.width/2,y:floor.height/2-y});
    return [{level,origin:translate(scan.origin),height:scan.height??.32,
      beams:scan.beams.map(beam=>({end:translate(beam.end),kind:beam.kind}))}];
  });
  return {robots:[],blocks:[],metricCoordinates:true,
    visitors:(snapshot?.dynamic_obstacles||[]).filter(item=>item.kind==='person'||item.kind==='cart'),
    scans,chargers:snapshot?.chargers,
    lifts:(snapshot?.elevators||[]).map(lift=>({...lift,stopped_floor:levels.get(lift.floor_id)}))};
}

function inspectionMark(status) {
  if (!status) return;
  const palette = vitalsBedPalettes.get(status);
  if (palette) return {palette,label:vitalsAppearance.get(status).label};
}

function wardSceneFloors(map, robotsOnFloor = ()=>[], dispatchState = null, confirmedVitals = null) {
  const shafts=(map.elevators||[]).filter(lift=>lift.shaft).map(lift=>({...lift.shaft,
    id:lift.id,code:lift.name,stops:lift.served_floors.map(id=>map.floors.findIndex(level=>level.id===id)+1)
      .filter(Boolean).sort((a,b)=>a-b)}));
  const modeled=new Set(shafts.map(lift=>lift.id));
  const catalog=new Map((map.elevators||[]).map(lift=>[lift.id,lift.name]));
  return map.floors.map((level,index)=>{
    const number = index+1;
    const translate = (x,y)=>({x:x+level.width/2,y:level.height/2-y});
    const positioned = obj=>({...translate(obj.x,obj.y),id:obj.id,level:number,
      angle:-(obj.rotation||0),length:obj.width,width:obj.height});
    const objects = [];
    const inspections = new Map();
    if (confirmedVitals?.size) {
      for (const service of level.objects) {
        if (service.kind!=='service' || !service.bed_id) continue;
        const result = confirmedVitals.get(service.id);
        if (result && (!inspections.has(service.bed_id) || inspections.get(service.bed_id).seq < result.seq)) {
          inspections.set(service.bed_id,result);
        }
      }
    }
    const elevators=shafts.filter(lift=>number>=lift.stops[0]&&number<=lift.stops.at(-1));
    for (const obj of level.objects) {
      const base=positioned(obj);
      if (obj.kind==='wall') {
        const angle=(obj.rotation||0)*Math.PI/180;
        const doors=level.objects.filter(door=>door.kind==='door'&&door.wall_id===obj.id)
          .map(door=>{
            const center=(door.x-obj.x)*Math.cos(angle)+(door.y-obj.y)*Math.sin(angle)+obj.width/2;
            return [Math.max(0,center-door.width/2),Math.min(obj.width,center+door.width/2),door.door_height??2.1];
          }).filter(([a,b])=>a<b).sort((a,b)=>a[0]-b[0]);
        objects.push({...base,kind:'wall',size:obj.width,height:3,doors});
      } else if (obj.kind==='bed'||obj.kind==='furniture'||obj.kind==='parking') {
        const kind=obj.kind==='parking'?'parking':'obstacle';
        const dock=kind==='parking'&&dispatchState?.chargers?.find(c=>c.id===obj.id);
        objects.push({...base,kind,charger:obj.charger,parkingPower:kind==='parking'&&!obj.charger&&
          (dispatchState?.chargers?!!dock:obj.parking_charge!==false),charging:dock?.phase==='charging',
          wardKind:obj.kind,height:obj.kind==='parking'?.02:obj.kind==='bed'?.65:.95,
          bedMark:obj.kind==='bed' ? inspectionMark(inspections.get(obj.id)?.status) : undefined});
      } else if (['forbidden','one_way','single_lane','service','waiting','exit'].includes(obj.kind)) {
        objects.push({...base,kind:'area',area_type:obj.kind,height:0});
      } else if (obj.kind==='elevator'&&!modeled.has(obj.lift_id)) {
        const waiting=level.objects.find(item=>item.id===obj.waiting_id);
        const dx=(waiting?.x??obj.x)-obj.x;
        const dy=(waiting?.y??obj.y)-obj.y;
        const door_side=Math.abs(dx)>Math.abs(dy)?(dx>0?'east':'west'):(dy<0?'south':'north');
        const id=obj.lift_id||obj.shaft_id?.trim()||obj.id;
        elevators.push({...base,id,angle:0,door_side,
          code:catalog.get(id)||obj.shaft_id?.trim()||obj.name||'电梯',stops:[number],door_width:obj.width*.75});
      }
    }
    for(const item of dispatchState?.visitors||[]) {
      if(item.floor_id!==level.id)continue;
      const [length,width,height]=item.kind==='person'?[.5,.38,1.7]:item.size;
      objects.push({...translate(...item.xy),id:item.id,level:number,kind:'obstacle',
        wardKind:item.kind,length,width,height,angle:item.heading||0});
    }
    for (const robot of robotsOnFloor(level)) {
      objects.push({...translate(...robot.xy),id:robot.id,level:number,kind:'robot',
        robot_type:'monitor',robotBody:wardRobotBody(robot),code:robot.status==='charging'?'⚡ '+robot.id+' '+Math.floor(robot.battery_percent)+'%':robot.id,angle:-(robot.yaw||0)*180/Math.PI});
      const cell = xy=>{const p=translate(...xy);return [number,p.x,p.y];};
      dispatchState?.robots.push({point:cell(robot.xy),job:robot.task_id,
        path:(robot.path||[]).filter(point=>Array.isArray(point)&&point.length===2)
          .map(point=>[cell(point),null])});
    }
    return {level:number,length:level.width,width:level.height,height:3,objects,elevators};
  });
}
