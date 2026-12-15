# hybrid-engine × Kevrai：把两层结合变成可测的一件事

2026-12-14 起，Kevrai 接入 [hybrid-engine](https://github.com/Bullobis/hybrid-engine)
（MIT），接在已有的 Magnitude 卡片之后。**2026-12-15 该仓库发布 v1.0.0：从公式仿真变成真引擎**，
所以这一页现在讲两半：

| 半 | 目录 | 它是什么 | 本项目怎么用 |
| --- | --- | --- | --- |
| 真引擎 | `runtime/` | 真权重点盘、真 `pread`、int8 反量化、token 循环、投机回滚 | 「生成」「同机基准」按钮，**真出 token** |
| 策略仿真 | `hybrid_engine/` | 用公式代替硬件的调度仿真 | 「运行仿真」「扫 K×W」「容量→预览」 |

**两半的 tok/s 不可互相引用**：真引擎是 3 层 / 8 专家 / 2.6 M 参数的字符级模型，
仿真是 62 层 / 256 专家 / 230 B 的形态估算。前者回答「能不能跑、跑多快」，后者回答「这套调度成不成立」。

## 真引擎这一半（v1.0.0，2026-12-15 发布）

- `runtime/` 9 个模块：`format.py`（HBEM 容器，4096 对齐、头部在尾）、`quant.py`（块 64 非对称
  int8）、`store.py`（DEVICE arena / HOST / SSD 三级，`pread` + 层内合并）、`model.py`（RMSNorm /
  RoPE / 因果注意力 / top-k 路由 / SwiGLU，前向与反传手写）、`engine.py`（token 循环、投机验证、
  KV 回滚）、`train.py`（Adam + 余弦退火，训完直接导出 `.hbe`）、`cli.py`、`bench_runtime.py`、
  `tokenizer.py`（字符级）。
- 随仓库分发两个真训过的容器：`models/tiny_moe.hbe`（3.58 MB，3 层 / 8 专家 / 128 维 /
  词表 159 / 训过 2.66 M token）、`models/draft.hbe`（0.17 MB 草稿）。
- 需 numpy；**不需要 GPU、不需要 PyTorch**。「DEVICE 层」是 numpy arena，是 VRAM 的容量模型。
- 自带 9 条运行时测试，其中两条是硬约束：流式与常驻 logits 偏差 < 1e-4（实测 0.0）；
  贪心采样下投机与纯贪心逐字符相同。

本机实测（2 核云主机，2026-12-15）：

| 配置 | tok/s | 接受率 | SSD 读 |
| --- | --- | --- | --- |
| resident（全常驻） | ~1170 | — | 0 |
| stream | ~1230 | — | 2.10 MB / 14 次 pread |
| stream + spec2 | ~1130–1280 | 0.70 | 2.21 MB / 15 次 |
| stream + spec4 | ~795–863 | 0.35 | 2.65 MB / 18 次 |

三件事必须说清楚：

1. **这里 spec2 只有约 1.03×，spec4 反而 0.70×**。和仿真层的「MTP ×1.28」不矛盾：仿真里每轮
   读一整个窗口（62 层 × top-8），摊薄收益大；真引擎模型小、算力占主导，草稿的额外前向就不再白送。
2. **resident 与 stream 几乎相同**，因为默认 `dev_records=24` 恰好装得下全部 24 条专家记录
   （3 层 × 8 专家），没有发生驱逐。把 arena 调小才看得到代价：24 → 3 条时 1095 → 514 tok/s，
   而 SSD 字节数一直是 2.21 MB（合并读没变）——**慢在换入换出，不在读盘**。这正是仿真层
   建模的那件事，现在可以在真引擎上复现。
3. 2 核机器上噪声大（同一配置三次差 ±10%），所以卡片显示单次实测值，不做平滑。

## 仿真这一半（v0.2.0，未变）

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
POST /api/hybrid/simulate     # 仿真
POST /api/hybrid/sweep        # 仿真
POST /api/hybrid/recommend    # 仿真
POST /api/hybrid/models       # 真引擎：读容器头部
POST /api/hybrid/generate     # 真引擎：真出 token
POST /api/hybrid/bench        # 真引擎：resident / stream / spec 同机对比
```

Electron / 渲染层：`api:hybrid:*` 五个 IPC（simulate 180s、sweep 600s 超时，
因为本机单次仿真 6–10s、扫描 30–60s），`preload.js` 与 `api.js` 同名桥，
引擎页第三张卡片「hybrid-engine · 联合调度预览（仿真）」。

## 怎么用

1. `git clone https://github.com/Bullobis/hybrid-engine.git`（或用环境变量
   `KEVRAI_HYBRID_ENGINE` 指过去），`git checkout v1.0.0` 才有 `runtime/`。
2. 引擎页 → hybrid 卡片 → 填路径 → 「记住路径」。状态会分别显示仿真层版本与真引擎版本。
3. **真引擎**：选容器 → 填提示词 → 「生成」，看到真 token 与实测 tok/s / 接受率 / SSD 字节；
   「同机基准对比」跑 resident / stream / stream+spec 三档。
4. **仿真**：「运行仿真」看单点；「扫 K×W」看 K=0..3、W=1；「容量规划 → 预览」把容量数字
   推导成记录数再估算吞吐。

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
- **真引擎不是聊天模型**：2.6 M 参数、字符级词表 159、语料 2 MB，输出是代码片段风格。
  它证明的是「这套三级驻留 + 投机在真代码路径上能跑」，不是「能当助手」。
- **真引擎的 DEVICE 层是 RAM 里的固定 arena**，不是显存；没有 GPU kernel、没有 SIMD、
  单线程 numpy。绝对 tok/s 只能和它自己比。
- **仿真仍然不代替推理**：那边得出的 W/K 只是建议，实际加载仍走 llama.cpp / Magnitude。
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
