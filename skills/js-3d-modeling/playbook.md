# Three.js / JS 3D 高质量建模手册（单文件 HTML + 视觉自检）

目标：写出让用户眼前一亮、能拖拽旋转交互的 Three.js 作品，而不是一堆默认材质方块圆柱叠罗汉。
配套完整可跑通模板（三只手实测渲染通过、大眼灵动、圆管尾巴、软阴影环境反射）：
`skill(action='resource', name='js-3d-modeling', path='three_loft_starter.html')`

## 1. 坐标系铁律（与 Blender 完全不同，搞反就全盘错位）
- **Three.js 是 Y 向上（+Y 头顶），角色正面朝 +Z（脸朝向 +Z）**；Blender 是 Z 向上、脸朝 -Y。不要把 Blender 的坐标习惯直接搬进 Three.js。
- **正面朝 +Z 时，五官越往外凸 z 值越大**（例如眼白 z=0.78、虹膜 z=0.835、瞳孔 z=0.925、高光 z=0.955）。写成 `z - 偏移` 会把瞳孔藏到眼球背面，渲出来变成白眼珠（实测踩过）！

## 2. 造型手法：拒绝基础几何堆砌
| 需求 | 推荐几何/方法 | 说明 |
|---|---|---|
| 圆润角色躯干/头部/腮部 | **自定义截面环放样 `buildLoftGeometry`**（模板内自带） | 对 y/rx/ry 做 Catmull-Rom 样条插值加密 60+ 环，再用 `computeVertexNormals()`，表面连续无棱角 |
| 尾巴/弯曲手臂/触手/管道 | `CatmullRomCurve3` + Frenet 标架圆管放样（模板 `buildCurveTube`） | 用 `curve.computeFrenetFrames` 的 normal/binormal 张成圆截面，**禁止拿水平环叠斜线**（会压扁） |
| 花瓶/杯子/瓶子/灯泡/棋子 | `THREE.LatheGeometry(points, 64)` | 2D 轮廓点绕 Y 轴车削，做轴对称曲面神器 |
| 带圆角的徽标/铭牌/挤出造型 | `THREE.ExtrudeGeometry(shape, { depth, bevelEnabled: true, bevelThickness, bevelSize, bevelSegments: 4, curveSegments: 24 })` | `THREE.Shape` 画 2D 轮廓 + 二次/三次贝塞尔曲线，挤出带倒角瞬间精致 |
| 圆角积木/软萌方块/家具 | `RoundedBoxGeometry`（`three/addons/geometries/RoundedBoxGeometry.js`） | 自带圆角倒角，别用裸 `BoxGeometry` |
| 管道弯曲管（也可用 Three 内置） | `THREE.TubeGeometry(curve, 64, radius, 24, false)` | 直接用 TubeGeometry 可以，但**别猜它内部顶点索引顺序做逐环缩放**（实测会变形），要逐环改形就用模板 `buildCurveTube` |

## 3. 法线与背面剔除（新手最常见「模型缺块/纸片」原因）
- 自建 `BufferGeometry` 写完三角形绕序后，**必须检查法线朝外**：
  取一个环上点 `p` 与该环中心 `c` 的径向向量 `(p - c)`，点积 `normal · (p - c)` 若 `< 0` 说明外表面朝向内，遍历 `index.array` 每三个一组交换第 1、3 个下标，再 `computeVertexNormals()`。
- 不检查的后果：WebGL 默认 `FrontSide` 把外表面剔除，从外面看见内表面内壁，模型像破纸片/空壳。
- `computeVertexNormals()` 要在修改完所有顶点坐标之后调用一次；同一物体首尾封口用小半径环平滑收口（顶端 3 环 rx 按 0.16 → 0.05 → 0.015 收），不要大环直接跳极点（会出尖刺折痕）。

## 4. 配色：顶点渐变代替硬切材质块
肚皮白毛、橘猫渐晕、袜口、尾尖奶油色，全部用 `applyVertexTint(geo, colorA, colorB, weightFn)`（模板内自带）写 `vertexColors` + `smoothMask`（smoothstep 公式 `t*t*(3-2t)`），材质设 `vertexColors: true`——渐变自然像毛绒手办；硬按面分配材质会出现锯齿方块边。

## 5. 质感与灯光配方（决定「像塑料玩具」还是「精致手办」的分水岭）
```js
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
// 免外部 HDRI 环境贴图（让材质有柔和棚拍反射，零网络图片依赖）：
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
```
- 角色皮肤/绒毛质感用 `THREE.MeshPhysicalMaterial`：`roughness: 0.6, sheen: 0.8, sheenRoughness: 0.55, sheenColor: 米白`（sheen 是织物/绒毛边缘光，手办软萌感的关键）。
- 陶瓷/搪胶质感：`roughness: 0.2, clearcoat: 0.8, clearcoatRoughness: 0.15`。
- 布光：HemisphereLight（0.6 左右补暗部不死黑）+ 主 DirectionalLight（`intensity 2.2`，开 `castShadow`，`shadow.mapSize 2048`，配紧的 `shadow.camera` 范围）+ 后方轮廓 RimLight 提亮边缘。
- 地台：`CylinderGeometry` 或圆角方块做展台，`receiveShadow = true` 接住软阴影，立刻有落地感不悬浮。
- 镜头：`PerspectiveCamera(32, ...)`（32° 小视角长焦，避免广角畸变拉变形）+ `OrbitControls` 设 `target` 在角色胸口高度、`enableDamping = true`。

## 6. 交付与强制视觉自检闭环
1. 单文件 HTML 放模板同款 importmap（`three@0.160.0` + `three/addons/` 指向 `https://cdn.jsdelivr.net/npm/three@0.160.0/...`），保存到工作区如 `cat_3d.html`（`file_create`）。
2. 脚本末尾**立即渲染第一帧**（`renderer.render(scene, camera);` 不要只放在 `requestAnimationFrame` 里等下一帧），并暴露 `window.__YOAI_READY__ = true`。
3. **写完必须自检**：调用
   ```
   preview_file(path='<html 绝对或相对路径>', question='3D 角色法线是否正常、五官有没有藏在球体后面、四肢是否被身体吞掉、尾巴有没有变形', wait_ms=6000)
   ```
   `preview_file` 会用本机浏览器无头渲染 WebGL 截图并交给视觉模型看真实画面，返回具体问题。**必须根据反馈改代码再复查至少 1 轮**（重点查：瞳孔是否在虹膜前面、前腿有没有露在肚皮外、尾巴是不是圆润圆管）。
4. 交付时告诉用户：文件路径 + 可以在回复卡片上直接点「预览」在界面里旋转查看，或点「浏览器打开」全屏交互。也可以主动用 `preview_file(path=..., open_for_user=True)` 帮用户打开。
