# hybrid-engine × Kevrai：把两层结合变成可测的一件事

2026-12-14 起，Kevrai 接入 [hybrid-engine](https://github.com/Bullobis/hybrid-engine)
（MIT，v0.2.0）作为**调度预览**，接在已有的 Magnitude 卡片之后。

## 它是什么（已核实）

- 纯 Python、只用标准库；`hybrid_engine/` 共 15 个模块、约 2.3k 行。
- 三层责任人分工：模型形态取 MiniMax（稀疏 MoE + MTP 草稿 + GQA）、权重驻留取
  Magnitude（BANK/HOST/FILE 三级 + 预取 + reuse 排名）、执行层取 MNN（低比特反量化
  融合 GEMV、KV 量化）。
- 它**不是**推理服务：没有 token loop、没有 GPU kernel、不含权重。它交付的是
  「这套调度在这台机器上成不成立」的判断：预取窗口、MTP 草稿长度、严格命中率、
  每 token 从 SSD 读多少字节。
- 自带 33 条不变量/行为测试（`python3 -m hybrid_engine.cli test`，本机实测全过）。
- v0.2.0 修正了口径：预取字节在 DMA 完成时刻才到账，命中率拆成严格/含迟到两列；
  因此**最优窗口从 W=K+1 变成 W=1**，MTP 从净负收益变成净正收益。

## 为什么不和 Magnitude 冲突

Magnitude 是外部服务（`127.0.0.1:10100`），负责真的跑模型；hybrid-engine 是策略
原型，负责算「该给它多少显存记录、预取多宽、MTP 开不开」。两者关系是：

| 层 | 谁做 | 产出 |
| --- | --- | --- |
| 容量 | `tiered_runtime.plan_tiers()` | 权重/KV 分到 VRAM/RAM/SSD 各多少，放不放得下 |
| 调度 | hybrid-engine 仿真 | 这套容量下 tok/s、严格命中率、每 token SSD 字节 |
| 推理 | llama.cpp 或 Magnitude | 真正出 token |

所以接入方式是「容量 → 调度 → 推理」三段式，而不是把三个引擎塞进一个进程。

## 本仓库的接入面

后端 `python/app/hybrid_runtime.py`：

- `status()`：找 checkout、找 `python3`、读版本（`hybrid_engine.__version__`）；
- `simulate()`：一次仿真，带磁盘缓存（同参数第二次点击是毫秒级）；
- `sweep()`：K × W 扫描，回答「MTP 扩窗在这里值不值」，格点上限 16；
- `derive_from_plan()`：把容量规划换算成仿真要的「每条专家记录多大、显存能放几条」；
- `recommend()`：容量 + 预览一次返回。

三条硬约束：

1. **不 import 第三方包进主进程**。走 `subprocess` + `python3 -c` 驱动脚本，checkout
   目录作为 `sys.path[0]`。这样冻结的 sidecar 不需要打包它，它崩了也不会拖垮应用。
2. **路径与参数都夹紧**。路径必须存在且含 `hybrid_engine/sim.py`；tokens ≤ 400、
   K ≤ 6、W ≤ 8、精度/接受率 ∈ [0,1]；扫描格点 ≤ 16。
3. **所有输出带 `simulated=true`**。卡片文案、接口、文档三处都写明「仿真值，不是真机」。

API：

```text
GET  /api/hybrid/status
POST /api/hybrid/config       # 记住 checkout 路径
POST /api/hybrid/simulate
POST /api/hybrid/sweep
POST /api/hybrid/recommend
```

Electron / 渲染层：`api:hybrid:*` 五个 IPC（simulate 180s、sweep 600s 超时，
因为本机单次仿真 6–10s、扫描 30–60s），`preload.js` 与 `api.js` 同名桥，
引擎页第三张卡片「hybrid-engine · 联合调度预览（仿真）」。

## 怎么用

1. `git clone https://github.com/Bullobis/hybrid-engine.git`（或用环境变量
   `KEVRAI_HYBRID_ENGINE` 指过去）。
2. 引擎页 → hybrid 卡片 → 填路径 → 「记住路径」。
3. 「运行仿真」看单点：tok/s、严格命中率、每 token SSD 字节。
4. 「扫 K×W」看 K=0..3、W=1 的四行结果与最优配置，以及 MTP 是否净正收益。
5. 「容量规划 → 预览」把第一组容量数字推导成记录数，再跑一次预览。

## 实测（本机，2026-12-14）

- `python3 -m hybrid_engine.cli test`：**33 passed**。
- 真机仿真（默认 8 MiB 记录、3.5 GB/s、40 tokens）：
  - K=0 / W=1 → `8.37 tok/s`，严格命中 `94.2%`，`0.75 GB/token`；
  - K=2 / W=1 → `10.73 tok/s`，严格命中 `89.1%`，`0.53 GB/token`；
  - 扫描判定 MTP 净收益 `×1.28`，`mtp_pays_off=true`。
- 「容量规划 → 预览」（138GB 总权重、4GB 激活、32GB 显存）：
  单条记录 `8.9 MiB`、显存可放 3565 条，预览 `31.78 tok/s`。
- 以上都来自本机 2 核、`/home/user` 文件系统；**不是真机 GPU/NVMe 实测**。

一个顺带发现（不改上游仓库，只记录）：

```bash
python3 -c "import cProfile,pstats; ..."   # 40 tokens / K=2
```

`ExpertDirectory.promote()` 每提升一条专家记录都会调 `_check()`，而 `_check()`
对 12k 条记录做一次并集 + 三次 `isdisjoint`；40 token 一轮里提升约 5.2k 次，
占 6.2s 总耗时的 **4.1s**。这在 v0.2.0 里不影响结论（数字不变），但意味着
「200 token 的完整扫描」会明显变慢。要真正提速，最小改法是让 `_check()` 只在
调试开关下运行，或改成批量提升后校验一次；这属于上游改动，本仓库没有代改。

## 边界与风险

- **仿真不是基准**：`compute_ms` 是 `active_params × 0.25B / vram_bw` 的参数化估算，
  `predict_accuracy` 是外生旋钮（1.0 只是上界）；绝对 tok/s 不可与厂商数字比。
- **需要本机 Python 3.10+**。冻结的 sidecar 不内置解释器；Windows 上如果没有
  `python3`，状态会显示「未检测到」并给出原因，而不是假装能用。
- **不自动克隆、不自动安装**：仓库路径由用户提供。
- **不代替推理**：这里得出的 W/K 只是建议，实际加载仍走 llama.cpp / Magnitude。
- **v0.2.0 结论仍待真机复核**：相图用单 seed，成立条件边界要在真实路由轨迹上验。
- 与 KV 快照的关系不变：Magnitude 管自己的 KV，llama.cpp 继续用 slot 快照，
  同一模型不同时挂两套。

## 验收

```bash
cd python
python -m pytest -q tests/test_hybrid_runtime.py        # 16 passed
python -m ruff check app/hybrid_runtime.py tests/test_hybrid_runtime.py
python -m mypy app/hybrid_runtime.py --ignore-missing-imports
cd .. && node --test renderer/__tests__/hybrid-card.test.js   # 4 passed
```
