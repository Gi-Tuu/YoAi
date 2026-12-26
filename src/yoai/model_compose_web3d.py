import base64
import base64
import json as _json
import tempfile
from pathlib import Path
from typing import Any

from yai_core import build_spec

from yoai.model_compose_blender import _parse_json_arg

# HTML 模板：Three.js 0.160.0 + RoomEnvironment 环境反射 + 平行传输截面放样 + 自动法线朝外 +
# 四视口检查图（左大 3/4 + 右正/侧/顶）/ 一键切单视图交互 + 按需渲染（不跑无限 rAF，无头软渲染秒出图）。
HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__TITLE__</title>
<style>
  html, body { margin:0; padding:0; width:100%; height:100%; overflow:hidden; background:__BG_HEX__; font-family:"Segoe UI","Microsoft YaHei",sans-serif; }
  canvas { display:block; width:100vw; height:100vh; }
  .vp-label { position:fixed; pointer-events:none; color:rgba(235,238,245,0.82); font-size:12px; font-weight:600; letter-spacing:0.4px; padding:4px 8px; background:rgba(18,20,26,0.42); border-radius:5px; z-index:5; }
  #modeBtn { position:fixed; top:10px; right:10px; z-index:10; cursor:pointer; border:1px solid rgba(255,255,255,0.16); background:rgba(24,27,35,0.72); color:#e8ebf2; font-size:12px; padding:5px 11px; border-radius:7px; backdrop-filter:blur(6px); }
  #modeBtn:hover { background:rgba(48,54,70,0.88); }
</style>
<script type="importmap">
__STATIC_IMPORTMAP__
</script>
</head>
<body>
<div class="vp-label" id="lblMain" style="left:16px; top:12px;">3/4 view</div>
<div class="vp-label" id="lblFront">front</div>
<div class="vp-label" id="lblSide">side</div>
<div class="vp-label" id="lblTop">top</div>
<button id="modeBtn">切换单视图交互</button>
<script type="module">
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";

const P = __PARAMS_JSON__;
const studio = String(P.studio || "auto").toLowerCase();
const BG_HEX = "__BG_HEX__";
const isClean = BG_HEX.toLowerCase() === "#d6dae3";

