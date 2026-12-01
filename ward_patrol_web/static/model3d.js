// 3D 场景预览：把编辑器地图 JSON 渲染成 three.js 立体场景。
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

// 与 furnishing.js catalog 保持一致的配色；asset 缺省时按 kind 取色。
const ASSET_COLORS = {
  bed: '#75b4c1', nurse_station: '#78a998', wall: '#607984', door: '#bf935c',
  cabinet: '#c29f78', medicine: '#8db7b1', desk: '#c7ac88', chair: '#85a5c4',
  bench: '#85a5c4', equipment: '#a4bbc3', sink: '#c7dce1', locker: '#b9a7c9',
  trolley: '#9fc6b2', dining: '#d9b98a', toilet: '#e8eef2', shower: '#bcd9e0',
  waste: '#8a8f7a', fridge: '#cdd6e8', parking: '#7795b8', service: '#4baf84',
  elevator: '#b089c9', waiting: '#c6ad64', exit: '#7eb2b6', single_lane: '#9aa9d8',
};
const KIND_COLORS = {
  wall: '#607984', bed: '#75b4c1', furniture: '#a4bbc3', door: '#bf935c',
  service: '#4baf84', parking: '#7795b8', elevator: '#b089c9', waiting: '#c6ad64',
  exit: '#7eb2b6', single_lane: '#9aa9d8',
};
// 各物件默认高度（米）；asset 优先，kind 兜底。墙最高，柜类到顶，桌/床中等，点位贴地。
const ASSET_HEIGHT = {
  bed: 0.45, nurse_station: 1.1, cabinet: 1.05, medicine: 1.8, desk: 0.75, chair: 0.45,
  bench: 0.45, equipment: 0.6, sink: 0.8, locker: 1.8, trolley: 0.9, dining: 0.75,
  toilet: 0.5, shower: 1.9, waste: 0.6, fridge: 1.8, door: 2.0,
  parking: 0.05, service: 0.12, elevator: 0.1, waiting: 0.06, exit: 0.06, single_lane: 0.04,
};
const KIND_HEIGHT = {
  wall: 2.8, bed: 0.45, furniture: 0.7, door: 2.0,
  service: 0.12, parking: 0.05, elevator: 0.1, waiting: 0.06,
  exit: 0.06, single_lane: 0.04,
};
const FLOOR_GAP = 4; // 层间净空，对齐 PyBullet runtime 的 floor_z = index*4

const stage = document.getElementById('stage');
const notice = document.getElementById('notice');
const mapSelect = document.getElementById('mapSelect');
const floorSelect = document.getElementById('floorSelect');
const scaleInput = document.getElementById('scaleInput');
const mapTitle = document.getElementById('mapTitle');

let maps = [];
let current = null;
let scene, camera, renderer, controls;
let worldGroup = new THREE.Group();
let floorGroups = [];
let roofVisible = true;

function hex(color) {
  return new THREE.Color(color);
}

function buildScene() {
  scene = new THREE.Scene();
  scene.background = new THREE.Color('#eef2f5');
  scene.fog = new THREE.Fog('#eef2f5', 60, 160);

  camera = new THREE.PerspectiveCamera(50, stage.clientWidth / stage.clientHeight, 0.1, 500);
  camera.position.set(18, 22, 18);

  renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setSize(stage.clientWidth, stage.clientHeight);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  stage.appendChild(renderer.domElement);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.maxPolarAngle = Math.PI / 2 - 0.02;

  const ambient = new THREE.AmbientLight('#ffffff', 0.75);
  scene.add(ambient);
  const sun = new THREE.DirectionalLight('#ffffff', 1.1);
  sun.position.set(20, 35, 12);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.camera.left = -30; sun.shadow.camera.right = 30;
  sun.shadow.camera.top = 30; sun.shadow.camera.bottom = -30;
  scene.add(sun);

  const grid = new THREE.GridHelper(60, 60, '#c3d3d8', '#dde7ea');
  grid.position.y = -0.02;
  scene.add(grid);

  scene.add(worldGroup);
  window.addEventListener('resize', onResize);
  animate();
}

function onResize() {
  camera.aspect = stage.clientWidth / stage.clientHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(stage.clientWidth, stage.clientHeight);
}

function animate() {
  requestAnimationFrame(animate);
  controls.update();
  renderer.render(scene, camera);
}

function materialFor(obj) {
  const asset = obj.asset || obj.kind;
  const color = ASSET_COLORS[asset] || KIND_COLORS[obj.kind] || '#a4bbc3';
  return new THREE.MeshStandardMaterial({ color: hex(color), roughness: 0.85, metalness: 0.05 });
}

function heightFor(obj) {
  if (obj.z != null) return obj.z;
  const asset = obj.asset || obj.kind;
  return ASSET_HEIGHT[asset] ?? KIND_HEIGHT[obj.kind] ?? 0.6;
}

function addBox(group, obj, zBase) {
  const w = Math.max(0.05, obj.width);
  const isDoor = obj.kind === 'door';
  const d = isDoor ? 0.05 : Math.max(0.05, obj.height);
  const h = heightFor(obj);
  const geo = new THREE.BoxGeometry(w, h, d);
  const mesh = new THREE.Mesh(geo, materialFor(obj));
  // 地图坐标：x 沿 X，y 沿 Z（three 平面右手系，y 取负）；高度从地板面起算。
  mesh.position.set(obj.x, zBase + h / 2, -obj.y);
  mesh.rotation.y = -THREE.MathUtils.degToRad(obj.rotation || 0);
  mesh.castShadow = obj.kind !== 'parking' && obj.kind !== 'single_lane';
  mesh.receiveShadow = true;
  mesh.userData = { id: obj.id, kind: obj.kind, name: obj.name || obj.asset || obj.kind };
  group.add(mesh);
  if (obj.kind === 'bed') addPillow(mesh, w, d, h);
}

