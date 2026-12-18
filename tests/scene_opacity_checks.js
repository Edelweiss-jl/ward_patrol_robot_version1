'use strict';
const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const source=fs.readFileSync(path.join(__dirname,'../ward_patrol_web/static/zhongyi-floorplan.js'),'utf8');
let now=0, next, walls=0;
const context=vm.createContext({performance:{now:()=>now},window:{matchMedia:()=>({matches:false})},
  requestAnimationFrame:fn=>{next=fn;return 1;},cancelAnimationFrame:()=>{next=null;}});
const renderer=vm.runInContext(source+'\nZhongyiFloorplan',context);
const stack=[], strokes=[];
const ctx=new Proxy({globalAlpha:1,save(){stack.push(this.globalAlpha);},restore(){this.globalAlpha=stack.pop();},
  stroke(){strokes.push([this.strokeStyle,this.globalAlpha]);},
  fill(){if(this.fillStyle==='#adbec180') walls++;},measureText(){return {width:20};}},
  {get:(target,key)=>target[key]??(()=>{})});
const scene=renderer.createScene({width:800,height:640,getContext:()=>ctx},true);
scene.resize();
const floors=[1,2,3].map(level=>({level,length:14,width:10,height:3,objects:[
  {id:'w'+level,kind:'wall',doors:[],size:4,x:5,y:4,height:2.7,angle:0}]}));
const view={is3D:true,zoom:1,yaw:.3,tilt:.5,x:0,y:0,walls:'cutaway',dispatchState:{robots:[],blocks:[],
  scan:{level:1,origin:{x:1,y:1},beams:['free','solid','mobile'].map(kind=>({kind,end:{x:2,y:2}}))}}};
function render() {walls=0;scene.drawBuilding(floors,view,{},2);}
scene.expand(true,render);
for(const level of [1,2,3]) {
  now=440*level;
  next();
  assert.equal(walls,level);
}
for(const color of ['#116e9c','#c45d16','#b83434'])
  assert(strokes.some(([s,a])=>s===color && a===.30));
assert.equal(ctx.globalAlpha,1);
assert.equal(stack.length,0);
walls=0;
scene.expand(false,()=>scene.drawBuilding(floors,view));
assert.equal(walls,0);
console.log('Scene opacity, level progression and collapse passed.');
const ward=fs.readFileSync(path.join(__dirname,'../ward_patrol_web/static/ward-map-scene.js'),'utf8');
vm.runInContext(ward,context);
const map={floors:[1,2,3].map(n=>({id:'F'+n,width:14,height:10,objects:[]}))};
const snapshot={robots:[],perception:{}};
for(const n of [1,2,3]){
  const id='R'+n,floor_id='F'+n;
  snapshot.robots.push({id,floor_id});
  snapshot.perception[id]={scan:{floor_id,origin:[0,0],beams:[{kind:'solid',end:[1,0]}]}};
}
const scans=source=>context.wardSceneDispatch(map,snapshot,source).scans;
assert.equal(scans('*').length,3);
assert.equal(scans('R3')[0].level,3);
assert.equal(scans('').length,0);
snapshot.robots[0].elevator_id='lift';
assert.equal(scans('*').length,2);
console.log('Fleet scans and lift suppression passed.');