const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(1);
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
renderer.outputColorSpace = THREE.SRGBColorSpace;
document.body.prepend(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(BG_HEX);

const pmrem = new THREE.PMREMGenerator(renderer);
const envScene = new RoomEnvironment();
scene.environment = pmrem.fromScene(envScene, 0.04).texture;

// ---------------- 颜色与材质 ----------------
function colOf(c, fallback) {
  try {
    if (Array.isArray(c) && c.length >= 3) {
      return new THREE.Color().setRGB(Number(c[0]), Number(c[1]), Number(c[2]), THREE.SRGBColorSpace);
    }
    if (typeof c === "string" && c.trim()) return new THREE.Color(c.trim());
  } catch (e) {}
  return new THREE.Color(fallback || [0.7, 0.7, 0.72]);
}

const MAT_CACHE = new Map();
function makeMat(key, spec) {
  if (MAT_CACHE.has(key)) return MAT_CACHE.get(key);
  spec = spec || {};
  const kind = String(spec.kind || "plastic").toLowerCase();
  const c = colOf(spec.color, [0.68, 0.69, 0.72]);
  const params = { color: c, roughness: 0.55, metalness: 0.0, envMapIntensity: 0.9 };
  if (kind === "fur") {
    params.roughness = Number(spec.roughness || 0.85); params.sheen = 0.25; params.sheenRoughness = 0.7; params.sheenColor = c;
  } else if (kind === "matte") {
    params.roughness = Number(spec.roughness || 0.78);
  } else if (kind === "plastic") {
    params.roughness = Number(spec.roughness || 0.38); params.clearcoat = 0.25; params.clearcoatRoughness = 0.25;
  } else if (kind === "car_paint") {
    params.metalness = 0.68; params.roughness = Number(spec.roughness || 0.24);
    params.clearcoat = 1.0; params.clearcoatRoughness = 0.06; params.envMapIntensity = 1.3;
  } else if (kind === "metal") {
    params.metalness = 0.94; params.roughness = Number(spec.roughness || 0.22); params.envMapIntensity = 1.2;
  } else if (kind === "glass") {
    params.color = colOf(spec.color, [0.14, 0.17, 0.23]);
    params.transparent = true; params.opacity = Number(spec.opacity || 0.72);
    params.roughness = 0.06; params.metalness = 0.25; params.clearcoat = 1.0; params.envMapIntensity = 1.5;
  } else if (kind === "eye") {
    params.roughness = 0.07; params.clearcoat = 1.0; params.clearcoatRoughness = 0.03; params.envMapIntensity = 1.3;
  } else if (kind === "rubber") {
    params.roughness = 0.88; params.metalness = 0.02;
  } else if (kind === "emissive") {
    params.emissive = c; params.emissiveIntensity = Number(spec.emission || 1.4); params.roughness = 0.3;
  }
  const m = new THREE.MeshPhysicalMaterial(params);
  m.name = key;
  MAT_CACHE.set(key, m);
  return m;
}

function findKind(kindName, fallbackSpec) {
  const mats = P.materials || {};
  for (const k of Object.keys(mats)) {
    const spec = mats[k];
    if (spec && String(spec.kind || "").toLowerCase() === kindName) return makeMat(k, spec);
  }
  return makeMat("__builtin_" + kindName, fallbackSpec);
}

function getMat(name, inlineSpec) {
  if (inlineSpec) return makeMat("inline_" + JSON.stringify(inlineSpec), inlineSpec);
  if (name && P.materials && P.materials[name]) return makeMat(name, P.materials[name]);
  return makeMat("__default", { kind: "plastic", color: [0.62, 0.64, 0.68] });
}

// ---------------- 几何底层：顶点焊接、Laplacian 平滑、有向体积法线朝外自检 ----------------
function buildGeometry(posArr, idxArr, smoothIters, pinnedIdx, useColors, colorArr) {
  // 1) 按位置焊接重复顶点（封口中心与相邻环自然合并）
  const map = new Map();
  const pos = [];
  const remap = new Int32Array(posArr.length / 3);
  const oldToNew = new Map();
  for (let i = 0; i < posArr.length / 3; i++) {
    const x = posArr[i*3], y = posArr[i*3+1], z = posArr[i*3+2];
    const k = Math.round(x * 10000) + "_" + Math.round(y * 10000) + "_" + Math.round(z * 10000);
    let id = map.get(k);
    if (id === undefined) {
      id = pos.length / 3;
      map.set(k, id);
      pos.push(x, y, z);
    }
    remap[i] = id;
    if (!oldToNew.has(id)) oldToNew.set(id, i);
  }
  const idx = [];
  for (let i = 0; i < idxArr.length; i += 3) {
    const a = remap[idxArr[i]], b = remap[idxArr[i+1]], c = remap[idxArr[i+2]];
    if (a !== b && b !== c && a !== c) idx.push(a, b, c);
  }
  // 固定点（原 pinned 索引映射到新 id）
  const pinned = new Set();
  (pinnedIdx || []).forEach(pi => pinned.add(remap[pi]));

  // 2) Laplacian 邻域平滑（去折角，pin 点不动）
  const n = pos.length / 3;
  const neighbors = Array.from({ length: n }, () => new Set());
  for (let i = 0; i < idx.length; i += 3) {
    const a = idx[i], b = idx[i+1], c = idx[i+2];
    if (neighbors[a] && neighbors[b] && neighbors[c]) {
      neighbors[a].add(b); neighbors[a].add(c);
      neighbors[b].add(a); neighbors[b].add(c);
      neighbors[c].add(a); neighbors[c].add(b);
    }
  }
  for (let it = 0; it < (smoothIters || 0); it++) {
    const next = pos.slice();
    for (let v = 0; v < n; v++) {
      if (pinned.has(v)) continue;
      const nb = neighbors[v];
      if (!nb.size) continue;
      let sx = 0, sy = 0, sz = 0;
      nb.forEach(j => { sx += pos[j*3]; sy += pos[j*3+1]; sz += pos[j*3+2]; });
      next[v*3]   = pos[v*3]   * 0.5 + (sx / nb.size) * 0.5;
      next[v*3+1] = pos[v*3+1] * 0.5 + (sy / nb.size) * 0.5;
      next[v*3+2] = pos[v*3+2] * 0.5 + (sz / nb.size) * 0.5;
    }
    for (let i = 0; i < pos.length; i++) pos[i] = next[i];
  }

  // 3) 有向体积自检：相对质心求有向四面体体积和，负值说明整体内翻，翻转三角形绕序
  let cx = 0, cy = 0, cz = 0;
  for (let i = 0; i < pos.length; i += 3) { cx += pos[i]; cy += pos[i+1]; cz += pos[i+2]; }
  cx /= n; cy /= n; cz /= n;
  let vol6 = 0;
  const pa = new THREE.Vector3(), pb = new THREE.Vector3(), pc = new THREE.Vector3(), cr = new THREE.Vector3();
  for (let i = 0; i < idx.length; i += 3) {
    const a = idx[i]*3, b = idx[i+1]*3, c = idx[i+2]*3;
    pa.set(pos[a]-cx, pos[a+1]-cy, pos[a+2]-cz);
    pb.set(pos[b]-cx, pos[b+1]-cy, pos[b+2]-cz);
    pc.set(pos[c]-cx, pos[c+1]-cy, pos[c+2]-cz);
    cr.crossVectors(pb, pc);
    vol6 += pa.dot(cr);
  }
  if (vol6 < 0) {
    for (let i = 0; i < idx.length; i += 3) {
      const t = idx[i+1]; idx[i+1] = idx[i+2]; idx[i+2] = t;
    }
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  geo.setIndex(idx);
  if (useColors && colorArr) {
    // 顶点颜色按平滑后的焊接顶点位置取色（防开口色差）
    const cols = new Float32Array(pos.length);
    for (let v = 0; v < n; v++) {
      const orig = oldToNew.get(v);
      cols[v*3] = colorArr[orig*3]; cols[v*3+1] = colorArr[orig*3+1]; cols[v*3+2] = colorArr[orig*3+2];
    }
    geo.setAttribute("color", new THREE.BufferAttribute(cols, 3));
  }
  geo.computeVertexNormals();
  return geo;
}

// 平行传输标架（Rotation-Minimizing Frame）：与 Blender 端同一算法
function computeRMF(centers) {
  const m = centers.length;
  const tangents = [];
  for (let i = 0; i < m; i++) {
    const a = centers[Math.max(0, i - 1)], b = centers[Math.min(m - 1, i + 1)];
    const t = new THREE.Vector3().subVectors(b, a);
    if (t.length() < 1e-6) t.copy(tangents.length ? tangents[tangents.length - 1] : new THREE.Vector3(0, 0, 1));
    tangents.push(t.normalize());
  }
  const t0 = tangents[0];
  const upSeed = Math.abs(t0.z) < 0.98 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(0, 1, 0);
  let u0 = new THREE.Vector3().crossVectors(t0, upSeed);
  if (u0.length() < 1e-5) u0.set(1, 0, 0);
  u0.normalize();
  const us = [u0];
  for (let i = 1; i < m; i++) {
    const tp = tangents[i - 1], tc = tangents[i];
    const q = new THREE.Quaternion().setFromUnitVectors(tp, tc);
    const u = us[us.length - 1].clone().applyQuaternion(q);
    u.addScaledVector(tc, -u.dot(tc));
    if (u.length() < 1e-5) u.copy(us[us.length - 1]);
    u.normalize();
    us.push(u);
  }
  return { tangents, us };
}

function parseRing(r) {
  if (Array.isArray(r)) {
    if (r.length >= 5) return { c: new THREE.Vector3(+r[0], +r[1], +r[2]), rx: Math.max(0.005, +r[3]), ry: Math.max(0.005, +r[4]) };
    if (r.length === 4) return { c: new THREE.Vector3(+r[0], +r[1], +r[2]), rx: Math.max(0.005, +r[3]), ry: Math.max(0.005, +r[3]) };
  }
  if (r && typeof r === "object") {
    const p = r.pos || r.center || [0, 0, 0];
    return { c: new THREE.Vector3(+p[0], +p[1], +p[2]), rx: Math.max(0.005, +(r.rx ?? r.width ?? r.r ?? 0.1)), ry: Math.max(0.005, +(r.ry ?? r.height ?? r.r ?? 0.1)) };
  }
  return { c: new THREE.Vector3(), rx: 0.1, ry: 0.1 };
}

function loftGeometry(rawRings, part, overrideSeg) {
  const seg = Math.max(12, Math.min(48, overrideSeg || +(part.segments || 28)));
  const roundness = +(part.roundness || 0.9);
  const kExp = 0.18 + 0.82 * Math.max(0, Math.min(1, roundness)); // 超椭圆：低值宽肩侧壁直，1.0为椭圆
  const base = rawRings.map(parseRing);
  if (base.length < 2) base.push({ c: base[0].c.clone().add(new THREE.Vector3(0, 0, 0.2)), rx: base[0].rx * 0.4, ry: base[0].ry * 0.4 });

  // 线性插值加密（subdiv=4），不过冲自交，平滑交给 Laplacian
  let centers = [], rads = [];
  for (let i = 0; i < base.length - 1; i++) {
    const a = base[i], b = base[i + 1];
    for (let s = 0; s < 4; s++) {
      const t = s / 4.0;
      centers.push(a.c.clone().lerp(b.c, t));
      rads.push([a.rx + (b.rx - a.rx) * t, a.ry + (b.ry - a.ry) * t]);
    }
  }
  centers.push(base[base.length - 1].c.clone());
  rads.push([base[base.length - 1].rx, base[base.length - 1].ry]);

  // 首尾渐缩小环圆润收口（消除平切圆盘帽檐）
  const t0 = new THREE.Vector3().subVectors(centers[1], centers[0]);
  const t1 = new THREE.Vector3().subVectors(centers[centers.length - 1], centers[centers.length - 2]);
  const d0 = Math.max(0.02, t0.length() * 0.30), d1 = Math.max(0.02, t1.length() * 0.30);
  const t0d = t0.length() > 1e-6 ? t0.clone().normalize() : new THREE.Vector3(0, 0, -1);
  const t1d = t1.length() > 1e-6 ? t1.clone().normalize() : new THREE.Vector3(0, 0, 1);
  const cStart = centers[0].clone().addScaledVector(t0d, -d0 * 0.8);
  const cEnd = centers[centers.length - 1].clone().addScaledVector(t1d, d1 * 0.8);
  const r0 = [Math.max(0.006, rads[0][0] * 0.32), Math.max(0.006, rads[0][1] * 0.32)];
  const rEnd = [Math.max(0.006, rads[rads.length - 1][0] * 0.32), Math.max(0.006, rads[rads.length - 1][1] * 0.32)];
  const r0m = [rads[0][0] * 0.78, rads[0][1] * 0.78];
  const r1m = [rads[rads.length - 1][0] * 0.78, rads[rads.length - 1][1] * 0.78];

  const allC = [cStart, ...centers, cEnd];
  const allR = [r0, ...rads, rEnd];
  const { tangents, us } = computeRMF(allC);
  const m = allC.length;

  const posArr = [], idxArr = [];
  for (let i = 0; i < m; i++) {
    const U = us[i], T = tangents[i], V = new THREE.Vector3().crossVectors(T, U).normalize();
    const [rx, ry] = allR[i];
    for (let j = 0; j < seg; j++) {
      const th = (2.0 * Math.PI * j) / seg;
      const ct = Math.cos(th), st = Math.sin(th);
      const sx = Math.sign(ct) * Math.pow(Math.abs(ct), kExp);
      const sy = Math.sign(st) * Math.pow(Math.abs(st), kExp);
      const p = allC[i].clone().addScaledVector(U, rx * sx).addScaledVector(V, ry * sy);
      posArr.push(p.x, p.y, p.z);
    }
  }
  for (let i = 0; i < m - 1; i++) {
    for (let j = 0; j < seg; j++) {
      const a = i * seg + j, b = i * seg + (j + 1) % seg;
      const c = (i + 1) * seg + (j + 1) % seg, d = (i + 1) * seg + j;
      idxArr.push(a, b, d, b, c, d);
    }
  }
  const cap0 = posArr.length / 3; posArr.push(allC[0].x, allC[0].y, allC[0].z);
  const cap1 = posArr.length / 3; posArr.push(allC[m - 1].x, allC[m - 1].y, allC[m - 1].z);
  const baseLast = (m - 1) * seg;
  for (let j = 0; j < seg; j++) {
    idxArr.push(cap0, j, (j + 1) % seg);
    idxArr.push(cap1, baseLast + (j + 1) % seg, baseLast + j);
  }

  // 可选 belly 渐变：按局部坐标写顶点色（材质 color 置白防相乘变暗）
  let colArr = null;
  const belly = part.belly;
  if (belly && typeof belly === "object") {
    const axis = String(belly.axis || "z").toLowerCase();
    const ai = axis === "x" ? 0 : (axis === "y" ? 1 : 2);
    const lo = +(belly.min ?? 0), hi = +(belly.max ?? (lo + 0.5));
    const baseC = colOf((part.material_spec && part.material_spec.color) || (P.materials && P.materials[part.mat] && P.materials[part.mat].color), [0.8, 0.5, 0.2]);
    const bellyC = colOf(belly.color, [0.97, 0.92, 0.82]);
    colArr = [];
    for (let i = 0; i < posArr.length; i += 3) {
      const val = posArr[i + ai];
      let t = hi > lo ? (val - lo) / (hi - lo) : 0;
      t = Math.max(0, Math.min(1, t));
      // 底部（val<=lo）全 belly 色，顶部（val>=hi）全 base 色，smoothstep 过渡
      const s = (1 - t) * (1 - t) * (3 - 2 * (1 - t));
      colsPush(colArr, baseC, bellyC, s);
    }
  }
  return { geo: buildGeometry(posArr, idxArr, +(part.smooth_iters ?? 4), [cap0, cap1], !!colArr, colArr), vertexColored: !!colArr };
}

function colsPush(arr, baseC, targetC, t) {
  arr.push(baseC.r + (targetC.r - baseC.r) * t, baseC.g + (targetC.g - baseC.g) * t, baseC.b + (targetC.b - baseC.b) * t);
}

// 绕轴旋转放样（lathe）：profile = [[r, h], ...]，用于真车胎截面、轮毂、圆柱盘
function latheGeometry(profile, axis, segments) {
  const seg = segments || 48;
  const ax = String(axis || "x").toLowerCase();
  const A = ax === "x" ? new THREE.Vector3(1, 0, 0) : (ax === "y" ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1));
  const U = ax === "z" ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
  const V = new THREE.Vector3().crossVectors(A, U).normalize();
  const posArr = [], idxArr = [];
  const np = profile.length;
  for (let i = 0; i < np; i++) {
    const [r, h] = profile[i];
    for (let j = 0; j < seg; j++) {
      const th = (2.0 * Math.PI * j) / seg;
      const p = A.clone().multiplyScalar(h).addScaledVector(U, r * Math.cos(th)).addScaledVector(V, r * Math.sin(th));
      posArr.push(p.x, p.y, p.z);
    }
  }
  for (let i = 0; i < np - 1; i++) {
    for (let j = 0; j < seg; j++) {
      const a = i * seg + j, b = i * seg + (j + 1) % seg;
      const c = (i + 1) * seg + (j + 1) % seg, d = (i + 1) * seg + j;
      idxArr.push(a, b, c, a, c, d);
    }
  }
  return buildGeometry(posArr, idxArr, 1, [], false, null);
}

function applyTransform(obj, part) {
  if (part.location) obj.position.set(+part.location[0], +part.location[1], +part.location[2]);
  if (part.rotation_deg) {
    obj.rotation.order = "XYZ";
    obj.rotation.set(part.rotation_deg[0] * Math.PI / 180, part.rotation_deg[1] * Math.PI / 180, part.rotation_deg[2] * Math.PI / 180);
  }
}

const modelGroup = new THREE.Group();
scene.add(modelGroup);
let meshCounter = 0;

function addMesh(geo, mat, part, extraColor) {
  let useMat = mat;
  if (extraColor && part.belly) {
    // belly 顶点色模式下克隆材质并将 color 置白，避免颜色相乘变暗
    useMat = mat.clone();
    useMat.color.setRGB(1, 1, 1);
    useMat.vertexColors = true;
  }
  const m = new THREE.Mesh(geo, useMat);
  m.name = part.name || ("part_" + (meshCounter++));
  m.castShadow = true;
  m.receiveShadow = true;
  applyTransform(m, part);
  modelGroup.add(m);
  return m;
}

function buildSingle(part) {
  const t = String(part.type || "ellipsoid").toLowerCase();
  const out = [];
  if (t === "loft") {
    const { geo, vertexColored } = loftGeometry(part.rings || [], part);
    out.push(addMesh(geo, getMat(part.mat, part.material_spec), part, vertexColored));
  } else if (t === "ellipsoid" || t === "sphere") {
    const sc = part.scale || [part.r || 0.2, part.r || 0.2, part.r || 0.2];
    const geo = new THREE.SphereGeometry(1, 36, 26);
    geo.scale(+sc[0], +sc[1], +sc[2]);
    geo.computeVertexNormals();
    out.push(addMesh(geo, getMat(part.mat, part.material_spec), part, false));
  } else if (t === "box") {
    const sz = part.size || part.scale || [0.5, 0.5, 0.5];
    const r = Math.min(0.2, Math.min(...sz) * 0.25);
    const sh = roundedRectShape(sz[0], sz[1], Math.max(0.002, r));
    const geo = new THREE.ExtrudeGeometry(sh, { depth: Math.max(0.005, sz[2] - r * 2), bevelEnabled: true, bevelThickness: r, bevelSize: r * 0.5, bevelSegments: 3 });
    geo.translate(0, 0, -sz[2] / 2 + r);
    geo.computeVertexNormals();
    out.push(addMesh(geo, getMat(part.mat, part.material_spec), part, false));
  } else if (t === "extrude") {
    const pts = (part.points || [[-0.1, -0.1], [0.1, -0.1], [0, 0.15]]).map(p => new THREE.Vector2(+p[0], +p[1]));
    const depth = Math.max(0.01, +(part.depth ?? 0.14));
    const bevel = Math.max(0, Math.min(depth * 0.45, +(part.bevel ?? 0.03)));
    const sh = new THREE.Shape(pts);
    const raw = new THREE.ExtrudeGeometry(sh, {
      depth: depth, bevelEnabled: bevel > 0, bevelThickness: bevel, bevelSize: bevel, bevelSegments: 4, curveSegments: 12
    });
    // 展平为非索引以正确焊接顶点并绕序自检
    const nonIdx = raw.index ? raw.toNonIndexed() : raw;
    const pAttr = nonIdx.getAttribute("position");
    const ax = String(part.axis || "y").toLowerCase();
    const posArr = [], idxArr = [];
    for (let i = 0; i < pAttr.count; i++) {
      const u = pAttr.getX(i), v = pAttr.getY(i), w = pAttr.getZ(i) - depth / 2.0;
      if (ax === "z") posArr.push(u, v, w);
      else if (ax === "x") posArr.push(w, u, v);
      else posArr.push(u, w, v); // axis='y'：(u, v) 映射到 (x, z)，沿 Y 挤出居中
    }
    for (let i = 0; i + 2 < pAttr.count; i += 3) idxArr.push(i, i + 1, i + 2);
    const sub = +(part.subsurf || 0);
    const iters = sub >= 2 ? 5 : (sub === 1 ? 3 : 0);
    const geo = buildGeometry(posArr, idxArr, iters, [], false, null);
    out.push(addMesh(geo, getMat(part.mat, part.material_spec), part, false));
  } else if (t === "wheel") {
    const R = +(part.radius || 0.35), W = +(part.width || 0.26);
    const ax = String(part.axis || "x").toLowerCase();
    const rIn = R * 0.60;
    // 扁宽带圆肩胎圈（真实轮胎截面，而不是救生圈圆环）
    const tireProfile = [
      [rIn, -W * 0.42], [R * 0.85, -W * 0.50], [R * 0.96, -W * 0.46], [R, -W * 0.34],
      [R, W * 0.34], [R * 0.96, W * 0.46], [R * 0.85, W * 0.50], [rIn, W * 0.42]
    ];
    const tireGeo = latheGeometry(tireProfile, ax, 52);
    const tireMat = part.tire_mat ? getMat(part.tire_mat) : findKind("rubber", { kind: "rubber", color: [0.05, 0.05, 0.06] });
    const rimMat = part.rim_mat ? getMat(part.rim_mat) : findKind("metal", { kind: "metal", color: [0.82, 0.84, 0.88] });

    const grp = new THREE.Group();
    const tireMesh = new THREE.Mesh(tireGeo, tireMat);
    tireMesh.castShadow = true; tireMesh.receiveShadow = true;
    grp.add(tireMesh);
    // 内衬轮毂基盘
    const barrelGeo = latheGeometry([[0, -W * 0.34], [rIn * 1.01, -W * 0.34], [rIn * 1.01, W * 0.34], [0, W * 0.34]], ax, 40);
    const barrel = new THREE.Mesh(barrelGeo, findKind("metal_dark", { kind: "metal", color: [0.18, 0.19, 0.22] }));
    grp.add(barrel);

    // 两侧 5 辐轮毂 + 中心毂盖（默认 5 辐，spokes 可改，0 为纯盘）
    const spokes = part.spokes !== undefined ? +part.spokes : 5;
    // 用局部 Z 为轮轴的子组装辐条与中心毂盖，再整体旋转对齐目标车轴 ax
    for (const side of [-1, 1]) {
      const hOffset = side * W * 0.35;
      const sub = new THREE.Group();
      sub.position.z = hOffset;
      for (let s = 0; s < Math.max(0, spokes); s++) {
        const ang = (2.0 * Math.PI * s) / Math.max(1, spokes);
        const bg = new THREE.BoxGeometry(rIn * 0.22, rIn * 0.92, W * 0.11);
        const sm = new THREE.Mesh(bg, rimMat);
        sm.position.set(Math.sin(-ang) * 0, rIn * 0.46, 0);
        const holder = new THREE.Group();
        holder.add(sm);
        holder.rotation.z = ang;
        sub.add(holder);
      }
      const hubGeo = new THREE.CylinderGeometry(rIn * 0.26, rIn * 0.26, W * 0.15, 24);
      hubGeo.rotateX(Math.PI / 2);
      sub.add(new THREE.Mesh(hubGeo, rimMat));
      // 把 sub（局部 Z 为轴向）旋转到全局 axis，并平移到轴向偏移 hOffset
      const subWrap = new THREE.Group();
      subWrap.add(sub);
      if (ax === "x") subWrap.rotation.y = Math.PI / 2;
      else if (ax === "y") subWrap.rotation.x = -Math.PI / 2;
      subWrap.position.copy(axisOffsetVec(ax, hOffset));
      grp.add(subWrap);
    }
    applyTransform(grp, part);
    modelGroup.add(grp);
    return grp;
  } else if (t === "tube") {
    const ptsRaw = (part.points || [[0, 0, 0], [0, 0.5, 0.3]]).map(p => new THREE.Vector3(+p[0], +p[1], +p[2]));
    if (ptsRaw.length < 2) ptsRaw.push(ptsRaw[0].clone().add(new THREE.Vector3(0, 0.3, 0.1)));
    const curve = new THREE.CatmullRomCurve3(ptsRaw);
    const N = Math.max(12, Math.min(48, +(part.samples || 32)));
    const r0 = +(part.radius || 0.07), r1 = +(part.tip_radius ?? r0 * 0.75);
    const rings = [];
    for (let i = 0; i <= N; i++) {
      const t = i / N;
      const p = curve.getPoint(t);
      const rr = r0 + (r1 - r0) * t;
      rings.push([p.x, p.y, p.z, rr, rr]);
    }
    const { geo } = loftGeometry(rings, { ...part, smooth_iters: 2 });
    out.push(addMesh(geo, getMat(part.mat, part.material_spec), part, false));
  } else {
    // 未识别 type 回退为圆球，避免单个部件名写错就整体失败
    const sc = part.scale || [0.15, 0.15, 0.15];
    const geo = new THREE.SphereGeometry(1, 24, 16);
    geo.scale(+sc[0], +sc[1], +sc[2]);
    out.push(addMesh(geo, getMat(part.mat, part.material_spec), part, false));
  }
  return out;
}

function axisOffsetVec(ax, h) {
  return ax === "x" ? new THREE.Vector3(h, 0, 0) : (ax === "y" ? new THREE.Vector3(0, h, 0) : new THREE.Vector3(0, 0, h));
}
function roundedRectShape(w, h, r) {
  const s = new THREE.Shape();
  const x = -w / 2, y = -h / 2;
  s.moveTo(x + r, y);
  s.lineTo(x + w - r, y); s.quadraticCurveTo(x + w, y, x + w, y + r);
  s.lineTo(x + w, y + h - r); s.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  s.lineTo(x + r, y + h); s.quadraticCurveTo(x, y + h, x, y + h - r);
  s.lineTo(x, y + r); s.quadraticCurveTo(x, y, x + r, y);
  return s;
}

// 创建部件（mirror 坐标对称重建，与 Blender 端规则完全一致，绝不用负缩放导致反面变黑）
window.__PART_ERRORS = [];
function spawnPart(idx, part) {
  if (!part || typeof part !== "object") return;
  try {
    _spawnPartInner(idx, part);
  } catch (err) {
    window.__PART_ERRORS.push((part.name || ("idx_" + idx)) + ": " + String(err && err.message ? err.message : err).slice(0, 160));
  }
}

function _spawnPartInner(idx, part) {
  buildSingle(part);
  const mir = String(part.mirror || "").toLowerCase();
  if (mir === "x" || mir === "y") {
    const ai = mir === "x" ? 0 : 1;
    const p2 = JSON.parse(JSON.stringify(part));
    delete p2.mirror;
    if (p2.location) p2.location[ai] = -Number(p2.location[ai]);
    if (p2.rings) for (const r of p2.rings) if (Array.isArray(r)) r[ai] = -Number(r[ai]);
    if (p2.points && p2.type === "tube") for (const p of p2.points) p[ai] = -Number(p[ai]);
    if (p2.points && p2.type === "extrude" && ai === 0) for (const p of p2.points) p[0] = -Number(p[0]);
    if (p2.rotation_deg) {
      const rd = p2.rotation_deg.map(Number);
      if (ai === 0) { rd[1] = -rd[1]; rd[2] = -rd[2]; }
      else { rd[0] = -rd[0]; rd[2] = -rd[2]; }
      p2.rotation_deg = rd;
    }
    try { buildSingle(p2); } catch (err2) { window.__PART_ERRORS.push('mirror_' + String(part.name) + ': ' + String(err2)); }
  }
}

(P.parts || []).forEach((pt, i) => spawnPart(i, pt));

// ---------------- 包围盒、地面接触影、灯光 ----------------
scene.updateMatrixWorld(true);
const box = new THREE.Box3().setFromObject(modelGroup);
const size = new THREE.Vector3();
const center = new THREE.Vector3();
if (box.isEmpty()) {
  center.set(0, 0, 0.5); size.set(1, 1, 1);
} else {
  box.getSize(size);
  box.getCenter(center);
}
const maxDim = Math.max(size.x, size.y, size.z, 0.2);

// 纯色地面（MeshBasicMaterial 不受光，颜色严格等于背景色，四视角永远无缝无地平线）+ ShadowMaterial 接触阴影层
const floorZ = box.isEmpty() ? 0 : box.min.z - 0.004;
const groundSolid = new THREE.Mesh(
  new THREE.CircleGeometry(maxDim * 80, 64),
  new THREE.MeshBasicMaterial({ color: new THREE.Color(BG_HEX) })
);
groundSolid.position.set(center.x, center.y, floorZ);
scene.add(groundSolid);

const shadowPlane = new THREE.Mesh(
  new THREE.CircleGeometry(maxDim * 8, 64),
  new THREE.ShadowMaterial({ opacity: isClean ? 0.22 : 0.38 })
);
shadowPlane.position.set(center.x, center.y, floorZ + 0.002);
shadowPlane.receiveShadow = true;
scene.add(shadowPlane);

const hemi = new THREE.HemisphereLight(0xffffff, isClean ? 0x9aa0ad : 0x2a2d36, 0.85);
scene.add(hemi);

const keyLight = new THREE.DirectionalLight(0xffffff, 2.1);
keyLight.position.set(center.x + maxDim * 2.2, center.y - maxDim * 2.6, center.z + maxDim * 3.8);
keyLight.target.position.copy(center);
keyLight.castShadow = true;
keyLight.shadow.mapSize.set(2048, 2048);
const sc = keyLight.shadow.camera;
sc.left = -maxDim * 1.4; sc.right = maxDim * 1.4;
sc.top = maxDim * 1.4; sc.bottom = -maxDim * 1.4;
sc.near = 0.1; sc.far = maxDim * 14;
keyLight.shadow.bias = -0.0005;
keyLight.shadow.radius = 4;
scene.add(keyLight); scene.add(keyLight.target);

const fillLight = new THREE.DirectionalLight(0xdce8ff, 0.95);
fillLight.position.set(center.x - maxDim * 3.0, center.y - maxDim * 1.6, center.z + maxDim * 1.8);
scene.add(fillLight);

const rimLight = new THREE.DirectionalLight(0xffffff, 1.5);
rimLight.position.set(center.x + maxDim * 0.4, center.y + maxDim * 3.4, center.z + maxDim * 2.8);
scene.add(rimLight);

if (studio !== "character") {
  // 产品顶部条形高光感补光（Three 中用点光/方向光柔和模拟）
  const topL = new THREE.DirectionalLight(0xffffff, 1.1);
  topL.position.set(center.x - maxDim * 1.5, center.y, center.z + maxDim * 4.5);
  scene.add(topL);
}

// ---------------- 多视口相机与渲染（每个视口独立 aspect，不变形） ----------------
const camMain = new THREE.PerspectiveCamera(32, 1, maxDim * 0.05, maxDim * 200);
camMain.up.set(0, 0, 1);
const camFront = new THREE.PerspectiveCamera(32, 1, maxDim * 0.05, maxDim * 200); camFront.up.set(0, 0, 1);
const camSide  = new THREE.PerspectiveCamera(32, 1, maxDim * 0.05, maxDim * 200); camSide.up.set(0, 0, 1);
const camTop   = new THREE.PerspectiveCamera(32, 1, maxDim * 0.05, maxDim * 200); camTop.up.set(0, 0, 1);

function fitDistForDir(dirVec, aspect) {
  const vFovRad = 32 * Math.PI / 180;
  const t16 = Math.tan(vFovRad / 2);
  const dir = dirVec.clone().normalize();
  let vh, hw;
  if (dir.z > 0.92) {
    // 顶视：垂直方向对应车长 size.y，水平对应车宽 size.x
    vh = size.y * 0.52; hw = size.x * 0.52;
  } else {
    // 精确正交投影半宽/半高（hLen=cos(elev)、dir.z=sin(elev)），保证任何视角完整入画不裁切
    hw = (Math.abs(dir.x) * size.y + Math.abs(dir.y) * size.x) * 0.52;
    const hLen = Math.hypot(dir.x, dir.y);
    const spanForward = (Math.abs(dir.x) * size.x + Math.abs(dir.y) * size.y) * 0.5;
    vh = spanForward * dir.z + size.z * 0.5 * hLen;
  }
  return (Math.max(vh, hw / Math.max(0.25, aspect)) / t16) * 1.16;
}
function setCam(cam, dirVec, aspect, targetOffsetZ) {
  cam.aspect = aspect;
  cam.updateProjectionMatrix();
  const t = center.clone();
  t.z += (targetOffsetZ || 0) - size.z * 0.03;
  const d = fitDistForDir(dirVec, aspect);
  const dir = dirVec.clone().normalize();
  cam.position.copy(t).addScaledVector(dir, d);
  cam.lookAt(t);
}

const controls = new OrbitControls(camMain, renderer.domElement);
controls.enableDamping = false;
controls.target.set(center.x, center.y, center.z - size.z * 0.03);

let viewMode = "quad"; // quad（四视口检查） | single（单视图交互）
const labelDefs = [
  { id: "lblMain", text: "3/4 view" },
  { id: "lblFront", text: "front" },
  { id: "lblSide", text: "side" },
  { id: "lblTop", text: "top" }
];

function layoutViewports() {
  const W = window.innerWidth, H = window.innerHeight;
  const gap = 6;
  const leftW = Math.floor(W * 0.625) - gap;
  const rightX = leftW + gap * 2;
  const rightW = W - rightX - gap;
  const eachH = Math.floor((H - gap * 4) / 3);
  // WebGL viewport 的 y 从底部算起
  const vMain  = { x: gap, y: gap, w: leftW, h: H - gap * 2, cam: camMain, dir: new THREE.Vector3(-0.60, -0.94, 0.52), labelY: 12 };
  const vFront = { x: rightX, y: H - gap - eachH, w: rightW, h: eachH, cam: camFront, dir: new THREE.Vector3(0, -1, 0.32), labelY: H - gap - eachH + 6 };
  const vSide  = { x: rightX, y: gap * 2 + eachH, w: rightW, h: eachH, cam: camSide, dir: new THREE.Vector3(1, 0, 0.32), labelY: (H - gap * 2 - eachH * 2) + gap + 6 };
  const vTop   = { x: rightX, y: gap, w: rightW, h: eachH, cam: camTop, dir: new THREE.Vector3(0, -0.001, 1), labelY: gap + 6 };
  // 修正各小视口 CSS label 位置：top=0 在最上方(front)，中间 side，最下方 top
  const lblFront = document.getElementById("lblFront");
  const lblSide = document.getElementById("lblSide");
  const lblTop = document.getElementById("lblTop");
  lblFront.style.left = (rightX + 8) + "px"; lblFront.style.top = (gap + 6) + "px";
  lblSide.style.left = (rightX + 8) + "px"; lblSide.style.top = (gap * 2 + eachH + 6) + "px";
  lblTop.style.left = (rightX + 8) + "px"; lblTop.style.top = (gap * 3 + eachH * 2 + 6) + "px";
  return [vMain, vFront, vSide, vTop];
}

function renderAll() {
  const W = window.innerWidth, H = window.innerHeight;
  renderer.setScissorTest(false);
  renderer.setClearColor(new THREE.Color(BG_HEX), 1);
  renderer.clear();
  if (viewMode === "single") {
    controls.enabled = true;
    camMain.aspect = W / H;
    camMain.updateProjectionMatrix();
    renderer.setViewport(0, 0, W, H);
    renderer.render(scene, camMain);
  } else {
    const vps = layoutViewports();
    renderer.setScissorTest(true);
    for (let i = 0; i < vps.length; i++) {
      const vp = vps[i];
      // 主视口若被用户拖动过则尊重 controls 位置；未拖动时按默认角度
      if (i !== 0 || !mainTouched) {
        setCam(vp.cam, vp.dir, vp.w / vp.h, 0);
      } else {
        vp.cam.aspect = vp.w / vp.h;
        vp.cam.updateProjectionMatrix();
      }
      renderer.setViewport(vp.x, vp.y, vp.w, vp.h);
      renderer.setScissor(vp.x, vp.y, vp.w, vp.h);
      renderer.render(scene, vp.cam);
    }
    renderer.setScissorTest(false);
  }
}

let mainTouched = false;
controls.addEventListener("change", () => { mainTouched = true; renderAll(); });

const btn = document.getElementById("modeBtn");
function applyMode() {
  const mainLbl = document.getElementById("lblMain");
  if (viewMode === "single") {
    mainLbl.style.display = "none";
    btn.textContent = "切换四视图检查";
    camMain.aspect = window.innerWidth / window.innerHeight;
    camMain.updateProjectionMatrix();
  } else {
    mainLbl.style.display = "block";
    btn.textContent = "切换单视图交互";
    for (const d of labelDefs) document.getElementById(d.id).style.display = "block";
    mainTouched = false;
    controls.target.set(center.x, center.y, center.z - size.z * 0.03);
  }
  if (viewMode === "single") {
    document.getElementById("lblFront").style.display = "none";
    document.getElementById("lblSide").style.display = "none";
    document.getElementById("lblTop").style.display = "none";
  }
  renderAll();
}
btn.addEventListener("click", () => { viewMode = viewMode === "quad" ? "single" : "quad"; applyMode(); });
window.addEventListener("resize", () => { renderer.setSize(window.innerWidth, window.innerHeight); renderAll(); });

// 首帧同步立即渲染（确保无头截图 module 加载完必有完整画面）
setCam(camMain, new THREE.Vector3(-0.60, -0.94, 0.52), (window.innerWidth * 0.625) / window.innerHeight, 0);
controls.target.set(center.x, center.y, center.z - size.z * 0.03);
controls.update();
mainTouched = false;
renderAll();
window.__YOAI_READY = true;
</script>
</body>
</html>
"""


def _bg_for_studio(params: dict[str, Any]) -> str:
    studio = str(params.get("studio") or "auto").lower()
    if studio == "auto":
        mats = params.get("materials") or {}
        kinds = {str((v or {}).get("kind") or "").lower() for v in mats.values() if isinstance(v, dict)}
        studio = "product" if ("car_paint" in kinds or "metal" in kinds) else "character"
    if studio == "clean":
        return "#d6dae3"
    if studio == "product":
        return "#20232c"
    return "#2a292f"


def render_web3d_html(root: Path, params: dict[str, Any]) -> dict[str, Any]:
    """生成 Three.js HTML（不截图），供预览与无头截图。"""
    root = Path(root)
    parts = params.get("parts")
    if not isinstance(parts, list) or not parts:
        return {"ok": False, "error": "parts 不能为空：请给至少一个部件参数（loft / ellipsoid / extrude / wheel / tube）"}
    stem_raw = str(params.get("name") or "model").strip()
    stem = "".join(ch for ch in stem_raw if ch.isalnum() or ch in ("_", "-"))[:40] or "model"
    out_rel = str(params.get("output_dir") or "").strip().strip("/\\")
    if out_rel:
        target_dir = (root / out_rel).resolve()
        if not str(target_dir).startswith(str(root.resolve())):
            return {"ok": False, "error": "output_dir 必须在生效根目录内"}
    else:
        target_dir = (root / "web3d").resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    payload = dict(params)
    # 防止 JSON 中的 </script> 提前闭合标签
    params_json = _json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    title = str(params.get("title") or params.get("name") or "3D Model")
    from yoai.web3d_vendor import get_web3d_vendor
    vendor = get_web3d_vendor()
    def _duri(code: str) -> str:
        b64 = base64.b64encode(code.encode("utf-8")).decode("ascii")
        return "data:text/javascript;base64," + b64
    importmap_json = _json.dumps({"imports": {
        "three": _duri(vendor["three"]),
        "three/addons/controls/OrbitControls.js": _duri(vendor["orbit"]),
        "three/addons/environments/RoomEnvironment.js": _duri(vendor["room"]),
    }}, ensure_ascii=False)
    html = (HTML_TEMPLATE
            .replace("__STATIC_IMPORTMAP__", importmap_json)
            .replace("__PARAMS_JSON__", params_json)
            .replace("__TITLE__", title.replace("<", "").replace(">", ""))
            .replace("__BG_HEX__", _bg_for_studio(payload)))
    html_path = target_dir / f"{stem}.html"
    html_path.write_text(html, encoding="utf-8")
    return {"ok": True, "html": str(html_path), "out_dir": str(target_dir), "stem": stem}


def model_compose_web3d(
    name: str,
    blueprint: dict | None = None,
    parts: list | None = None,
    materials: dict | None = None,
    studio: str = "auto",
    check_focus: str = "",
    output_dir: str = "",
    wait_ms: int = 4500,
    auto_vision: bool = True,
) -> str:
    """用结构化部件参数直接生成 Three.js 3D 网页（.html）+ 自动无头四视角截图 + 视觉模型看图反馈，不需要手写 Three.js 代码。

    parts：部件数组（坐标约定与 Blender compose 完全一致：Z 向上、车头/正脸朝 -Y、X 左右，mirror='x' 自动左右对称镜像）。每个部件支持五种 type：
    - loft（流线体/车身/躯干/头部主力，推荐）：{"type":"loft","name":"Body","mat":"paint","rings":[[x,y,z,半宽rx,半高ry],...]}
      rings 按从车尾到车头（沿 Y 减小方向）或从下到上给 4~7 个截面，工具自动平行传输防扭转、首尾圆润收口、顶点平滑与法线朝外；belly 可选做双色渐变。
    - ellipsoid（椭球：车灯/后视镜/五官）：{"type":"ellipsoid","location":[x,y,z],"scale":[rx,ry,rz],"rotation_deg":[0,0,0],"mat":"glass"}
    - box（圆角盒：尾翼支柱/挡板/底座，可选便捷类型）：{"type":"box","size":[宽x,深y,高z],"location":[x,y,z],"mat":"paint"}
    - extrude（轮廓挤出：尾翼/扰流板/耳朵/侧裙/翼面）：{"type":"extrude","points":[[u,v],...],"depth":0.2,"bevel":0.03,"subsurf":1,"axis":"y","location":[x,y,z],"mat":"paint"}
      axis='y' 时 points 的 [u,v] 对应 (x,z) 沿 Y 挤出；axis='z' 时 [u,v] 对应 (x,y) 沿 Z 挤出。
    - wheel（标准车轮，轴向默认 X、扁宽胎面+5辐金属轮毂，不再用圆环胎）：{"type":"wheel","location":[x,y,z],"radius":0.35,"width":0.26,"axis":"x","tire_mat":"rubber","rim_mat":"metal","spokes":5,"mirror":"x"}
      注意：四轮请在左前轮（x 为负）给一个带 mirror='x' 的前轮 + 左后轮给一个带 mirror='x' 的后轮即可得四轮，且四轮坐标在车厢两侧、触地 z = radius。
    - tube（圆管：排气管/尾喉/把手/天线）：{"type":"tube","points":[[x,y,z],...],"radius":0.05,"tip_radius":0.04,"mat":"chrome"}
    公共字段：location、rotation_deg（角度制）、mirror:'x'（不要给居中部件加 mirror）。
    materials：{名字:{"kind":...,"color":[r,g,b](0~1 浮点)}}，kind 支持 car_paint(车漆带清漆)/metal(金属)/glass(车窗玻璃半透明)/rubber(轮胎橡胶)/plastic/matte/fur/eye/emissive(大灯尾灯发光)。
    studio：灯光背景，"auto"(有车漆/金属自动 product 暗色高级棚，否则 character) / "product" / "character" / "clean"(浅灰底)。
    check_focus：自动视觉检查关注点（如 "这是跑车，看车身是否低趴流线、轮子是否嵌进翼子板、比例像不像跑车"）。
    返回真实生成的 html 路径（用户可在界面直接预览、点「切换单视图交互」鼠标拖拽旋转）+ screenshot 四视角截图路径 + vision_ok / analysis 真实视觉点评。若 analysis 指出造型问题，改对应 parts 参数再调一次本工具即可迭代。
    """
    from yoai.tools_preview import _render_html_svg

    # 与 Blender 工具共享同一生效根，确保输出路径落在生效根内
    from yoai.blender_tools import _root_dir
    eff_root = _root_dir()
    from yoai.model_blueprints import resolve_compose_inputs
    resolved = resolve_compose_inputs(parts, materials, studio, blueprint)
    if not resolved.get("ok"):
        return _json.dumps(resolved, ensure_ascii=False)
    params: dict[str, Any] = {
        "name": str(name or "model"),
        "parts": resolved["parts"],
        "materials": resolved["materials"],
        "studio": resolved["studio"],
        "output_dir": str(output_dir or ""),
    }
    gen = render_web3d_html(eff_root, params)
    if not gen.get("ok"):
        return _json.dumps(gen, ensure_ascii=False)
    html_path = Path(gen["html"])
    try:
        wait_ms_f = float(wait_ms or 4500)
    except (TypeError, ValueError):
        wait_ms_f = 4500.0
    shot_path, shot_err = _render_html_svg(html_path, int(max(2500, min(15000, wait_ms_f))))
    # 截图非空自检：若截到近纯色背景（WebGL 合成器首帧未就绪），自动延迟后重拍，最多 3 次
    def _looks_blank(png_path) -> bool:
        try:
            from PIL import Image, ImageStat
            im = Image.open(png_path).convert("RGB").resize((160, 120))
            st = ImageStat.Stat(im)
            # 纯背景图标准差极小（<4.0）；正常有模型时标准差远大于 8
            return max(st.stddev) < 4.0
        except Exception:
            try:
                return Path(png_path).stat().st_size < 25_000
            except Exception:
                return False
    for _retry_shot in range(2):
        if shot_path is not None and not _looks_blank(shot_path):
            break
        import time as _time
        _time.sleep(1.2)
        shot_path, shot_err = _render_html_svg(html_path, int(max(3500, min(15000, wait_ms_f))))
    res: dict[str, Any] = {
        "ok": shot_path is not None and Path(shot_path).is_file(),
        "html": str(html_path),
        "screenshot": str(shot_path) if shot_path else "",
        "layout": "四视口检查图（左侧大图=3/4斜前主视图，右侧上中下=front正视/side侧视/top顶视）",
    }
    if not res["ok"]:
        res["error"] = f"HTML 已生成，但无头截图失败：{shot_err}（可稍后调 preview_file(path=html路径, wait_ms=6000) 重试截图）"
        return _json.dumps(res, ensure_ascii=False)

    q = str(check_focus or "").strip() or "超跑/目标像不像、车轮有没有嵌在轮拱、部件是否悬空错位"
    target_desc = str(params.get("name") or "3D模型") + "（网页端 3D 模型四视角图）"
    if bool(auto_vision):
        from yoai.model_blueprints import fast_vision_feedback
        vok, vtext = fast_vision_feedback(Path(shot_path), q, target_desc, budget_s=22.0)
        got_text = bool(vok and str(vtext or "").strip())
        res["vision_ok"] = bool(got_text)
        if not got_text and (not vtext or "返回空" not in vtext):
            vtext = str(vtext or "视觉模型连续两次返回空内容")
        if res["vision_ok"]:
            res["analysis"] = vtext
            res["hint"] = "本工具已内置视觉看图验收（analysis 即真实点评），请勿再调用 preview_file 复查同一截图。若 analysis 无【缺部件/部件悬空/严重穿模】等硬伤（仅风格或细节建议），请直接把 html 文件路径用普通文本交付给用户（用户可打开交互预览旋转查看），不要为追求完美反复修改；确需微调时只改 blueprint 数值旋钮（如 roof_height 越小越低趴、wheel_radius 越大轮越大、length 车身长），不要手写额外 parts，最多再迭代 1~2 轮就必须交付。交付时 html 路径必须原样复制本返回 JSON 中 html 字段的完整绝对路径字符串，禁止根据相对路径自行拼接目录前缀。compose 已确认渲染成功，禁止再用 file_read 读取生成的 html 源码（内嵌离线库很大，读取超限报错会干扰任务状态）。"
        else:
            res["analysis"] = ""
            res["error_vision"] = vtext
            res["hint"] = f"HTML 与四视角截图已真实生成（screenshot 路径有效），本次内嵌视觉检查未返回（{vtext}）。可调用 preview_file(path=screenshot) 看图确认，或把 HTML 路径交付给用户预览。"
    else:
        res["vision_ok"] = False
        res["hint"] = "已生成 HTML 与四视角截图（本次未开自动视觉分析），可 preview_file 看图确认后交付。"
    return _json.dumps(res, ensure_ascii=False)


def web3d_compose_tool_spec(root: str | Path) -> Any:
    s = build_spec(model_compose_web3d)
    s.description = (
        "参数化结构化 Three.js 3D 建模（网页首选，无需手写 HTML/Three.js 代码，产物离线自包含不依赖 CDN）：优先传 blueprint 语义参数——（本工具自带视觉点评 analysis，无需另调 preview_file 复查；微调最多 2 轮无硬伤即交付。）"
        "四足动物/萌宠传 blueprint={'type':'quadruped','animal':'柴犬'}，汽车/跑车传 blueprint={'type':'car','car_kind':'supercar'}，"
        "工具自动精确算好五官/车轮/对称坐标、车漆玻璃材质环境反射与多辐轮毂，生成 HTML 并自动无头渲染四视角截图 + 视觉模型点评 analysis 一并返回。"
        "只需按 analysis 改 1~2 个数值参数（如 leg_height/head_radius 或 roof_height/wheel_radius）再调一次即可迭代，切勿手写大量坐标！"
        "迭代时优先只改 blueprint 内的参数旋钮（蓝图已自带车轮轮毂/车灯/后视镜/尾翼/扩散器），不建议额外手写 parts 以免坐标方向混淆。生成的 html 自带「四视图检查 / 单视图交互」切换，可拖拽旋转。"
    )
    props = s.input_schema.setdefault("properties", {})
    desc_map = {
        "blueprint": "语义蓝图（首选）：四足动物 {'type':'quadruped','animal':'柴犬'/'猫'/'狗'/'兔子'/'狐狸'/'熊'}（旋钮 fur_color, head_radius, body_length, body_radius, leg_height, leg_radius, snout_length, snout_radius, ear_type, tail_style, eye_size）；汽车 {'type':'car','car_kind':'supercar'/'sedan'/'suv'}（旋钮 body_color, length, width, roof_height, wheel_radius, spoiler）。传 blueprint 时 parts 留空即可。",
        "name": "模型英文名（英文/拼音下划线），用于命名 html 文件，如 sports_car、robot_cat",
        "parts": "可选：额外自定义部件数组（传 blueprint 时留空 [] 即可；自由造型才手写）",
        "materials": "材质字典，如 {'paint':{'kind':'car_paint','color':[0.72,0.05,0.06]},'glass':{'kind':'glass','color':[0.12,0.15,0.2]},'rubber':{'kind':'rubber','color':[0.05,0.05,0.06]},'metal':{'kind':'metal','color':[0.8,0.82,0.86]}}",
        "studio": "背景灯光：auto（有车漆自动暗色产品棚）/ product / character / clean（浅底）",
        "check_focus": "视觉检查关注点，如 '像不像低趴超跑，轮子位置对不对'",
        "output_dir": "可选：生效根内输出子目录，默认落输出目录 web3d/",
        "wait_ms": "无头截图前渲染等待毫秒（默认 4500，Three.js 加载建议 4000~6000）",
        "auto_vision": "默认 True：自动调视觉模型看图并把真实点评 analysis 放在返回值里",
    }
    for k, desc in desc_map.items():
        if k in props:
            props[k]["description"] = desc
    return s

def compose_tool_specs(root: str | Path) -> list[Any]:
    """构建 Blender 与 Web3D 结构化建模工具 specs（agent.py 与路由预载共用）。"""
    from yoai.model_compose_blender import blender_compose_tool_spec
    return [blender_compose_tool_spec(root), web3d_compose_tool_spec(root)]