function addPillow(bedMesh, w, d, h) {
  const pillow = new THREE.Mesh(
    new THREE.BoxGeometry(w * 0.5, 0.12, d * 0.22),
    new THREE.MeshStandardMaterial({ color: '#eef6f7', roughness: 0.9 })
  );
  // 枕头放在床头一端（床局部 -Z 侧），随床一起旋转。
  pillow.position.set(0, h / 2 + 0.06, -d * 0.32);
  pillow.castShadow = true;
  bedMesh.add(pillow);
}

function buildFloor(floor, index) {
  const group = new THREE.Group();
  const zBase = index * FLOOR_GAP;

  // 地板薄板：有外墙轮廓时按多边形挤出，否则用矩形盒
  const slabMaterial = new THREE.MeshStandardMaterial({ color: '#e6edf0', roughness: 0.95 });
  let slab;
  if (Array.isArray(floor.outline) && floor.outline.length >= 3) {
    const shape = new THREE.Shape();
    floor.outline.forEach(([x, y], i) => i ? shape.lineTo(x, y) : shape.moveTo(x, y));
    shape.closePath();
    const geo = new THREE.ExtrudeGeometry(shape, { depth: 0.12, bevelEnabled: false });
    geo.rotateX(-Math.PI / 2); // 挤出方向落到竖直 Y，地图 y 映射到 -Z
    slab = new THREE.Mesh(geo, slabMaterial);
    slab.position.set(0, zBase - 0.12, 0);
  } else {
    slab = new THREE.Mesh(
      new THREE.BoxGeometry(floor.width, 0.12, floor.height),
      slabMaterial
    );
    slab.position.set(0, zBase - 0.06, 0);
  }
  slab.receiveShadow = true;
  group.add(slab);

  for (const obj of floor.objects || []) {
    try { addBox(group, obj, zBase); } catch (err) { /* 跳过异常对象 */ }
  }
  return group;
}

function renderMap(doc) {
  // 清空旧楼层
  for (const g of floorGroups) worldGroup.remove(g);
  floorGroups = [];
  current = doc;

  floorSelect.innerHTML = '<option value="__all__">整栋楼</option>';
  (doc.floors || []).forEach((floor, index) => {
    const group = buildFloor(floor, index);
    worldGroup.add(group);
    floorGroups.push(group);
    const opt = document.createElement('option');
    opt.value = floor.id;
    opt.textContent = floor.name || floor.id;
    floorSelect.appendChild(opt);
  });

  const scale = parseFloat(scaleInput.value) || 1;
  worldGroup.scale.setScalar(scale);
  mapTitle.textContent = `${doc.name || doc.id} · ${doc.floors.length} 层`;
  resetView();
}

function resetView() {
  if (!current) return;
  const visible = floorGroups.filter(g => g.visible);
  if (!visible.length) return;
  const box = new THREE.Box3();
  visible.forEach(g => box.expandByObject(g));
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const radius = Math.max(size.x, size.z, 4) * 0.9;
  controls.target.copy(center);
  camera.position.set(center.x + radius * 0.9, center.y + radius * 1.1, center.z + radius * 0.9);
  controls.update();
}

function applyFloorFilter() {
  const picked = floorSelect.value;
  floorGroups.forEach((g, i) => { g.visible = picked === '__all__' || current.floors[i].id === picked; });
  resetView();
}

function keyOf(map) { return `${map.id}@${map.version}`; }

async function loadMaps() {
  notice.textContent = '';
  const res = await fetch('/api/maps');
  maps = await res.json();
  mapSelect.innerHTML = '';
  const params = new URLSearchParams(location.search);
  const wantId = params.get('map_id');
  const wantVersion = params.get('version');
  let selected = null;
  maps.forEach(map => {
    const opt = document.createElement('option');
    opt.value = keyOf(map);
    opt.textContent = `${map.name || map.id}（v${map.version}）`;
    mapSelect.appendChild(opt);
    if (map.id === wantId && String(map.version) === String(wantVersion)) selected = map;
  });
  if (!selected) selected = maps[0];
  if (!selected) { notice.textContent = '还没有已保存的地图，请先在工作台保存一张病区地图。'; return; }
  mapSelect.value = keyOf(selected);
  renderMap(selected);
}

mapSelect.addEventListener('change', () => {
  const picked = maps.find(m => keyOf(m) === mapSelect.value);
  if (picked) renderMap(picked);
});
floorSelect.addEventListener('change', applyFloorFilter);
scaleInput.addEventListener('change', () => {
  const scale = parseFloat(scaleInput.value) || 1;
  worldGroup.scale.setScalar(scale);
  resetView();
});
document.getElementById('resetView').addEventListener('click', resetView);
document.getElementById('toggleRoof').addEventListener('click', () => {
  roofVisible = !roofVisible;
  document.getElementById('toggleRoof').setAttribute('aria-pressed', String(roofVisible));
});

buildScene();
loadMaps().catch(err => { notice.textContent = '地图加载失败：' + err.message + '\n' + (err.stack || ''); });
