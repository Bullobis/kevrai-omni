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

### 7. hybrid-engine：三项目结合的调度预览（仿真）

接入开源策略原型 [hybrid-engine](https://github.com/Bullobis/hybrid-engine)（MIT, v0.2.0），
把 MiniMax 的模型形态、Magnitude 的权重三级驻留、MNN 的低比特执行层放进同一个仿真里，
回答「这套组合在这台机器上成不成立」：

- 引擎页新增第三张卡片「hybrid-engine · 联合调度预览（仿真）」，与 Magnitude 卡片并列；
- 新增 `GET /api/hybrid/status`、`POST /api/hybrid/config|simulate|sweep|recommend`；
- 一次仿真给出 tok/s、严格命中率、每 token 从 SSD 读多少字节、无复用上界；
- K×W 扫描（K=0..3、W=1，格点上限 16）回答 MTP 扩窗在这里是否净正收益；
- 「容量规划 → 预览」把 Magnitude 的分层结果换算成「单条专家记录多大、显存能放几条」再仿真；
- 该引擎不含权重、不含 GPU kernel，**不产 token**；卡片、接口、文档三处都标注仿真值；
- 通过子进程调用、不把它的包 import 进主进程；冻结 sidecar 不打包它，路径由用户提供。

本机实测（40 tokens、K=2、W=1）：10.73 tok/s、严格命中 89.1%、0.53 GB/token；
K=0 对照 8.37 tok/s，MTP 净收益 ×1.28。以上为仿真，不是真机 tok/s。

**2026-12-15 补：该仓库发布 v1.0.0，从仿真变成真引擎。** 卡片因此分为两半，同一张卡、两个标签：

- 真引擎（`runtime/`）：`POST /api/hybrid/models|generate|bench`，真权重、真 `pread`、int8 反量化、
  token 循环与投机回滚；选容器、填提示词即可真出 token，也可一键跑 resident / stream / stream+spec 同机对比；
- 仿真（`hybrid_engine/`）：原有五个接口不变，仍标注 `simulated=true`；
- 两个 tok/s 不互相引用：真引擎 3 层 / 8 专家 / 2.6 M 参数，仿真是 62 层 / 230 B 的形态估算；
- 模型名只接受 `models/` 下的裸文件名，路径式输入直接拒绝（不做 `basename` 静默纠正）。

本机实测（2 核）：stream 约 1230 tok/s，spec2 约 1.03×、spec4 0.70×；arena 从 24 条降到 3 条时
1095 → 514 tok/s，而 SSD 字节恒为 2.21 MB——真引擎复现了仿真层「容量换速度、读盘不是瓶颈」的判断。

**2026-12-16 补：v1.1.0 接入真模型 Qwen2.5-0.5B-Instruct 与 OpenAI 兼容服务。**

- 新接口 `POST /api/hybrid/chat`：走 `runtime/qwen.py` 的手写 numpy 前向（无 transformers），ChatML 提示词，
  上限 96 token / 300 s 超时，返回真模型回答与实测 tok/s、prefill 秒数、每 token 读盘字节；
- 卡片按容器类型切换控件：带 `.tokenizer.json` 的 Qwen 容器显示「问题 / 回答 token 上限 / 驻留层数 dev_layers」
  与「对话（Qwen）」按钮；`tiny_moe.hbe` 仍是原来的字符级生成与同机基准（`bench` 对聊天容器明确拒绝）；
- 卡片底部新增 OpenAI 兼容服务区：填 `runtime.serve` 的地址（如 `http://127.0.0.1:8080/v1`）→「检测服务」→
  「设为外部运行时」（复用 `vllmModels` / `vllmConfig`，与 Magnitude 卡片同一约定）；
- `list_models()` 同时认 `.tok.json` 与 `.tokenizer.json`，`status()` 新增 `release`（取 `CHANGELOG-v*.md`，
  因为上游 v1.1.0 没 bump `runtime/__version__`）、`features`、`chat_models`；Qwen2 形状的参数估算 494.0 M；
- 本机实测（2 核 4 GB，`/home/user/hbe_work/repo` 的 720 MB `qwen05b.hbe`）：`1+1等于几？只回答数字。` → `2`，
  load 3.4 s、prefill 5.6–36 s、生成 2.07 tok/s；上游实测全驻留 0.99–1.20 tok/s；
- Qwen 容器 720 MB 不进上游 git，需 `python3 -m runtime.convert_qwen --src <hf> --out models/qwen05b --block 32` 本地生成。

详见 `docs/HYBRID_ENGINE.md`。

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
- hybrid-engine 的仿真层只有 CPU 公式：`compute_ms` 是参数化估算，预测精度是外生旋钮，
  因此仿真 tok/s 只能横向比较配置，不能与厂商数字对比；需要本机 Python 3.10+。
- 真引擎是 2.6 M 参数、字符级词表 159 的原型，输出为代码片段风格；DEVICE 层是 RAM 中的固定
  arena（VRAM 的容量模型），无 GPU kernel / SIMD，绝对 tok/s 只能与它自己比。
- Windows / macOS 安装包由 tag 触发的 GitHub Actions 构建；本机只实测 Linux。
