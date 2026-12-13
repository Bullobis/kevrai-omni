# 统一世界画布（WorldStage）

2026-12-13 起，世界实验室不再有三套独立查看器。点云世界、可漫游世界、外部 Mesh
场景、开放街景共用同一个 `WorldStage`、同一个 `THREE.Scene`、同一个
`WebGLRenderer`、同一个 `PerspectiveCamera`，以及 DOM 上唯一的
`#ow-stage-canvas`。

## 为什么改

旧实现是三个运行时：

- `PointCloudViewer`：原生 WebGL，画到 `#ow-world-canvas`；
- `PanoViewer`：原生 WebGL 2D shader，画到 `#ow-street-canvas`；
- `WorldStage extends RigStage`：Three.js，画到 `#ow-rig-canvas`。

切子页时 `exitPlay()` / `exitRigPlay()` 会退出播放，三套相机、角色、碰撞、点云状态互不相通；
外部 Mesh 场景的 `groundHeightAt()` 固定返回 0，角色会站在地板下面或浮空。
这不是“世界模型”本身的问题，是集成层把三个世界拆成了三个。

## 现在怎么工作

- 唯一 canvas：`#ow-stage-canvas`，在 `#ow-host-world`、`#ow-host-rig`、`#ow-host-street`
  三个 host 之间移动；移动只做 `appendChild` + `resize()` + `render()`，不重建 WebGL 上下文。
- 唯一舞台：`WorldStage` 持有 `worldGroup`、`sceneGroup`、`cloud`、`panoMesh`、`flatMesh`、
  `avatarPoints`，用 `presentation` 控制可见性：

| presentation | 可见内容 | 用途 |
| --- | --- | --- |
| `world` | 程序化地形、天空、景物、角色 | 默认可漫游世界 |
| `cloud` | 点云 + 角色 | 照片生成的点云世界 |
| `scene` | 外部 GLB/OBJ 场景 + 角色 | 示例房间、用户导入场景 |
| `pano` | 全景球或平面照片 | 开放街景 |

- 地面高度：`groundHeightAt(x, z)` 在 `scene` 模式从 `(x, 80, z)` 向下做
  `Raycaster.intersectObjects(this._sceneMeshes)`，取最高命中点的 y；没有命中才回 0。
  程序化地形仍走 `terrainHeight()`。
- 全景：`loadPanorama(url)` 把等距柱状图贴到半径 240 的球体内壁；`loadFlatImage(url)`
  把普通照片贴到 `PlaneGeometry`，不做球面拉伸。相机固定在 `(0, 1.65, 0)`，按 yaw/pitch 看。
- 点云：单图 2.5D 深度数组走 `loadPoints(positions, colors)`；多图二进制 PLY 走
  `loadCloud(bytes)`；两者共用 `_installCloud()`，统一定位到 `(0, 0.06, -9)`。
- 文字捏人：`setPointAvatar()` 生成 `THREE.Points`，在 `tick()` 中跟随玩家位置与朝向。
- 自动旋转：`setAutoRotate(true)` 用 `requestAnimationFrame` 改 `player.yaw`，可随时停。

## 验收

- `renderer/__tests__/openworld-unified-stage.test.js`：HTML 只有一个 `#ow-stage-canvas`，
  三个 host 存在，旧 canvas id 全部删除；`openworld.js` 只 `new WorldStage` 一次。
- Electron 45.3.3 + Xvfb + SwiftShader 实机：世界 / 可漫游 / 外部场景 / 街景四页切换，
  canvas 始终只有一个（另有隐藏的深度预览 canvas），`presentation` 正确，
  示例房间 `groundHeightAt(0,0)=0.2817`，控制台 0 error。

## 已知边界

- 点云仍是 `THREE.Points`，没有 3DGS 的软边界与 LOD；大场景需要后续接 SparkJS 或自建 LOD。
- 全景是单球/单平面，没有 Panoramax 那种序列与地图联动。
- 外部 Mesh 的碰撞体仍是包围盒近似，不是精确三角网碰撞。
