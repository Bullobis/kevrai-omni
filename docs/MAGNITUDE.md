# Magnitude × Kevrai：GPU / RAM / SSD 三层运行时

2026-12-13 起，Kevrai 增加对 [Magnitude](https://github.com/magnitudedev/magnitude)
的检测与容量规划。Magnitude 是独立的 Apache-2.0 项目，本仓库**不打包**它的
二进制、权重或内核。

## Magnitude 是什么（已核实）

- 开源推理引擎，Rust 实现，Apache-2.0；仓库 `magnitudedev/magnitude`。
- 把稀疏 MoE 的专家分成三层：最热的在 GPU VRAM，次热的在系统 RAM，其余在 NVMe SSD。
- 每个 token 只激活一小部分专家（比例取决于模型与量化）；引擎预测并预取下一批专家，从 SSD → RAM → VRAM。
- 硬门槛：VRAM 至少要放得下“一个 token 的激活专家”。放不下就是跑不了，SSD 不能替代这部分。
- SSD 只读权重，不写入，因此不会产生 flash 磨损；它不是操作系统的 swap。
- 提供 OpenAI 兼容 API：`http://127.0.0.1:10100/inference/v1/...`。
  本仓库的地址输入同时接受 `.../inference` 与 `.../inference/v1`，保存前会去掉末尾的 `/v1`。
- 厂商公布的数字（例如 249GB 模型在 RTX 5090 + 64GB RAM 上 31 tok/s）是厂商自测，
  不是本仓库的基准；本项目只做容量判断，不承诺 tokens/s。

## 和 MiniMax MFlashKV 的关系

两者解决的不是同一层：

| 层 | Magnitude | MiniMax MFlashKV / 本仓库 KV 快照 |
| --- | --- | --- |
| 模型权重 | 专家按热度分到 VRAM / RAM / SSD | 不负责 |
| KV cache | 由 Magnitude 运行时自己管理（含前缀缓存） | llama.cpp slot 快照落 SSD，恢复时跳过 prefill |
| 适用 | 超大稀疏 MoE，权重远大于显存 | 稠密模型 / 小模型的长上下文复用 |
| 组合方式 | 二选一，不能对同一个模型同时挂两套 KV 管理 | 二选一 |

所以“结合”不是把两个引擎硬塞进同一个进程，而是**同一套路由 + 同一套容量规划**：

- 稠密模型或权重能全部进 VRAM → `llamacpp`，继续用 KV SSD 快照；
- 稀疏 MoE、权重超过 VRAM、但激活专家放得下 → `magnitude`，KV 交给它自己管理；
- 激活专家都放不下 → `engine=none`，明确告诉用户这个量化跑不了。

这是一层**保守的建议**，不是自动加载器：它只对“权重全部进显存”的稠密模型给出
`llamacpp`，不评估 llama.cpp 的部分层 offload；也不替你切换模型或写入默认引擎。

## 本仓库的接入面

后端：

- `python/app/magnitude_runtime.py`
  - `status()`：检测 CLI（`shutil.which("magnitude")`）与 `127.0.0.1:10100` 服务；
  - `list_models()`：读 `/v1/models`；
  - `plan()`：调用 `tiered_runtime.plan_tiers()`；
  - 配置持久化到 `<data_root>/config/magnitude.json`。
- `python/app/tiered_runtime.py`：纯函数容量规划，输入模型总大小、激活权重、VRAM、
  RAM、SSD、KV，输出权重/KV 的分层与建议引擎。
- `python/app/engine_router.py`：`magnitude` 登记为 external 引擎，路由返回
  `runtime="external"`、`route=None`，不会假装应用内能拉起它。

API：

```text
GET  /api/magnitude/status
POST /api/magnitude/config
GET  /api/magnitude/models
POST /api/magnitude/plan
```

Electron / 渲染层：

- `electron/main.js` 的 `api:magnitude:*` IPC；
- `electron/preload.js` 与 `renderer/modules/api.js` 的 `magnitudeStatus/Config/Models/Plan`；
- 引擎页新增「Magnitude · 三层推理（GPU / RAM / SSD）」卡片：
  检测服务、设为外部运行时、容量分层估算。

## 怎么用

1. 按 Magnitude 官方文档安装桌面版或 CLI，启动服务（默认 `127.0.0.1:10100`）。
2. 打开 Kevrai → 引擎 → Magnitude 卡片 → 检测服务。
3. 点「设为外部运行时」，把现有 OpenAI 兼容连接指向
   `http://127.0.0.1:10100/inference`。
4. 在「容量分层估算」里填模型总大小、激活权重、VRAM、RAM、SSD、KV，
   看建议引擎与三层分配。

## 边界与风险

- **不自动安装**：Magnitude 是外部项目，安装、模型下载、驱动都由用户自己完成。
- **不预置权重**：本仓库不附带任何 Magnitude 模型文件。
- **不把 SSD 说成显存**：SSD 只是放不下的专家层，激活专家仍必须进 VRAM。
- **不承诺速度**：厂商基准与第三方实测差异很大；本项目的 planner 只算容量。
- **不能同时挂两套 KV**：Magnitude 运行时管理 KV 时，不要再让 `KvService` 操作
  llama.cpp slot；planner 的 `engine` 字段就是互斥开关。
- **社区 issue 仍存在**：Magnitude 0.3.x 有过 SSD 读取低于预期、显存压力下 expert bank
  增长等问题；接入前应以本机实测为准，不以宣传页为准。

## 验收

```bash
cd python
python -m pytest -q tests/test_magnitude_runtime.py tests/test_engine_router.py
python -m ruff check app/magnitude_runtime.py app/tiered_runtime.py
python -m mypy app/magnitude_runtime.py app/tiered_runtime.py --ignore-missing-imports
```

当前测试覆盖：稠密模型留在 llama.cpp、稀疏 MoE 超过显存走 Magnitude、激活专家放不下
返回 `none`、SSD 不足标记 `fits=false`、KV 未知不瞎估、Magnitude 离线是正常状态、
路由把 Magnitude 标为 external、地址末尾 `/v1` 自动归一。
