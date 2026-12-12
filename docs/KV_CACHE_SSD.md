# KV 缓存 SSD 分层（MFlashKV 思路的桌面实现）

> 这份文档说明两件事：MiniMax 开源的 MFlashKV 到底是什么、为什么不能直接编译进桌面应用；以及 Kevrai Omni 实际落地了它的哪一部分、怎么用、实测到什么程度。

## 1. MFlashKV 是什么

2026-12-05，MiniMax 创建了 GitHub 仓库 [`MiniMax-AI/MFlashKV`](https://github.com/MiniMax-AI/MFlashKV)（MIT，C++），12-07 正式宣布开源。它解决的不是“把模型权重放硬盘”，而是**长上下文推理时 KV Cache 占用显存过多**的问题：把 KV Cache 从 HBM 卸载到 NVMe SSD，让 1M 级上下文不必全部驻留显存。

它靠三件事同时成立：

1. **MSA2 稀疏注意力**：历史 token 按 16 token 分块，每层主注意力只选 128 块（约 2000 token）参与计算，绝大多数 KV 成为可以外置的“冷数据”。
2. **提前两层预取**：算第 N 层时，用当前 hidden state 预测第 N+2 层要用的 KV 块，并异步发起 SSD 读；两层计算窗口约 600–1140 µs，足以覆盖单块 4 KiB 读取延迟（本地中位 32.3 µs，RoCE 远程 65.6 µs）。
3. **加速器直连 NVMe**：自定义内核模块 `mflashkv_target.ko` 独占 NVMe 控制器，GPU warp 通过 DOCA GPUNetIO / GPUDirect RDMA 直接驱动队列（Hopper 及更新），或昇腾 950 AIV 走 UDMA。

官方论文/博客给出的自测数据（**MiniMax 自测，本项目未独立复现**）：768 并发下 SSD 方案 38,500 tok/s，与全 HBM 的 38,800 tok/s 基本持平；1152 并发时全 HBM 因显存不足跌到 2,100 tok/s，SSD 方案 47,600 tok/s；25 ms 延迟上限下最高 53,800 tok/s（+39%）；存储单价 HBM 约 $220/GB、SSD 约 $1.25/GB。

### 为什么不能直接移植

| 硬约束 | 桌面端现实 |
| --- | --- |
| Linux x86-64 + Hopper 及更新 GPU + CUDA 12.2+ | 消费级 Windows / macOS 没有 Hopper |
| DOCA 3.4 + RoCEv2 网卡（远程模式） | 普通台式机没有 |
| `mflashkv_target.ko` 内核模块，独占 NVMe 控制器 | Windows/macOS 无法加载 Linux 内核模块 |
| 按 4 KiB 裸块写盘（示例会覆盖分区表） | 对用户数据盘不可接受 |
| 模型必须按 MSA2 专门训练 | 公开权重不是这样训练的；未训练直接替换，RULER-32K 多键检索从 81.8% 掉到 32.8%（仅前瞻不训练为 70.2%） |

公开代码只包含读写引擎，不含“选哪些块”的逻辑、服务框架集成和模型本体。所以“把原版编译进来”这条路在桌面端走不通。

## 2. 我们实现了什么

保留 MFlashKV 的**分层 + 预取 + 用容量换成本**，换成桌面端能落地的载体：llama.cpp 官方提供的 slot 保存 / 恢复接口。

```
请求 ──► llama-server (slot 0)
              │  冷启动：完整 prefill
              │  命中：restore 快照，只算新 token
              ▼
       <userData>/kv-cache/*.bin     ← SSD 层
              │  4 KiB 块计量、LRU 淘汰
              ▼
       index.json（会话、模型指纹、token 数、命中率）
```

对应关系：

| MFlashKV | 本项目 |
| --- | --- |
| KV 块从 HBM 卸载到 NVMe | slot 快照从内存落到 SSD 文件 |
| 两层提前预取 | 模型启动（或调用 kvAttach）时先 restore，再发请求 |
| 4 KiB 块寻址 | 容量按 4 KiB 向上取整计量（不做裸块读写） |
| 块选择（MSA2） | 不实现；用整段会话快照，靠前缀匹配复用 |
| 加速器直连 NVMe | 不实现；走操作系统文件系统 |
| 专用训练模型 | 不需要；任何 GGUF 都能用 |

### 官方源码核对（2026-12-12）

- 官方仓库 `https://github.com/MiniMax-AI/MFlashKV.git` 已克隆到项目根目录的 `references/MFlashKV`（仓库外的参考目录，不进入 Kevrai 提交），HEAD `bb41d635687cb3e2e5ae3ab09d13bcba4e5e1ae8`（2026-12-10），MIT。
- 读 `README.md`、`DESIGN.md`、`API_IOLINK.md` 后确认：官方开源的是 **4 KiB NVMe 块 I/O 引擎**，不是 llama.cpp 插件，也不是完整的“自动把任意模型 KV 放 SSD”的方案。它要求 Hopper+ CUDA 12.2+ / Ascend 950 AIV、目标机内核模块 `mflashkv_target.ko`、独占 NVMe 控制器并解绑原生驱动，写入示例还会裸写块；模型侧还需要按 MSA2 训练/继续训练，才能把稀疏选择做准。
- 本机尝试构建：`make cuda` 因没有 `/usr/local/cuda/bin/nvcc` 失败；`make target TRANSPORT=local` 因没有内核构建树 `/lib/modules/$(uname -r)/build` 失败；`make -C src/ascend check-deps` 因缺 `SHMEM_SRC` 失败。**官方源码已下载并核对，但这台云主机没有 Hopper GPU、CUDA 工具链和内核头文件，无法在这里编译或运行。**
- 因此 Kevrai Omni 落地的是桌面可用的子集：用 llama.cpp 自带的 slot save/restore 做整段会话快照，不碰裸盘、不加载内核模块；不是 MFlashKV 的移植，也不宣称达到官方论文的 HBM 级吞吐。

### 代码位置

- `electron/kv_cache.js`：纯 Node 的缓存仓库（索引、4 KiB 计量、LRU、完整性检查）+ llama-server `/slots` 客户端 + 服务层。无 Electron 依赖，可直接单测。
- `electron/main.js`：KV 开启时 `llmStart` 注入 `--slot-save-path`、`-np 1`、可配置 `-c`，可选 `-ctk/-ctv`；启动后自动 restore，停止 / 退出前自动 save。KV 关闭时不注入 slot 路径，也不强制单槽。量化 KV 被旧版引擎拒绝时自动退回 f16。
- `electron/preload.js`、`renderer/modules/api.js`：`kvConfigGet / kvConfigSet / kvStats / kvClear / kvSave / kvAttach`。
- `renderer/index.html`、`renderer/modules/settings.js`：设置 → 通用 → “本地推理 · KV 缓存（SSD）”。
- `electron/__tests__/kv_cache.test.js`：23 个单测（含假 llama-server 的保存 / 恢复 / 淘汰 / 损坏或异版本索引隔离 / 空槽不覆盖旧快照 / 保存失败清理临时文件 / 索引写失败回滚 / 淘汰写失败保留新快照 / 清空时连同 live slot 一起擦除 / cacheType+ctx+引擎版本 变体隔离 / 会话 id 碰撞隔离 / 孤儿快照清理 / 保存请求可中止）。
- `scripts/kv-cache-bench.js`：真机基准，起两次真实 llama-server，比较冷启动与恢复后的预填充耗时。

### 安全边界

- 只读写 `<userData>/kv-cache/` 下的文件，不碰裸设备、不改分区表。
- 文件名经过白名单字符清洗；索引里的文件名再做 `basename` 校验，防止被篡改的索引做目录穿越。清洗后会改变原值的会话 id 追加原始值哈希，避免 `a/b` 与 `a_b` 撞进同一份快照。
- 启动时清理索引未引用的 `*.bin` 孤儿快照（崩溃或保存中途退出留下的），避免它们绕过预算长期占盘。
- 切换会话时先保存当前 slot，再恢复目标会话；目标会话没有快照就擦空 live slot，避免把上一个会话的上下文写成新会话的快照。
- 保存超时会同时中止底层 HTTP 请求，不再出现“界面已报超时、后台还在写”的半截文件。
- 快照与模型指纹（路径 + 大小 + mtime）以及运行时变体（KV 类型 + 上下文长度 + llama.cpp 引擎版本）绑定；换模型、重新量化、切 f16/q8_0、改上下文长度或升级引擎都不会误用旧缓存，旧变体快照仍在预算内，切回可复用。
- 磁盘预算 0 表示关闭磁盘缓存；超出预算按最近使用时间淘汰。

## 3. 实测

环境：Linux x86-64 云主机，CPU 推理（`-t 4`），llama.cpp `1.1.0-dev (build 12858)`，模型 Qwen2.5-0.5B-Instruct Q4_K_M，`ctx=4096`，提示词 2251 token，`n_predict=1`。

| KV 类型 | 冷启动预填充 | 恢复快照后 | 复用 token | 快照体积 | restore 耗时 |
| --- | --- | --- | --- | --- | --- |
| f16 | 15,400 ms | 53 ms | 2250 | 27.7 MB | 5.3 ms |
| q8_0 | 26,001 ms | 49 ms | 2250 | 14.7 MB | 4.5 ms |

说明：

- 这是单次真机测量，不是受控基准；冷启动两行差异来自共享 CPU 的负载波动，不能归因于 KV 量化。
- 恢复后 `prompt_n=1`、`cache_n=2250`，说明服务端确实跳过了 2250 个 token 的预填充，而不是“看起来快了”。
- 收益体现在**首 token 之前的预填充**；逐 token 生成速度不变。上下文越长、模型越大，节省的绝对时间越多。
- 复现：`node scripts/kv-cache-bench.js --model <model.gguf> [--kv-type q8_0]`。

### Electron UI 实机走查（2026-12-12）

环境：Electron `45.3.3`、Xvfb、同一台云主机；模型 `Qwen3-0.6B-Q4_K_M`，`ctx=4096`，CPU 推理，`f16`。走的是真实设置页和 preload IPC，不是单独调用模块。

| 场景 | 结果 |
| --- | --- |
| 3601 token 会话 | 冷 prefill 31,245 ms；停止保存 394 MB；重启 restore 3,163 ms；同 prompt 热请求 130 ms，`cache_n=3600`，约 239× |
| 1441 token 会话 | 冷 prefill 8,352 ms；停止保存 165 MB；重启 restore 703 ms；同 prompt 热请求 81 ms，`cache_n=1440` |
| 设置页开关 / 预算 / 类型 | 修改后 `kv-config-get` 立即反映；预算 1 GB 生效 |
| 模型运行中点“清空缓存” | 磁盘快照删除，live slot 同时 `erase`；随后停止没有再写回，`entries=0` |
| 启动 150 ms 后点停止 | 返回 `cancelling:true`，启动 promise 以“模型启动已取消”结束；`ps` 无 llama-server 残留 |
| f16 → q8_0 → f16 切换 | q8_0 启动不复用 f16 快照（`restored=false`），f16 快照保留；切回 f16 后 restore 155 ms、tokens=301 |
| 引擎版本纳入变体 | `llmStart` 返回 `engine_version=1.1.0-dev (build 12858, commit bf062c601)`；361 token 快照重启后 restore 196 ms、tokens=361 |
| 运行中切换会话 | `default` → `sess2`：先保存 default，再擦空 slot；sess2 写入后成为独立条目；切回 default restore 149 ms、tokens=301 |
| 直接关闭窗口 | 退出前保存 541 token 快照（60 MB），旧 165 MB 快照被删除，Electron 与 llama-server 都正常退出 |

结论：保存、恢复、清空、退出保存、启动取消都在真实 Electron 进程里验证过；界面统计里的 `entries / bytes / hitRate` 与磁盘文件一致。恢复耗时随快照体积增长（394 MB 约 3.2 s，60 MB 约 0.7 s），这是 SSD 读带宽和 llama.cpp 反序列化的真实成本，不是“零成本”。

## 4. 使用

设置 → 通用 → **本地推理 · KV 缓存（SSD）**：

- 启用会话 KV 缓存：关闭后不再写盘，也不在启动时恢复。
- KV 量化：`f16` 兼容性最好；`q8_0` 约省一半 KV 显存与快照体积；`q4_0` 更省但精度略降。引擎不支持量化 KV 时会自动退回 f16 并在日志里记录。
- SSD 预算：所有会话快照的总上限，超出按 LRU 淘汰。
- 上下文长度：传给 llama-server 的 `-c`。小于实际对话长度会截断，大于模型训练窗口没有意义。
- 清空缓存：删除全部快照与统计；如果模型正在运行，同时擦除 live slot，避免停止时又把旧上下文写回磁盘。

启动 GGUF 模型时，若命中快照，界面会提示 “已从 SSD 恢复会话缓存（x ms），跳过重复预填充”。

## 5. 限制与后续

当前版本只覆盖 **llama.cpp GGUF** 路径。Transformers / MNN 推理链路没有等价的官方 KV 快照接口，需要自己在 `past_key_values` 层做序列化，尚未实施。

后续可以做的（按价值排序）：

1. **多 slot 热缓存**：把最近 N 个会话的快照同时 restore 到不同 slot，切换会话零等待（需要更大的内存预算）。
2. **分块快照**：按对话轮次增量保存，避免每次全量写盘。
3. **命中率与耗时上报**：把 `restore_ms`、`cache_n` 汇总到设置页，便于判断预算是否合理。
4. **Transformers 前缀缓存**：在 `TextBrainManager` 内复用 `past_key_values`，先把热缓存放内存，再考虑落盘。

这些都不改变一个事实：本项目实现的是 MFlashKV 的工程思路，不是它的加速器直连内核。两者不在一个层面上，文档里不会把前者说成后者。
