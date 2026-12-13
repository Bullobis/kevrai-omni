# Kevrai Omni v4.19.1

> 这是一次世界实验室集成层的重构版本，不是新的世界模型。它解决的是“三个查看器、三块画布、状态互不相通”的工程问题。

## 重点变化

### 1. 统一世界画布

点云世界、可漫游世界、外部 Mesh 场景、开放街景现在共用：

- 一个 `WorldStage`；
- 一个 `THREE.Scene` / `WebGLRenderer` / `PerspectiveCamera`；
- DOM 上唯一的 `#ow-stage-canvas`。

切换子页只是把同一块 canvas 在三个 host 之间移动，并切换 `presentation`
（`world` / `cloud` / `scene` / `pano`），不重建 WebGL 上下文，不再调用
`exitPlay()` / `exitRigPlay()` 把状态清掉。

旧的 `PointCloudViewer`（原生 WebGL，`#ow-world-canvas`）、`PanoViewer`
（原生 WebGL 2D shader，`#ow-street-canvas`）和独立 `#ow-rig-canvas` 已删除。

### 2. 外部 Mesh 的真实地面高度

`groundHeightAt(x, z)` 不再固定返回 0。`scene` 模式会从 `(x, 80, z)` 向下做
`Raycaster.intersectObjects(this._sceneMeshes)`，取最高命中点的 y；没有命中才回 0。
示例房间 `groundHeightAt(0, 0)` 实测为 `0.28169014084507044`，角色站在地板上。

### 3. 全景与平面照片

- `loadPanorama(url)`：等距柱状图贴到半径 240 的球体内壁，`BackSide`、`SRGBColorSpace`、
  关闭雾效与深度写入；
- `loadFlatImage(url)`：普通照片贴到按宽高比缩放的平面，不做球面拉伸；
- 相机固定在 `(0, 1.65, 0)`，按 yaw / pitch 看向球面或平面。

### 4. 点云与文字角色

- 单图 2.5D 深度数组走 `loadPoints(positions, colors)`；
- 多图二进制 PLY 走 `loadCloud(bytes)`；
- 两者共用 `_installCloud()`，统一定位、统一 `cloudTransform`；
- 文字捏人 `setPointAvatar()` 生成 `THREE.Points`，在 `tick()` 中跟随玩家位置和朝向；
- 自动旋转 `setAutoRotate()` 可随时停止。

### 5. 界面

- 子标签下方新增「同一块画布 · 同一套世界运行时」状态条，四个来源按钮：
  程序化地形 / 点云 / 外部场景 / 全景街景；右侧状态文案已本地化。
- 世界页初始空状态遮罩在 WebGL 可用时不再挡住程序化地形。
- `aria-label` 接入 i18n，英文界面不再出现未标记中文。

### 6. Magnitude：GPU / RAM / SSD 三层推理

新增对开源引擎 Magnitude 的检测与容量规划，不打包其二进制或权重：

- 引擎页新增 Magnitude 卡片，检测 `127.0.0.1:10100` 服务，可一键设为外部 OpenAI 兼容运行时；
- 新增 `POST /api/magnitude/plan`，按模型总大小、激活权重、VRAM、RAM、SSD、KV 计算
  权重与 KV 的分层，并给出 `llamacpp` / `magnitude` / `none` 的建议；
- 与现有 KV SSD 快照互斥：Magnitude 管自己的 KV，`llamacpp` 继续用 slot 快照；
- 激活专家放不进显存时明确返回不可行，不用 SSD 冒充显存；
- 地址同时接受 `.../inference` 与 `.../inference/v1`，保存前自动归一；
- 模型总大小或激活权重未填时返回不可行，不给出“放得下”的假结论。

详见 `docs/MAGNITUDE.md`。

## 兼容性

- 版本号：`package.json`、`package-lock.json`、`pyproject.toml`、`app/__init__.py`
  均为 4.19.1。
- 旧的世界实验室入口、子页 id、按钮文案键保留；删除的是内部 viewer 类和旧 canvas id。
- 不新增运行时依赖，不升级 Electron / Three.js。

## 验收

- Python：`2951 passed, 0 failed`。
- Renderer：`534 passed, 0 failed`。
- Electron 主进程测试：`23 passed`。
- JS 语法：83 个文件通过 `node --check`。
- `ruff check .`：通过；`mypy app/ --ignore-missing-imports`：99 个源文件无问题。
- Electron 45.3.3 + Xvfb + SwiftShader 实机：
  - 世界页：`presentation=world`，canvas parent `ow-host-world`，`emptyHidden=true`，控制台 0 error；
  - 可漫游页：canvas 移到 `ow-host-rig`；
  - 外部场景：`sceneMode=glb`，15 个网格，`groundHeightAt(0,0)=0.2817`；
  - 街景页：canvas 移到 `ow-host-street`，`presentation=pano`；
  - 注入 1600 点合成点云：`loadPoints` 返回 `{points:1600,size:14,height:14}`，`cloud.visible=true`；
  - 本地图片作为全景：返回 1380×900，`panoMesh.visible=true`；
  - 全程 `#pane-openworld canvas` 数量为 2（统一画布 + 隐藏的深度预览 canvas）；
  - Magnitude 页：离线时状态“未检测到”、在线时“已连接 / 发现 1 个模型”、
    分层估算返回 `engine=magnitude`，激活专家放不下时返回 `engine=none`，
    粘贴带 `/v1` 的地址仍能检测成功，控制台 0 error。

## 已知边界

- 点云仍是 `THREE.Points`，没有 3DGS 的软边界与 LOD；大场景需要后续接 SparkJS 或自建 LOD。
- 全景是单球/单平面，没有 Panoramax 的序列与地图联动。
- 外部 Mesh 碰撞体仍是包围盒近似，不是精确三角网碰撞。
- Magnitude 只做了服务探测与容量规划：本机未安装其 CLI、未下载真实权重，
  因此没有实测 tokens/s；在线状态用本地假 OpenAI 服务验证。
- Windows / macOS 安装包由 tag 触发的 GitHub Actions 构建；本机只实测 Linux。
