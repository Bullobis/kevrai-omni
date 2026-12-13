# 骨骼角色与 3D 世界管线

这一页说明「世界实验室 → 骨骼角色」到底做了什么，以及它和 HY-World 2.0、
Hunyuan3D、UniRig、HY-Motion 的边界。原则只有一条：**没跑通的不写成跑通**。

## 已经能跑的部分（不依赖显卡）

- 载入带骨骼的 `.glb` / `.fbx`；
- `SkinnedMesh` + `AnimationMixer`，按速度切换 `Idle / Walk / Run`；
- 第三人称跟随相机，`WASD` / 方向键移动，`Shift` 快跑，鼠标拖动看向，滚轮拉近，双击复位；
- 位置 clamp 在场地边界内，脚底贴地，模型按移动方向转身；
- 文字描述按部位重新上色（发色 / 上衣 / 裤子 / 肤色 / 鞋），只改颜色，不重拓扑；
- 内置示例 `assets/models/sample-rigged-mannequin.glb`：20 根骨骼、480 顶点、
  三段各 1 秒以内的动作，由 `scripts/gen_rigged_glb.mjs` 确定性生成，用于验收渲染链路。

这部分在无 NVIDIA 显卡的机器上也能用，测试走 SwiftShader。

## 需要独立显卡的部分

| 阶段 | 开源项目 | 作用 | 显存门槛 |
| --- | --- | --- | --- |
| 世界 | [HY-World 2.0](https://github.com/Tencent-Hunyuan/HY-World-2.0) | 文本 / 单图 / 多视图 / 视频 → 3DGS 或 Mesh 世界 | 官方推荐 40GB 级 |
| 人物 | [Hunyuan3D](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1) | 单图 / 文本 → 人物 Mesh | 6GB 级 |
| 绑骨 | [UniRig](https://github.com/VAST-AI-Research/UniRig) | Mesh → 骨架 + 蒙皮权重 → 带骨骼 FBX/GLB（MIT） | 8GB 级 |
| 动作 | [HY-Motion 1.0](https://github.com/Tencent-Hunyuan/HY-Motion-1.0) | 文本 → 人体骨骼动作 | 7GB 级 + 文本编码器 |

顺序不能反：世界是 3DGS/Mesh 场景，人物是单独 Mesh；人物先有干净拓扑，再绑骨，
再上动作，最后把 GLB 交给本页渲染。把人物直接塞进场景生成管线，拓扑和绑定都会更难收拾。

## 环境探测

Sidecar 提供 `GET /api/openworld/pipeline/status`，逐个阶段返回：

- `installed`：仓库目录存在且非空；
- `weights`：已知权重文件 / 目录存在（不扫全盘猜）；
- `gpu_ok`：检测到 NVIDIA GPU 且显存达到该阶段门槛；
- `ready`：以上三项同时成立才是 `true`。

任何一项缺失都显示“未安装 / 已装代码缺权重或显存”，不会用目录存在冒充可用。

## 本地验收

```bash
# 生成示例骨骼 GLB
node scripts/gen_rigged_glb.mjs

# 逻辑单测
node --test renderer/__tests__/openworld-rig.test.js

# 后端探测单测
python -m pytest python/tests/test_world_pipeline.py -q
```

## 统一运行时

2026-12-13 起，点云世界、可漫游世界、外部 Mesh 场景、开放街景已经合并到同一个
`WorldStage` 和同一个 `#ow-stage-canvas`。旧的 `PointCloudViewer` / `PanoViewer` /
独立 `#ow-rig-canvas` 已删除。presentation 切换、地面射线检测、全景球/平面照片和
点阵角色的实现见 [WORLD_STAGE.md](WORLD_STAGE.md)。
