// Adapted from zhongyi/static/warehouse_walk_scene.js.
const ZhongyiWalk = (()=>{
const {AREA_STYLES, EQUIPMENT, dimensions, footprint, local, localCoordinates, objectHeight, rackShelfLayout, rackSpec, rackTierGoods, robotParts, wallSegments, wallSolids}=ZhongyiFloorplan;

const EYE_HEIGHT=1.65;
const RADIUS=.24;
const WALK_FOCAL=1/Math.tan(64*Math.PI/360);

function walkObstacles(floor) {
    return [...(floor.elevators ?? []),...floor.objects.flatMap(obj=>obj.kind==="wall" ? wallSolids(obj,1.8,floor.height)
        : ["rack","column","robot"].includes(obj.kind) || Object.hasOwn(EQUIPMENT,obj.kind)
            || (obj.kind==="area" && objectHeight(obj)>.04) ? [obj] : [])];
}

function canStand(floor, obstacles, point) {
    if (Math.min(point.x,point.y,floor.length-point.x,floor.width-point.y)<RADIUS) return false;
    return !obstacles.some(obj=>{
        const {x,y}=localCoordinates(obj,point);
        const [length,width]=dimensions(obj);
        return Math.hypot(Math.max(0,Math.abs(x)-length/2),Math.max(0,Math.abs(y)-width/2))<RADIUS;
    });
}

function walkSpawn(floor, obstacles) {
    const areas=floor.objects.filter(obj=>obj.kind==="area" && obj.area_type==="aisle");
    const center={x:floor.length/2,y:floor.width/2,angle:0};
    for (const point of [...areas,center]) {
        if (canStand(floor,obstacles,point)) {
            const yaw=point.angle*Math.PI/180+(point.width>point.length ? Math.PI/2 : 0);
            return {x:point.x,y:point.y,yaw,pitch:0};
        }
    }
    for (let y=.35;y<floor.width;y+=.3) for (let x=.35;x<floor.length;x+=.3) {
        if (canStand(floor,obstacles,{x,y})) return {x,y,yaw:0,pitch:0};
    }
    return null;
}

function moveWalker(floor, obstacles, pose, dx, dy) {
    const steps=Math.max(1,Math.ceil(Math.hypot(dx,dy)/.10));
    for (let i=0;i<steps;i++) {
        if (canStand(floor,obstacles,{x:pose.x+dx/steps,y:pose.y})) pose.x+=dx/steps;
        if (canStand(floor,obstacles,{x:pose.x,y:pose.y+dy/steps})) pose.y+=dy/steps;
    }
}

function pickingBox(obj, bottom, top, rack) {
    const [length,width]=dimensions(obj), angle=obj.angle*Math.PI/180;
    return {obj,rack,bottom,top,length,width,c:Math.cos(angle),s:Math.sin(angle)};
}

function pickWalkBox(floor, boxes, pose, x, y, aspect) {
    const c=Math.cos(pose.yaw), s=Math.sin(pose.yaw);
    const pitchCos=Math.cos(pose.pitch), pitchSin=Math.sin(pose.pitch);
    const screenX=x*aspect/WALK_FOCAL, screenY=y/WALK_FOCAL;
    const forward=pitchCos-screenY*pitchSin;
    const dx=c*forward-s*screenX, dy=s*forward+c*screenX, dz=pitchSin+screenY*pitchCos;
    let nearest=100, hit=null;
    if (Math.abs(dz)>1e-8) {
        for (const height of [0,floor.height ?? 3]) {
            const depth=(height-(pose.height ?? EYE_HEIGHT))/dz;
            const groundX=pose.x+dx*depth, groundY=pose.y+dy*depth;
            if (depth>=.04 && depth<nearest && groundX>=0 && groundX<=floor.length
                && groundY>=0 && groundY<=floor.width) nearest=depth;
        }
    }
    for (const box of boxes) {
        const {obj,c,s,length,width,bottom,top}=box;
        const relX=pose.x-obj.x, relY=pose.y-obj.y;
        const origin=[relX*c+relY*s,relY*c-relX*s,pose.height ?? EYE_HEIGHT];
        const velocity=[dx*c+dy*s,dy*c-dx*s,dz];
        const low=[-length/2,-width/2,bottom], high=[length/2,width/2,top];
        let enter=.04, leave=nearest;
        for (let axis=0;axis<3 && enter<=leave;axis++) {
            const position=origin[axis], direction=velocity[axis];
            if (Math.abs(direction)<1e-8) {
                if (position<low[axis] || position>high[axis]) leave=-1;
                continue;
            }
            const a=(low[axis]-position)/direction, b=(high[axis]-position)/direction;
            enter=Math.max(enter,Math.min(a,b));
            leave=Math.min(leave,Math.max(a,b));
        }
        if (enter<=leave && enter<nearest) {
            nearest=enter;
            hit=box;
        }
    }
    return hit?.rack ? hit : null;
}

function createWalkMesh(floor, showInventory, includeRoom=true) {
    const triangles=[], lines=[], boxes=[];
    const rgb=hex=>[1,3,5].map(index=>parseInt(hex.slice(index,index+2),16)/255);
    function quad(points, color) {
        const tint=rgb(color);
        for (const index of [0,1,2,0,2,3]) triangles.push(...points[index],...tint);
    }
    function flat(points,z,color) {
        quad(points.map(({x,y})=>[x,y,z]),color);
    }
    function box(obj,bottom,top,colors,rack=null) {
        if (top<=bottom) return;
        boxes.push(pickingBox(obj,bottom,top,rack));
        const points=footprint(obj);
        for (const [index,a] of points.entries()) {
            const b=points[(index+1)%4];
            quad([[a.x,a.y,bottom],[b.x,b.y,bottom],[b.x,b.y,top],[a.x,a.y,top]],colors[index%2]);
        }
        flat(points,top,colors[2]);
        flat(points,bottom,colors[0]);
    }
    const part=(obj,x,y,length,width)=>({...obj,...local(obj,x,y),kind:"obstacle",length,width});
    const wallColors=["#c0cfcd","#d3dfdc","#e2e9e6"];
    const steel=["#355363","#486778","#76909c"];
    const shelf=["#45606a","#5b7780","#a8b7b5"];
    const crates=["#a4774b","#c28e58","#ddb07b"];
    const ceiling=floor.height ?? 3;
    const outline=[{x:0,y:0},{x:floor.length,y:0},{x:floor.length,y:floor.width},{x:0,y:floor.width}];
    if (includeRoom) {
        flat(outline,0,"#aab8b4");
        flat(outline,ceiling,"#dce5df");
        const grid=rgb("#94a8a4");
        for (let x=1;x<floor.length;x++) lines.push(x,0,.014,...grid,x,floor.width,.014,...grid);
        for (let y=1;y<floor.width;y++) lines.push(0,y,.014,...grid,floor.length,y,.014,...grid);
    }
    for (const obj of floor.objects) {
        if (obj.kind==="area") {
            const style=AREA_STYLES[obj.area_type];
            const top=objectHeight(obj);
            if (top>.04) box(obj,0,top,[style.line,style.line,style.fill]);
            else flat(footprint(obj),Math.max(.009,top),style.fill);
        } else if (obj.kind==="wall") {
            const top=objectHeight(obj,ceiling);
            for (const [start,end,door,clearance] of wallSegments(obj)) {
                box(part(obj,(start+end)/2,0,end-start,dimensions(obj)[1]),door ? Math.min(clearance ?? 2.1,top) : 0,top,wallColors);
            }
        } else if (obj.kind==="rack") {
            const spec=rackSpec(obj);
            const {length,width,height,levels}=spec;
            const {pitch,post,cell,deck,dividers}=rackShelfLayout(spec);
            for (const x of [-length/2+post/2,length/2-post/2]) for (const y of [-width/2+post/2,width/2-post/2]) {
                box(part(obj,x,y,post,post),0,height,steel);
            }
            for (let level=0;level<levels;level++) {
                const z=level*pitch+Math.min(.04,pitch*.1);
                box(part(obj,0,0,length,width),z,z+deck,shelf);
                for (const divider of dividers) {
                    box(part(obj,divider.x,0,divider.length,divider.width),z+deck,z+deck+divider.height,
                        ["#647b7f","#879e9e","#b5c6c1"]);
                }
                if (showInventory) {
                    for (const goods of rackTierGoods(obj,level+1)) {
                        box(part(obj,(goods.column-.5)*cell-(length-post)/2,0,cell*.80,width*.72),z+deck,z+deck+pitch*.52,
                            crates,goods.slot ? {...obj,...goods} : obj);
                    }
                }
            }
        } else if (obj.kind==="robot") {
            for (const [x,y,length,width,bottom,top,colors] of robotParts(obj)) {
                box(part(obj,x,y,length,width),bottom,top,colors);
            }
        } else if (obj.wardKind==="person") {
            for(const x of [-.11,.11]) box(part(obj,x,0,.14,.2),0,.75,steel);
            box(part(obj,0,0,.49,.25),.7,1.35,["#814065","#aa5287","#df88b7"]);
            box(part(obj,0,0,.26,.25),1.35,1.63,["#bf8769","#e2aa89","#ffd2aa"]);
            box(part(obj,0,0,.28,.27),1.63,1.7,steel);
        } else if (obj.charger) {
            flat(footprint(obj),.02,"#a3e4cc");
            box(part(obj,obj.length*.38,0,.15,.38),.02,.78,["#226054","#317566","#519580"]);
            box(part(obj,obj.length*.38,0,.18,.42),.78,.94,["#2c9776","#6ed597","#a1f2bc"]);
        } else if (obj.kind==="parking") {
            const top=objectHeight(obj);
            if (top>.03) box(obj,0,top,["#528597","#6397a3","#6eb2bb"]);
            else flat(footprint(obj),Math.max(.005,top),"#6eb2bb");
        } else {
            box(obj,0,objectHeight(obj,ceiling),obj.wardKind==="bed" ? (obj.bedMark?.palette ?? ["#598e93","#72a9ac","#b7d6ce"]) :
                obj.wardKind==="runtime-obstacle" ? ["#a04835","#c96545","#efa568"] : steel);
        }
    }
    for (const lift of floor.elevators ?? []) {
        box(lift,0,ceiling,["#3b6576","#528391","#89b3be"]);
        if (!lift.stops.includes(floor.level)) continue;
        const axis=["east","west"].includes(lift.door_side);
        const sign=["east","south"].includes(lift.door_side) ? 1 : -1;
        const edge=(axis ? lift.length : lift.width)/2+.012;
        const door=part(lift,axis ? edge*sign : 0,axis ? 0 : edge*sign,
            axis ? .024 : lift.door_width,axis ? lift.door_width : .024);
        box(door,.025,Math.min(lift.door_height ?? 2.1,ceiling),["#244653","#2d5261","#487f90"]);
    }
    return {triangles:new Float32Array(triangles),lines:new Float32Array(lines),boxes};
}

function createWalkRenderer(canvas) {
    const gl=canvas.getContext("webgl",{alpha:false});
    if (!gl) throw new Error("当前浏览器无法启动 3D 漫游。");
    const makeShader=(type,source)=>{
        const shader=gl.createShader(type);
        gl.shaderSource(shader,source);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader,gl.COMPILE_STATUS)) throw new Error("无法初始化 3D 漫游。");
        return shader;
    };
    const program=gl.createProgram();
    for (const [type,source] of [[gl.VERTEX_SHADER,`
        attribute vec3 position;
        attribute vec3 tint;
        uniform vec3 eye;
        uniform vec4 camera;
        uniform vec2 lens;
        varying mediump vec3 color;
        varying mediump float distanceFromEye;
        void main(){
            vec3 point=position-eye;
            float forward=dot(point.xy,camera.xy);
            float right=dot(point.xy,vec2(-camera.y,camera.x));
            float depth=forward*camera.z+point.z*camera.w;
            float up=point.z*camera.z-forward*camera.w;
            gl_Position=vec4(right*lens.x,up*lens.y,1.0008*depth-.08003,depth);
            color=tint;
            distanceFromEye=depth;
        }`],[gl.FRAGMENT_SHADER,`
        precision mediump float;
        varying mediump vec3 color;
        varying mediump float distanceFromEye;
        void main(){
            float mist=clamp((distanceFromEye-6.0)/66.0,0.0,.48);
            gl_FragColor=vec4(mix(color,vec3(.76,.83,.81),mist),1.0);
        }`]]) {
        const shader=makeShader(type,source);
        gl.attachShader(program,shader);
        gl.deleteShader(shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw new Error("无法初始化 3D 漫游。");
    gl.useProgram(program);
    gl.enable(gl.DEPTH_TEST);
    gl.clearColor(.75,.83,.82,1);
    const position=gl.getAttribLocation(program,"position"), tint=gl.getAttribLocation(program,"tint");
    const eye=gl.getUniformLocation(program,"eye"), direction=gl.getUniformLocation(program,"camera");
    const lens=gl.getUniformLocation(program,"lens");
    const shapes=[[gl.TRIANGLES,gl.createBuffer(),0],[gl.LINES,gl.createBuffer(),0],
        [gl.LINES,gl.createBuffer(),0],[gl.TRIANGLES,gl.createBuffer(),0]];
    let floor, boxes=[];
    gl.enableVertexAttribArray(position);
    gl.enableVertexAttribArray(tint);
    function load(nextFloor, showInventory) {
        floor=nextFloor;
        const {triangles,lines,boxes:items}=createWalkMesh(floor,showInventory);
        boxes=items;
        select(null);
        for (const [index,vertices] of [triangles,lines].entries()) {
            gl.bindBuffer(gl.ARRAY_BUFFER,shapes[index][1]);
            gl.bufferData(gl.ARRAY_BUFFER,vertices,gl.STATIC_DRAW);
            shapes[index][2]=vertices.length/6;
        }
    }
    function pick(pose, x, y) {
        const aspect=canvas.clientWidth/canvas.clientHeight;
        return floor && pickWalkBox(floor,boxes,pose,x,y,aspect);
    }
    function setRobots(robots) {
        const buffer=shapes[3];
        const {triangles}=createWalkMesh({...floor, objects:robots, elevators:[]},false,false);
        gl.bindBuffer(gl.ARRAY_BUFFER,buffer[1]);
        gl.bufferData(gl.ARRAY_BUFFER,triangles,gl.DYNAMIC_DRAW);
        buffer[2]=triangles.length/6;
    }
    function select(box) {
        const outline=shapes[2];
        outline[2]=0;
        if (!box) return;
        const points=footprint({...box.obj,length:box.length+.012,width:box.width+.012});
        const vertices=[];
        const low=box.bottom-.006, high=box.top+.006;
        const line=(a,z,b,zEnd)=>vertices.push(a.x,a.y,z,.27,1,.68,b.x,b.y,zEnd,.27,1,.68);
        for (const [index,a] of points.entries()) {
            const b=points[(index+1)%4];
            line(a,low,b,low);
            line(a,high,b,high);
            line(a,low,a,high);
        }
        gl.bindBuffer(gl.ARRAY_BUFFER,outline[1]);
        gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(vertices),gl.DYNAMIC_DRAW);
        outline[2]=vertices.length/6;
    }
    function draw(pose) {
        const ratio=Math.min(window.devicePixelRatio || 1,1.75);
        const width=Math.round(canvas.clientWidth*ratio), height=Math.round(canvas.clientHeight*ratio);
        if (!width || !height) return;
        if (canvas.width!==width || canvas.height!==height) { canvas.width=width; canvas.height=height; }
        gl.viewport(0,0,width,height);
        gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
        gl.uniform3f(eye,pose.x,pose.y,pose.height ?? EYE_HEIGHT);
        gl.uniform4f(direction,Math.cos(pose.yaw),Math.sin(pose.yaw),Math.cos(pose.pitch),Math.sin(pose.pitch));
        gl.uniform2f(lens,WALK_FOCAL*height/width,WALK_FOCAL);
        for (const [mode,buffer,count] of shapes) {
            if (!count) continue;
            gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
            gl.vertexAttribPointer(position,3,gl.FLOAT,false,24,0);
            gl.vertexAttribPointer(tint,3,gl.FLOAT,false,24,12);
            gl.drawArrays(mode,0,count);
        }
    }
    function dispose() {
        for (const [,buffer] of shapes) gl.deleteBuffer(buffer);
        gl.deleteProgram(program);
    }
    return {load,draw,pick,select,setRobots,dispose,clear:()=>gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT)};
}

return {createWalkRenderer, walkSpawn, walkObstacles, moveWalker};
})();
