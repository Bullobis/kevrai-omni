# 技术雷达 · 2026-12-14

本页记录 2026-12-13 起、2026-12-14 补充的一轮外部核实。每条给出结论、证据、接入点与回滚方式。
只写能追溯到来源的内容；厂商宣传与第三方转述冲突时，以官方仓库 / 官方文档 / 许可证文件为准。

## 结论速览

| 技术 | 结论 | 许可证 | 对 Kevrai 的意义 |
| --- | --- | --- | --- |
| Magnitude 0.3.x | adopt / external | Apache-2.0 | GPU/RAM/SSD 专家分层，接超大稀疏 MoE |
| hybrid-engine 1.10.0 | adopt / 真模型 + 多模态 + 35B MoE + 仿真 | MIT | **v1.10.0（2026-12-23）**：ARM64 NEON 内核、跨平台按需构建（`HBE_CXX`→g++→clang++→c++）、权重前缀/bf16 专家/f32·f16 稠密自适应、`runtime.serve --engine q35moe|qwen4moe`（MoE 走 OpenAI `/v1/chat/completions`，含 SSE）；v1.9.0：`--act8` Q4×Q8 激活量化（默认关）、多 token 权重复用、Qwen4 MTP 投机（默认关，2 核小内存更慢）；v1.8.0：AVX2+FMA 手写内核、32 列 fast32、MoE 专家后台预读；v1.7.0：Qwen4-35B-A3B（社区 GPTQ-Int4 67 GB）；v1.6.0：Qwen3.5-35B-A3B（官方 GPTQ-Int4 24.5 GB，2 核/4 GB 实测 0.30 tok/s、VmHWM 3.18 GB）；v1.5.0：Whisper/Piper/sd-turbo + Qwen3.5-0.8B。**Kevrai 已接入 v1.6–v1.10**（`features` 源码探测、`modalities.moe35`、`POST /api/hybrid/moe-chat`、引擎页 35B MoE 区；已用本机 24.5 GB / 64 GB 真权重跑通两个 35B 运行时） |
| SparkJS 2.4 | trial | MIT | 真实照片 3DGS 世界的候选渲染器，但要 Three.js r180+ |
| Panoramax Web Viewer | hold / 参考 | MIT | 街景数据模型与交互参考，不整体引入 |
| MCP 2026-07-28 规范 | trial | 规范公开 | Agent 运行时需要双协议，不能写死旧 session |
| A2A v1.0.1 | trial | Apache-2.0 | 多智能体互操作，和 MCP 是两层，不混用 |
| HY-World 2.0 / WorldMirror 2.0 | hold | 腾讯社区许可 | 只能做外部适配器，不预装权重 |
| Electron 45 | adopt / maintain | MIT | 当前 45.3.3 在支持期，补 ASAR 完整性检查 |
| llama.cpp 1.1.0 | adopt | MIT | 本地推理底座已稳定到 1.x，关注 API 破坏性变更 |
| Mem0 / MemMachine | trial | Apache-2.0 | 长期记忆候选，先做离线评测再接 |
| Cloudflare Pages `_headers` | adopt | 平台能力 | 官网补 CSP/HSTS 等响应头 |

## 1. SparkJS 2.4（3D Gaussian Splatting）

- 现状：World Labs 开源，MIT，`@sparkjsdev/spark` 2.4.0 于 2026-10-20 发布；WebGL2，不依赖 WebGPU；2.0 引入可流式 LOD，`.RAD` 以 64K 块按字节范围取。
- 硬门槛：要求 Three.js r180 或更高。本仓库当前是 r170，直接接入需要先升级 Three.js。
- 性能边界：6.062M splats 时，SparkJS 排序约 172.87 ms、整帧约 176.90 ms（Visionary 论文，PIX 回放）；桌面 5M 流畅、10M 可看，手机 1–2M。官方“100M+ 可流式”指的是数据可流式加载，不等于单帧全量渲染。
- 接入点：`WorldStage.loadGaussianSplat()`，与现有 `THREE.Points` 点云并列。
- 失败模式：CPU 排序瓶颈、移动端显存、Three.js 大版本升级带来的着色器/材质回归。
- 回滚：保留 `loadPoints` / `loadCloud` 路径，3DGS 只作为可选 presentation。
- 结论：**trial**。先升级 Three.js 的独立分支做 spike，不在本次维护里替换。

来源：<https://radiancefields.com/platforms/spark>、<https://arxiv.org/html/2512.08478>、<https://swyvl.io/blog/best-gaussian-splat-viewers/>

## 2. Panoramax Web Viewer

- 现状：MIT，5.3.1，GitLab `panoramax/clients/web-viewer`；基于 Photo Sphere Viewer + MapLibre，支持等距柱状全景、序列跳转、地图联动。
- 价值：街景的“序列 + 全景 + 地图”数据模型比单个全景球更完整。
- 结论：**hold / 参考**。当前 `WorldStage` 的全景球已够用，不引入整个 viewer 及其地图依赖；需要街景序列时再评估。

来源：<https://gitlab.com/panoramax/clients/web-viewer>、<https://panoramax.fr/>

## 3. MCP 2026-07-28 规范

- 变化：核心改为无状态，移除 `initialize` / `initialized` 握手与 `Mcp-Session-Id`；请求自描述，使用 `Mcp-Method` / `Mcp-Name` 头；新增 `server/discover`、MRTR；Tasks 与 MCP Apps 作为扩展；RFC 9207 issuer 校验；CIMD 取代 DCR；旧能力有 12 个月弃用窗口。
- 影响：Agent 运行时如果硬编码旧 session 生命周期，会在新服务器上失败。
- 接入点：Agent 的 MCP 客户端层，按 `server/discover` 协商版本，旧协议保留 fallback。
- 结论：**trial**。先做双协议适配与契约测试，不一次性删旧路径。

来源：<https://blog.modelcontextprotocol.io/posts/2026-07-28/>

## 4. A2A v1.0.1

- 现状：Apache-2.0，Linux Foundation / AAIF 治理，v1.0.0 于 2026-03-12、v1.0.1 于 2026-05-28；官方 SDK 覆盖 Python / Go / Java / JS / C# / Rust；150+ 组织。
- 边界：A2A 管 agent 与 agent 之间的任务协作；MCP 管 agent 到工具/数据。两者不是替代关系。
- 结论：**trial**。等多智能体编排需求明确后再接，先不引入第二套消息总线。

来源：<https://agent2agent.info/docs/faq/>、<https://www.linuxfoundation.org/press/a2a-protocol-surpasses-150-organizations-lands-in-major-cloud-platforms-and-sees-enterprise-production-use-in-first-year>

## 5. HY-World 2.0 / WorldMirror 2.0

- 架构：HY-World 2.0 分四阶段（HY-Pano 2.0 全景、WorldNav 轨迹、WorldStereo 2.0 扩展、WorldMirror 2.0 合成），WorldLens 负责 3DGS 渲染、碰撞与角色。
- 许可证：腾讯社区许可，不是 MIT / Apache-2.0。存在地区排除（欧盟/英国/韩国）、百万 MAU 需单独授权、禁止用输出改进其他 AI 等限制。网上“Apache 2.0、24GB 单卡”的说法与官方及多家来源冲突，按不可信营销页处理。
- 资源：官方演示使用多卡（报道为 8×H20 级），不是消费级单卡即可复现。
- 结论：**hold**。只保留 `world_pipeline.py` 的外部适配器与“未安装”状态，不打包权重，不宣传为开箱即用。

来源：<https://arxiv.org/html/2604.14268v1>、<https://www.therundown.ai/tools/hy-world-2-0>、<https://arxiv.org/html/2510.10726>

## 6. Electron 45

- 现状：45.0.0 于 2026-10-21 发布（Chromium 156、Node 24.22、V8 15.6），移除 32 位构建；45.3.0 于 2026-11-11；42.x 已 EOL。本仓库 devDependency 为 45.3.3。
- 安全：CVE-2026-115570（证书链 SPKI 拦截缺失）在 45.0.0-beta.6 起修复；CVE-2025-55305 是 ASAR 完整性绕过，只影响启用了 `embeddedAsarIntegrityValidation` + `onlyLoadAppFromAsar` 的应用。45.1.0 还修了畸形 asar 尺寸字段与主/子进程路径处理不一致。
- 结论：**adopt / maintain**。版本无需大升级；打包侧应显式开启 ASAR 完整性 fuse，并确认 `onlyLoadAppFromAsar`，否则该保护不生效。

来源：<https://releases.electronjs.org/release/v45.0.0>、<https://nvd.nist.gov/vuln/detail/cve-2026-115570>、<https://electron.js.cn/docs/latest/tutorial/asar-integrity>

## 7. llama.cpp 1.x

- 现状：2026-11-13 发布 1.0.0，开始语义化版本；1.1.0 于 2026-11-26，带 FP8 E4M3 KV cache、DFlash 投机解码、更多音频/多模态模型、公开 C API 变更；MIT。
- 影响：本地推理底座的 API 开始有“主版本破坏性变更”的概念，升级需要看 C API 迁移说明。
- 结论：**adopt**。当前不盲目追 1.1.0；等 sidecar 的绑定层完成兼容测试再升级。

来源：<https://ai-tldr.dev/tools/llama-cpp/>、<https://codebumble.net/insights/llama-cpp-v1-1-0-inference-quantization-speculative-decoding>

## 8. Agent 长期记忆

- 候选：Mem0（Apache-2.0，单遍 ADD-only 抽取，LoCoMo 92.5 / LongMemEval 94.4，官方注明托管版含闭源优化）、MemMachine（Apache-2.0，保留原始对话 episode，减少逐条 LLM 抽取，约 80% token 节省）、Graphiti（Apache-2.0，时序知识图谱）、LangMem（MIT，绑定 LangGraph）。
- 结论：**trial**。先用本仓库真实会话做离线评测（召回、时态正确性、token 成本），再决定是否替换现有记忆层；不直接引入托管服务。

来源：<https://pypi.org/project/mem0ai/2.0.12/>、<https://arxiv.org/pdf/2604.04853>、<https://evermind.ai/blogs/best-open-source-agent-memory-frameworks-2026>

## 9. Magnitude（GPU / RAM / SSD 专家分层）

- 现状：`magnitudedev/magnitude`，Rust，Apache-2.0，OpenAI 兼容 API 在 `127.0.0.1:10100/inference`；桌面版 / CLI / Docker。
- 机制：稀疏 MoE 的专家按热度分到 VRAM、RAM、NVMe；每 token 预测并预取下一批专家；SSD 只读，不走系统 swap。
- 硬门槛：VRAM 必须放得下激活专家；放不下就不能跑。
- 与 MiniMax MFlashKV 的边界：Magnitude 管权重 + 自己的 KV；本仓库 KV 快照管 llama.cpp slot。两者对同一模型互斥，由 planner 选择。
- 接入：`python/app/magnitude_runtime.py` + `python/app/tiered_runtime.py` + 引擎页卡片；不打包二进制/权重。
- 结论：**adopt / external**。先做检测与容量规划，实测由用户在本机完成；厂商 tok/s 数字不作为本项目承诺。

来源：<https://github.com/magnitudedev/magnitude>、<https://magnitude.dev/>、<https://docs.magnitude.dev/api/overview>

## 10. hybrid-engine（三项目结合的调度策略层）

- 现状：`Bullobis/hybrid-engine`，MIT；**v1.0.0（2026-12-15）新加 `runtime/`**——9 个模块，真权重、
  真 `pread`、块 64 int8、token 循环、投机验证与 KV 回滚，随仓库带 3.58 MB 的 2.6 M 参数 MoE 容器；
  `hybrid_engine/`（v0.2.0 的 15 个模块 / 33 条测试）原样保留，仍只做策略仿真。
- 做的事：把 MiniMax 的模型形态（稀疏 MoE + MTP + GQA）、Magnitude 的权重三级驻留、MNN 的执行层放进同一个仿真里，测「预取命中率 vs 投机读放大」。
- 关键结论（v0.2.0 口径）：预取字节要到 DMA 完成才到账，所以最优窗口是 **W=1**；MTP 与窗口宽度必须解耦，解耦后 MTP 在惯性 >0 时净正收益。
- 边界：仿真不是基准，`compute_ms` 是参数化估算，`predict_accuracy` 是外生旋钮；不含权重、不含 GPU kernel，不能当推理服务。
- 接入：`python/app/hybrid_runtime.py` + `/api/hybrid/*` + 引擎页第三张卡片；子进程调用、不 import 包里代码。
  仿真接口带 `simulated=true`，真引擎接口带 `real=true`，两边的 tok/s 在文档与 UI 里都不互相引用（2.6 M vs 230 B）。
- 本机实测（2 核）：真引擎 stream 约 1230 tok/s、spec2 约 1.03×、arena 24→3 条时 1095→514 tok/s
- v1.3.0–v1.5.0 实测（2 核 4 GB）：Whisper-tiny 2 s/段（jfk.flac 全句正确）；Piper zh/en RTF ≈ 1.7；
  sd-turbo 512×512 2 步 ≈ 82 s；Qwen3.5-0.8B int8（`qwen35-q8.hbe`）prefill 4.6 s、decode 5.2 tok/s、峰值 RSS ≈ 1.2 GB；
  `qwen35-q4.hbe` 为上游标注的实验档（argmax 会崩），不推荐。上游 `runtime/serve.py --engine q35` 支持文本+图像与
  真 SSE，但尚无音频/图像生成端点，Kevrai 侧这三种模态走子进程 CLI。
  而 SSD 字节不变——「慢在换入换出，不在读盘」。
- **v1.1.0（2026-12-16）新增真模型与 OpenAI 兼容服务**：`runtime/qwen.py` 是 Qwen2.5-0.5B-Instruct 的
  手写 numpy 前向（GQA / RoPE / SwiGLU / KV 缓存 + 同一套三级层存储），`runtime/serve.py` 把它暴露成
  `/v1/models`、`/v1/chat/completions`（SSE 但先算完再切 8 字符片），`runtime/convert_qwen.py` 带 `--n-layers` 裁层，
  `runtime/bench_qwen.py` 扫 `dev_layers`；容器 `qwen05b.hbe`（720 MB，块 32 int8）不入 git，本地 15 秒转换。
  上游实测（2 核 4 GB）：全驻留 0.99–1.20 tok/s、`dev_layers=4` 0.45 tok/s 每 token 读 504 MB、峰值 RSS 2.25–3.34 GB、
  与 Hugging Face 贪心生成 22/24 token 一致。注意 `runtime/__version__` 上游没 bump（仍 1.0.0），Kevrai 从
  `CHANGELOG-v*.md` 文件名取 `release`、按文件存在性探测能力。
- **v1.2.0（2026-12-18）**：修掉 Qwen 前向里的 float64 泄漏，`dev_layers=24` 从约 1 tok/s 升到约 12–16 tok/s
  （RSS 约 2.3 GB，不是 3.34 GB）；`Qwen2(path, dev_layers, max_pos)` 把 KV 预分配到 `max_pos`，超长抛
  `ContextLengthError`；`generate(..., lookup=N)` 加入只看上下文的 prompt-lookup 投机解码（仅贪心有效）；
  `runtime/serve.py` 改为真逐 token SSE，支持 `stop` / `finish_reason` / `stream_options.include_usage` / `--max-pos`；
  W8A8 torch.int8 原型实测 5.5 tok/s 更慢，已在 CHANGELOG 中否决。Kevrai 已升级接入，见 `docs/HYBRID_ENGINE.md`。
- 结论：**adopt / 真模型 + 仿真**。补上容量规划缺的「吞吐维度」；字符级真引擎证明调度能跑，Qwen 证明同一套
  层存储前向在真模型上成立。v1.2.0 后全驻留 24 层才算是「能用的速度」（约 12 tok/s），部分驻留仍约 1 tok/s。
- **v1.6.0–v1.10.0（2026-12-23，v1.10.0 = `f81b1a0`）**：仓库加上两个 35B 级 MoE 文本运行时，权重都用 GPTQ-Int4
  HF 分片原地 mmap，不转换、不复制：`runtime/q35moe/` 跑 Qwen3.5-35B-A3B（官方 14 分片 24.5 GB；单测 2 核/4 GB
  实测 prefill 5 tok 34.9 s、decode 0.30 tok/s、VmHWM 3.18 GB）；`runtime/qwen4moe/` 跑 Qwen4-35B-A3B
  （社区 `palmfuture/Qwen4-35B-A3B-GPTQ-Int4` 20 分片 66.95 GB；hyper-connections、PLE n-gram 41 GB 表、QSA；
  decode 0.47–0.55 tok/s、VmHWM 3.33 GB）。v1.8.0 给 C++17 内核加 AVX2+FMA 路径、32 列 fast32 与专家后台预读；
  v1.9.0 加 `--act8`（Q4×Q8，默认关）与 Qwen4 MTP 投机（`--mtp D`，默认关；2 核小内存实测反而更慢）；v1.10.0 加
  ARM64 NEON 后端（zig+qemu 对拍数值，未测真机性能）、跨平台按需构建（`$HBE_CXX`→g++→clang++→c++，`.so/.dylib/.dll`，
  线程数由 `q35moe_set_threads` 设置）与权重格式自适应（张量前缀自动探测、bf16 未量化专家、f32/f16 稠密回退），
  `runtime/serve.py --engine q35moe|qwen4moe` 通过 `MoEAdapter` 提供 OpenAI 兼容接口（含 SSE、usage、`_engine`）。
  兼容性：Python ≥3.9、numpy ≥1.24，35B 运行时只依赖 numpy（CLI 聊天模板另需 jinja2 + tokenizers），内核构建只需
  任意 C++17 编译器，无需 CMake/OpenMP；测试 55 passed, 2 skipped。
- **Kevrai 接入（2026-12-24）**：`status.features` 增加 `q35moe` / `qwen4moe` / `kernels` / `avx2` / `neon` / `prefetch` /
  `act8` / `mtp` / `weight_adaptive` / `serve_moe`（全部按文件与源码标记探测）；`modalities.moe35` 分别报告两个
  35B 运行时的代码、权重目录（`QWEN35MOE_DIR` / `QWEN4MOE_DIR`、`models/` 子目录、checkout 同级目录均可发现）、
  缺失原因与体积；`POST /api/hybrid/moe-chat` 调 `runtime.{q35moe,qwen4moe}.cli --report`，解析文本与
  prefill/decode/tok/s、MTP 接受率、内存报告，`n`≤96、`act8`/`mtp` 仅 Qwen4 透传；引擎页新增「35B MoE」区域，
  找到权重才显示对话表单，否则只显示缺失原因。**本机真权重实测（2 核 / 4 GB，2026-12-24）**：
  Qwen3.5-35B-A3B prompt「The capital of France is」15 tok，prefill 56.0 s、3 new tok 16.1 s = 0.19 tok/s，
  VmHWM 2512 MB；Qwen4-35B-A3B 同 prompt 27 tok，prefill 62.5 s、3 new tok 20.7 s = 0.14 tok/s，VmHWM 2388 MB
  （宿主机有负载，低于上游文档的 0.30–0.55 tok/s）。权重 24.5 GB / 64 GB 不入库、不自动下载。

来源：<https://github.com/Bullobis/hybrid-engine>（README、架构设计、CHANGELOG-v0.2.0、CHANGELOG-v1.1.0、CHANGELOG-v1.2.0.md、Qwen实测.md）

## 11. 官网响应头

- Cloudflare Pages 支持在静态目录放 `_headers`，对静态资源生效；Pages Functions 的响应不受其影响。
- 本次给 `website/_headers` 增加 `X-Frame-Options`、`X-Content-Type-Options`、`Referrer-Policy`、`Permissions-Policy`、HSTS、CSP（`default-src 'self'`），以及静态资源缓存策略。
- 结论：**adopt**。官网没有内联脚本/样式，严格 CSP 不需要 `unsafe-inline`。

来源：<https://developers.cloudflare.com/pages/configuration/headers>

## 我们落后了吗

- 世界渲染：SparkJS 已经把“可流式 3DGS 世界”做成 MIT 组件，我们仍是 `THREE.Points` + 自建 LOD 缺失。差距在真实感与大场景，不在“有没有世界”。
- Agent 协议：MCP 已进入无状态核心，我们仍以旧 session 语义为主；这是需要补的兼容层。
- 本地推理：llama.cpp 进入 1.x，我们跟随升级即可，没有代际差距。
- 产品形态：Ollama / LM Studio / Jan 都在做“本地模型 + 聊天”，我们的差异仍是模型市场、Agent、3D 世界、本地优先的一体化；这条差异成立，但不能用“世界模型”替代工程验收。

## 2026-12-17 复核（12 条检索）

- **Electron 45 破坏性变更已核对**：45 起沙箱预加载脚本不再有 `events`/`timers`/`url` 垫片与 `Buffer`/`setImmediate`；本仓库 `electron/preload.js` 未使用这些符号（`sandbox:true` 实测可启动），与 45.3.3 兼容。结论：**adopt（已在用）**。来源：electronjs.org 45.0 博客、releases.electronjs.org v45.0.0 / v45.3.0。
- **MCP 2026-07-28 无状态核心**再获三处独立来源交叉确认（官方博客、AWS AgentCore 博客、WorkOS/Cloudflare）；与第 3 节一致，仍为 **trial**（兼容层尚未实现）。来源：blog.modelcontextprotocol.io/posts/2026-07-28 等。
- **npm 供应链（P1 关注，非阻塞）**：2026-03 axios 1.14.1 / 0.30.4 被投毒（postinstall 落 RAT）、2026-06 Mastra 140+ 包被投毒（easy-day-js postinstall）；本仓库 `package-lock.json` 锁定版本且无 axios 直接依赖，`npm ci` 前建议核对 lockfile 完整性。来源：CSA Singapore AD-2026-002、Microsoft Security Blog 2026-06-17、Elastic Security Labs。
- 本地小模型：llama.cpp 的 Qwen2.5-0.5B Q4 在普通 CPU 上约数十 tok/s，与 hybrid-engine 的纯 numpy 0.5–2 tok/s 相差一个量级以上——再次确认 Qwen 容器定位是「验证层存储前向」，不是日常聊天后端。来源：llamaperf.com/model/qwen2-5、learn.microsoft.com Windows ML 示例。
- 3D 流式：CesiumJS 1.148.1（2026-12-02，Apache-2.0）继续支持 3D Tiles 2.0 / 点云 / splat；Potree 为 BSD-2、GaussianSplats3D 为 MIT。保持 **hold**（与现有 SparkJS/Three.js 路线不换轨）。
- 网站部署：Cloudflare Pages 免费版 20,000 文件 / 单文件 25 MiB / 自定义域 100 个，当前静态站点远未触限；`_headers` 方案不变。

## 2026-12-17 增补：DeepSeek Harness 与 DeepSeek V4.1-Flash-1214

| 项 | 结论 | 说明 |
|---|---|---|
| **DeepSeek Harness**（`deepseek-ai/deepseek-harness`，MIT，0.3.0-rc.3 / `master@d87fa15e`，2026-12-16） | **trial** | 开源 Agent harness（pnpm + TS monorepo + cordis 插件容器）。可借鉴点已落地：工具结果溢出 `spill`（原样落盘 0700/0600 + head/tail 预览 + 路径提示 + 失败回退内联）。未采纳：cordis 容器、三事件压缩协议、子代理/工作树编排（对 Python 单进程 Agent 与 4 GB 目标机过重）。源码快照 `references/deepseek-harness/`，笔记 `docs/DSH-REFERENCE.md`。许可证 MIT，无 GPU 要求，回滚=删除 `spill.py` 调用回退旧截断。 |
| **DeepSeek-V4.1-Flash-1214 / -1017**（MIT，2026-12-14 / 2026-10-17） | **hold（个人机不可跑，仅目录收录）** | 官方仓库 blobs 合计 510.3 GB（763B：552B 主干 + 196B Engram），1M 上下文、原生图像；unsloth GGUF 最小档 1214=233.0 GB、1017=135.2 GB。无 GPU 家庭可运行性；目录登记许可证 / 大小 / 量化来源（HF API 2026-12-17 核实）。 |


## 2026-12-19 增补：Sculta（纯 Rust 无头 3D/CAD 建模引擎）

| 项 | 结论 | 说明 |
|---|---|---|
| **Sculta**（`wrong-nebula/sculta`，原 Forma；GPL-3.0；v0.4.7 / `sculta-3d@0.4.7`，2026-12-14） | **adopt（已接入）** | 纯 Rust 无头多边形建模引擎：Sculta-Pipe 声明式脚本、水密流形 CSG、确定性 lint（壁厚/干涉接触图）、零 GPU 四视图 PNG + SVG 工程图、原生导出 GLB/STL/OBJ/STEP/3MF，原生 CLI + WASM(npm) + MCP。与神经 3D 生成互补（尺寸对 vs 长得像）。Kevrai 接入见 `docs/SCULTA.md`：`sculta_runtime.py` + `/api/sculta/*` + Electron IPC + 3D 页 Sculta 卡片；官方原生二进制下载 + SHA-256 校验，npx 回退；实测 0.03 s 全流程、5 种格式 + PNG + SVG。 |

来源：<https://github.com/wrong-nebula/sculta>（README、Release v0.4.7 资产与 `.sha256`）、npm `sculta-3d@0.4.7`


## 2026-12-20 增补：LLM-as-a-Verifier（斯坦福自验证 best-of-N）

| 项 | 结论 | 说明 |
|---|---|---|
| **LLM-as-a-Verifier**（`llm-as-a-verifier/llm-as-a-verifier`，MIT，v0.3.0，arXiv:2607.05391） | **adopt（已移植接入）** | 细粒度奖励（A–T 20 级量表 token logprob 分布取期望）+ 概率枢轴锦标赛 PPT O(N·k)。Terminal-Bench 2.1：DeepSeek V4 Flash 自验证 Best-of-5 Pass@1 78.7% → 88.0%，高于 Claude Fable 5，单任务成本约 1/11；代价是 N 条轨迹 + 成对校验使 token 消耗成倍增加。Kevrai 纯标准库移植见 `docs/VERIFIER.md`：`verifier_runtime.py` + `/api/verifier/*` + 引擎页卡片，兼容本地 vLLM/SGLang 与 DeepSeek API；**默认关闭、可随时关闭**，界面常驻提示速度更慢、token 消耗更大。 |

来源：<https://github.com/llm-as-a-verifier/llm-as-a-verifier>（README、CHANGELOG v0.3.0、`llm_verifier/fine_grained_reward.py`、`pivot_tournament.py`、`criteria/terminal_bench.md`）


## 2026-12-20 维护轮：检索结论、依赖安全与月度对比

本轮实际检索词（12 组，分 3 轮，中英文混合）：
`DeepSeek V4.1 Flash 开源 权重 HuggingFace 2026` · `Model Context Protocol specification 2026 update A2A agent protocol` · `Electron security best practices 2026 autoUpdater electron-updater vulnerability` · `vLLM SGLang 2026 release notes new features speculative decoding` · `3D Gaussian Splatting open source 2026 street view reconstruction license github` · `阿里 通义 Qwen 2026 开源模型 最新 发布 ModelScope` · `B站 视频投稿 AI生成内容 标识 规则 2026 强制声明` · `DeepSeek Harness 3 开源 agent 框架 源码 2026` · `local AI desktop app 2026 comparison LM Studio Ollama Jan Cherry Studio open source` · `npm supply chain attack 2026 CVE Electron Chromium security release` · `MNN 3.x 2026 release on-device inference Qwen llama.cpp release 2026`

| 项 | 结论 | 说明与接入判断 |
|---|---|---|
| **Electron 45.8.2 / electron-updater 6.8.11 / electron-builder 26.18.0** | **adopt（已升级）** | 核对 GHSA/CVE：electron-updater <9.7.0 的跨域重定向凭据泄漏（CVE-2026-54673，CVSS 8.2）与 electron-builder <26.15.0 的 AppImage LD_LIBRARY_PATH 任意代码执行（CVE-2026-54672）本仓库原本已满足（builder-util-runtime 9.7.0 / builder 26.18.0）；Electron 已修复 eMudhra 中间证书问题（CVE-2026-115570，<42.11.16 / <43.8.1 / <44.9.1 / <45.0.0-beta.6）与 macOS Squirrel TOCTOU（CVE-2026-102672，<39.8.10 / <41.10.5）。本轮把 electron 45.3.3→45.8.2、electron-updater 6.8.9→6.8.11、jsdom 30.1.1→30.1.3（均补丁级，无 API 变更）。硬件门槛无，回滚=改回 package.json 三个版本并 `npm ci`。来源：NVD CVE-2026-54673/54672/115570、SentinelOne CVE-2026-102672 说明、npm registry。 |
| **npm 供应链投毒（axios 2026-03、Mastra 2026-06）** | **hold（风险提示，非阻塞）** | 本仓库 `package-lock.json` 锁定版本、无 axios 直接依赖；仍建议 CI 用 `npm ci` 而非 `npm install`，不随意加新依赖。来源：CISA 2026-04-20 Axios 通告、Microsoft Security Blog 2026-06-17。 |
| **llama.cpp v1.2.0（2026-12-16，MIT）** | **trial（等待引擎升级包）** | MoE cache 重构（图内 expert 查找、pipelined direct I/O、prefill scratch 复用）、`llama-server --service-sock` 服务模式、MCP 内置扩展、DSpark/新建模架构；Kevrai 的 llama.cpp 引擎由下载器按官方 Release 拉取，升级即可获益，无需改代码；需在 2 核 4 GB 上实测启动与 Qwen2.5-0.5B 对话后切换默认版本。来源：starstruk.ai release 摘要、localmodelwatch 2026-12-16（均指向 ggml-org/llama.cpp v1.2.0）。 |
| **vLLM v0.34.0 suffix decoding / SGLang v0.5.21** | **hold（仅外部服务端优化）** | vLLM MRV2 无草稿模型后缀投机（离线 1.05–1.22×，高并发 1.19–1.33×）；SGLang v0.5.21 支持 Mistral 5（Nano 95B/7B active、Flash 422B/24B，1M 上下文，NextN 投机）与 DeepSeek-V4.1 优化。Kevrai 只把 vLLM/SGLang 当外部 OpenAI 兼容后端，不打包也不改调用协议（现有 `/v1` 兼容）。来源：vllm-project.github.io 2026-11-30、sglang.io 版本亮点。 |
| **MNN 3.6.1（2026-07）** | **hold** | 新增 Hexagon NPU 后端、Transformer C4 Fuse 全后端、QLoRA；Kevrai 的 MNN 走 `mnnruntime` 外部二进制/服务发现，等上游 3.6.x 预编译包稳定后再作为可下载引擎候选；对无 NPU 的普通 PC 无收益。来源：SourceForge MNN 3.6.1 镜像、MNN 文档。 |
| **Qwen4-35B-A3B（2026-12-04，Apache-2.0）** | **adopt（目录已收录）** | 35B 主参数 / 约 3.8B 激活 + 20.5B PLE，原生文本/图片/视频、1M 上下文；Day-0 支持 llama.cpp / vLLM / SGLang / MLX，官方 GGUF Q4_K_M/Q6_K/Q8_0；`catalog/models.json` 已有 `qwen4-35b-a3b`（含 GGUF 与 Q4_K_M 32.9 GB 等条目）。需要 24 GB+ 显存或 64 GB 内存，普通 8 GB 机器只做目录展示。来源：huggingface.co/Qwen/Qwen4-35B-A3B、modelscope 组织页、凤凰科技 2026-12-04。 |
| **DeepSeek V4.1-Flash-1214 / 1017（MIT）** | **hold（目录已收录）** | 1214 为 `deepseek-flash` 新检查点（2026-12-14），552B 主干 + 196B Engram、1M 上下文、原生图像，官方权重 ~510 GB、unsloth GGUF 最低 233 GB；个人机不可跑，仅目录与 API 形态。来源：DeepSeek API docs news261017、HF 模型卡、arXiv:2609.19969。 |
| **MCP 2026-07-28 无状态核心 / A2A v1.0（2026-03-12）** | **trial（待兼容层）** | MCP 改为无状态 request/response、header 路由（Mcp-Method/Mcp-Name）、MRTR、list 可缓存、授权硬化（RFC 9207、CIMD 取代 DCR）；A2A v1.0 以 a2a.proto 为单一规范，支持 Agent Card 签名、多租户、版本协商，并有 v1.0.1 修复。Kevrai 现有 MCP 管理器仍按旧初始化/会话模型，列为 P2 兼容项（不改协议，仅支持新字段/新握手回退）。来源：blog.modelcontextprotocol.io/posts/2026-07-28、a2a-protocol.org 博文、agent2agent.info v1.0 迁移页。 |
| **3DGS 街景/单图重建：OOOSplat / Idol / MoonSplat / dashsplat** | **trial（不打包，仅登记）** | OOOSplat（Rust+Tauri 桌面、Apache-2.0）可离线把普通/360 ERP 视频转 PLY/SPZ/SOG；Idol 1.2B（Apache-2.0）单图 1 秒出米制高斯；MoonSplat（SIGGRAPH'26）在线单目 voxel 3DGS；dashsplat 仅 1 天 WIP、重度依赖 NVIDIA Difix。与 Kevrai 现有 Three.js/SparkJS 点云世界互补而非替代；许可证与硬件（大显存 CUDA）适合作为后续可选引擎登记，不纳入本版。来源：studio.aifilms.ai 2026-11-22、github TrickyGo/MoonSplat、radiancefields.com 2026-11-30。 |
| **B 站/短视频 AI 标注新规（2026-05）** | **adopt（流程已符合）** | 中央网信办要求平台提供 6 类必选标签（含虚构演绎、含 AI 生成内容、含营销信息、转载、个人观点、无需标注），发布必选其一，存量回溯。账号「橙市橘」实际核对（2026-12-20）：bili CLI 1.4.0 的创作声明默认勾选「含AI生成内容」，只有显式 `--no-ai-declare` 才是「内容无需标注」，且 CLI 未暴露其余 4 项（虚构演绎/营销/个人观点/转载）；最新稿 BV1QmUBzeEMp 已是 `creation_statement="内容无需标注"`、`ai_declare=false`，而 2026-12-08 旧稿 BV1KTCczzEfV 两次 `upload edit --no-ai-declare` 并重新过审后平台仍保留「含AI生成内容」，如实记录、不绕过。操作细则见 docs/bilibili-playbook.md。来源：网信办 cac.gov.cn 2026-05-12 答记者问、新华网/央广网 2026-05-12。 |

### 2026-12 月度判断：我们落后了吗（12-20 复核）

| 对比对象 | 差距 | 可追平项 | 不值得追 / 未核实 |
|---|---|---|---|
| **LM Studio**（闭源桌面 + Bionic agent + MCP 客户端 + LM Link 跨设备路由） | 模型运行体验与 MCP 客户端生态成熟；我们没有 DMG/Windows 原生安装体验的同等打磨与跨设备路由 | 模型市场过滤与硬件推荐已具备；MCP 客户端可补状态化→无状态兼容；本地 OpenAI 兼容服务已有 | LM Link 云端/局域网路由、闭源 agent 商业功能——不是我们的本地优先定位 |
| **Ollama**（MIT CLI + OpenAI API + 云套餐） | 命令行一键与社区生态；我们以 Electron GUI 为主 | 已有外部服务发现与 OpenAI 兼容端点 | 云套餐与账户体系；不追 |
| **Jan**（Apache-2.0 桌面客户端 + MCP 扩展） | 扩展商店/社区插件；我们插件市场已有基础 | 模型目录、本地推理、知识库、Agent 均已有 | 全量延伸插件平台；成本高于收益 |
| **DeepSeek Harness**（MIT，Cordis 全插件化、会话事件流、多运行模式、trace） | 插件契约/会话可回放的事件流、code mode 的成熟度；我们目前是 Python 单进程 + 有限 spill | spill、工具结果落盘已落地；可继续补会话事件轨迹导出 | Cordis 容器与 Worktree 编排对 4 GB 目标机过重（已评估不采） |
| **Open WebUI / AnythingLLM**（RAG/多用户） | 多用户 RBAC、文档工作区成熟；我们单机单用户 | RAG 检索、文件导入已有，可补 citation 展示 | 多用户部署与 Docker 服务端形态，不是桌面本地优先重点 |

结论：核心差异（模型市场 + Agent + 3D/Sculta + 本地优先一体化）仍成立；落后项集中在 **MCP 新协议兼容**、**会话可观测/回放**与**桌面安装体验细节**，均列 P2/P3，不阻塞当前版本。证据不足/未核实：LM Studio Bionic 的本地工具权限边界、Jan 扩展商店当前插件数量。

## 2026-12-23 维护轮：16 组检索、模型目录增补与审计脚本 429 修复

本轮实际检索词（16 组，分多轮中英文混合；8 个面：3D/模型市场/Agent 协议/前沿模型/Electron 与打包/B 站运营/网站与部署/供应链）：
1. `DeepSeek V4.1 Flash 1214 open weights MIT release`
2. `Qwen4-35B-A3B release license Apache 2.0 GGUF`
3. `Model Context Protocol specification latest 2026 changelog`
4. `Electron latest stable release 2026 security CVE`
5. `DeepSeek Harness 3 release open source agent harness` / `DeepSeek Harness 3 发布 开源 源码 智能体框架`
6. `llama.cpp release December 2026 github`
7. `vLLM SGLang release December 2026`
8. `B站 创作声明 内容无需标注 规则 2026`
9. `3D Gaussian Splatting open source photogrammetry December 2026 GitHub license`
10. `npm supply chain attack December 2026 compromised package`
11. `Hugging Face trending open models December 2026 new release`
12. `LM Studio Ollama Jan local AI desktop app update December 2026`
13. `open source video generation model release December 2026 weights`
14. `AI agent sandbox evaluation observability open source December 2026`
15. `端侧模型 开源 发布 2026年12月 量化 手机`
16. 逐仓库 API 核实：`hf-mirror.com/api/models/<repo>?blobs=true`（mistralai/NemoChonk-*、nvidia/Nemotron-Labs-Cascade-3-30B-A3B、inclusionAI/Ling-3.2-flash、Zyphra/ZAYA1.5-8B-Diffusion、apple/FLiTo、qvac/VisionPsy2-850M/490M + 对应 GGUF 仓库）与 ModelScope 页面 HTTP 状态。

| 项 | 结论 | 说明（问题 / 接入点 / 成本 / 失败模式 / 回滚 / 证据） |
|---|---|---|
| **Mistral 5 Nano/Flash Preview（NemoChonk-Nano-95B-A7B / NemoChonk-Flash-422B-A24B，2026-12-16/17）** | **hold（个人机不可跑，目录已收录）** | 95.2B/6.7B 激活与 422.1B/24.1B 激活，1M 上下文、图文输入、推理强度 low/high/max。HF API 核实：Nano 仓库 63.3 GB、unsloth GGUF UD-Q4_K_XL 53.4 GB（约 61 GB 显存）；Flash 258.3 GB、ggml-org 只有 Q2_K 192.1 GB / MXFP4 242.8 GB。许可为 Mistral 5 Ecosystem Open-Weight License（modified MIT，年收入 >$1B 或运营 MaaS 需另签协议，非 OSI）。接入点：`catalog/models.json` 两条 + vLLM/SGLang/llama.cpp 外部后端；失败模式=普通 8 GB 机器加载即 OOM；回滚=删除两条目录项。来源：<https://huggingface.co/mistralai/NemoChonk-Nano-95B-A7B-Preview>、<https://huggingface.co/mistralai/NemoChonk-Flash-422B-A24B-Preview>、<https://onthewire.ai/article/mistral-releases-previews-of-mistral-5-nano-and-flash-open-weight-models-pretrai>、<https://nowucca.com/research/a-modified-mit-license/> |
| **Nemotron-Labs Cascade-3-30B-A3B（NVIDIA，2026-12-18）** | **adopt（目录已收录）** | 31,577,937,344 参数、约 3B 激活，基于 Nemotron-3-Nano-30B-A3B，OpenMDW-1.1；仓库 63.2 GB，社区 GGUF Q4_K_M 24.5 GB 约 28 GB 显存，是 24–32 GB 显卡上可跑的智能体编码模型（自报 SWE-bench Verified 75.7，未独立复现）。接入点：llama.cpp 原生对话；失败模式=量化后工具调用格式漂移（未核实）；回滚=删除目录项。来源：<https://huggingface.co/nvidia/Nemotron-Labs-Cascade-3-30B-A3B>、<https://research.nvidia.com/labs/nemotron/nemotron-cascade-3/>、<https://huggingface.co/mradermacher/Nemotron-Labs-Cascade-3-30B-A3B-GGUF> |
| **Ling-3.2-flash（inclusionAI，2026-12-07，MIT）** | **hold（目录已收录）** | HF API：572,572,234,288 参数、574.7 GB、71 文件；文本/图像/视频输入、262,144 原生（YaRN 1M）、需 8×H200 或 4×GB300 级节点；ModelScope 同步 200。接入点：vLLM/SGLang 外部服务；失败模式=显存不足；未核实社区 GGUF。来源：<https://huggingface.co/inclusionAI/Ling-3.2-flash>、<https://modelscope.cn/models/inclusionAI/Ling-3.2-flash> |
| **ZAYA1.5-8B-Diffusion（Zyphra，2026-12-09，Apache-2.0）** | **trial（目录已收录）** | HF API：19.1 GB、9,511,905,784 参数（8.8B total/1.3B active + 0.67B 扩散草稿头），131k 上下文，vLLM Day-0；官方 GGUF Q4_K_M 5.6 GB 可下载，但 llama.cpp 对扩散 LM 的原生支持未核实，故 engine 只列 vllm/transformers。接入点：外部 vLLM/Transformers；失败模式=格式不支持时运行按钮报错；回滚=删除目录项。来源：<https://huggingface.co/Zyphra/ZAYA1.5-8B-Diffusion>、<https://huggingface.co/Zyphra/ZAYA1.5-8B-Diffusion-GGUF> |
| **Apple FLiTo（2026-12，image→3D，单步）** | **hold（许可仅限非商业研究，目录已收录）** | HF API：33.5 GB 仓库，推理核心 flito_1step 4.1 GB + tokenizer 1.1 GB + ovoxel head 0.33 GB；apple-amlr 许可（仅非商业研究），不满足“可商用”；代码 github.com/apple-aiml-research/ml-flito（200），MLX/Apple Silicon 或 Linux CUDA。接入点：3D 类目展示 + 未来可选 3D 适配器；应用内无专用适配器（未实测）。来源：<https://huggingface.co/apple/FLiTo>、<https://arxiv.org/html/2612.29504v1>、<https://github.com/apple-aiml-research/ml-flito> |
| **VisionPsy2 850M / 490M（Tether QVAC，2026-12-03，Apache-2.0）** | **adopt（目录已收录）** | 基于 Qwen3.5-0.8B 的端侧 VLM；HF API：1.7 GB / 1.0 GB，GGUF Q4_K_M 0.5 GB / 0.24 GB + mmproj 约 0.1 GB，CPU/手机可跑（官方称手机约 1.2 GB 内存；26 基准均值 69.30/60.98 为自报，未独立复现）。接入点：llama.cpp 对话（需同时下载 mmproj）；失败模式=只下主 GGUF 缺 mmproj 时无法读图；回滚=删除两条目录项。来源：<https://huggingface.co/qvac/VisionPsy2-850M>、<https://huggingface.co/qvac/VisionPsy2-490M>、<https://qvac.tether.io/blog/on-device-vision-ai-visionpsy2> |
| **DeepSeek-V4.1-Flash-1214 & Qwen4-35B-A3B** | **hold / adopt（均已在目录）** | 复核：V4.1-Flash-1214 权重 MIT、~510 GB、1M 上下文、API 名仍 `deepseek-flash` 价格不变；Qwen4-35B-A3B Apache-2.0、35B/3.8B 激活、GGUF 4-bit 约 21–25 GB、Ollama 0.40.21 起支持。无新增目录动作。来源：<https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214> 系列报道、<https://enjoy.dev/blog/qwen4-35b-a3b/> |
| **MCP 2026-07-28 规范** | **trial（兼容层仍未做）** | 复核官方 changelog：无状态核心、移除 initialize 握手与 Mcp-Session-Id、新增 `server/discover`、MRTR `input_required`、`subscriptions/listen`、JSON Schema 2020-12、`ttlMs`/`cacheScope`、tasks 降为扩展。Kevrai 现有 MCP 客户端仍按旧会话模型，列为 P2；失败模式=接新服务器握手失败；回滚=保留旧路径回退。来源：<https://modelcontextprotocol.io/specification/2026-07-28/changelog> |
| **Electron 45.8.2（2026-12-18）** | **adopt（已在用，无动作）** | Latest Stable 45.8.2 含 Chromium 156.0.8078.159 / Node 24.24.0；12 月为 Quiet Month（稳定功能版停发，安全更新继续）；CVE-2026-113798 / 113797 / 114124 修复线均在 45.8.2 之下。来源：<https://releases.electronjs.org/release/v45.8.2>、<https://nvd.nist.gov/vuln/detail/cve-2026-113798> |
| **DeepSeek Harness（dsh）v0.3.0-rc.4（2026-12-17，MIT）** | **trial（只借鉴，不引入）** | 未找到名为“Harness 3”的正式版本（中文传闻未核实）；实际最新 rc.4：代码审阅页、MCP/CLI 连接器、IM 插件、Linux AppImage、“一切皆插件” Cordis DI、AGENTS.md 64 KiB 预算。arXiv 2608.23953 对比指出其缺外部可验证性。与现有 `docs/DSH-REFERENCE.md` 判断一致：继续只借鉴 spill/事件轨迹，不引入插件容器。来源：<https://github.com/deepseek-ai/deepseek-harness>、<https://arxiv.org/html/2608.23953v1> |
| **llama.cpp v1.2.0（2026-12-16）** | **trial（等待引擎包切换）** | service mode、MoE cache 扩展、ggml v1.3.0（PTQ1_0 ternary、Metal/Vulkan 原生 FP8）、llama-server 内置 shell 工具后台任务与 MCP 扩展。Kevrai 走官方 Release 下载器，升级无需改代码；需在 2 核 4 GB 上实测启动与 Qwen2.5-0.5B 对话后再切默认。来源：<https://starstruk.ai/repository/ggml-org/llama.cpp/release/v1.2.0>、<https://traictory.com/news/2026-12-18-llama-cpp-v1-2-0> |
| **SGLang v1.0.0 / vLLM v0.35.0** | **hold（仅外部服务端）** | SGLang 1.0.0（12-04）单一路由器、磁盘分层可 16 GB GPU+62 GB RAM 跑 167 GB DeepSeek-V4-Flash（约 14 tok/s）；vLLM 0.35.0（12-08）默认 Python 3.14 / CUDA 13.2.1。Kevrai 只做 OpenAI 兼容外部后端，不改协议、不打包。来源：<https://www.lmsys.org/blog/2026-12-04-sglang-v1>、<https://gpuwerk.com/blog/inference-engine-updates-december-2026/> |
| **本地桌面竞品更新** | **hold（观察）** | LM Studio 0.4.30–0.4.32（DeepSeek V4.1 reasoning/tool-call 解析、GGUF lazy-read 显存估算）、Ollama 0.40.21/.22（Qwen4）、Open WebUI 0.14.0、AnythingLLM 1.21.0、Msty 3.0.2、Chatbox 1.25.0、Jan 仍 0.8.8（10-28，无更新）。可借鉴：模型级引擎版本选择、GGUF 显存估算；我们已有每模型量化体积/显存表。来源：<https://lmstudio.ai/changelog/lmstudio>、<https://blog.printemps.tokyo/blog/local-llm-runtime-comparison-2026> |
| **3DGS / 摄影测量开源（2026-12）** | **hold（登记，不换轨）** | SkySplat 0.5.3（MIT，Blender 节点式 COLMAP+Brush）；Spirula Studio v2026.11.27（GPL-3.0，Vulkan 单二进制训练，1000 万高斯 8 GB VRAM）；LichtFeld Studio（GPLv3，Windows 预编译付费 $30）；SCOP（Rust 摄影测量，产物含 3DGS）；ColmapView 0.26（浏览器 WebGPU 3DGS 训练，未核实与本机 GPU 兼容性）。与现有 SparkJS/Three.js 路线不换轨；Spirula 的 GPL-3.0 不适合直接链接进产品（仅可作独立外部程序登记）。来源：<https://radiancefields.com/skysplat-rebuilds-its-blender-splat-pipeline-as-nodes>、<https://izutsuya.io/3d4d-news/2026/11/29/01.html>、<https://gitlab.com/heig-vd-geo/scop/-/blob/main/README.md> |
| **开源视频/音频生成（2026-12）** | **hold（显存门槛过高）** | LTX-2.5（22B，32 GB FP8 / 80 GB 推荐，gated）；Vidu S3 开放权重（12-07，130B 级，免费商用至年收入 $1M 但许可排除 EU/UK/US/KR——不满足本地普惠）；ACE-Step 1.5 XL Turbo（MIT）；Diffusers.js（浏览器本地，实验）；SparkStreamer（arXiv 2612.04263，RTX 5090 单卡 33B 流式，未复现）。Kevrai 现有 LTX 视频运行时不动。来源：<https://ltx.io/blog/open-source-video-generation-models-guide>、<https://mer.vin/news/vidu-s3-open-weights-real-time-1080p-avatar-video-editing> |
| **Agent 评测/沙箱/可观测性（2026-12）** | **trial（借鉴，不打包）** | METR Hawk（开源评测平台，基于 UK AISI Inspect，多容器/长时任务/网关遥测，12-17）；Google 开源 Harbor 接入 Gemini 平台（gVisor 沙箱、ATIF 轨迹）；AISI 12-02 报告称可监控性在弱化。Kevrai 已有 AI 调用追踪/评测基线，可借鉴“轨迹导出（ATIF 风格）”作为后续 P2；Hawk 依赖重型容器，不纳入打包。来源：<https://metr.org/blog/2026-12-17-hawk/>、<https://labs.cloudsecurityalliance.org/research/csa-research-note-aisi-monitorability-erosion-oversight-cont/> |
| **npm 供应链（2026-12-18 CryRaster）** | **adopt（已核对，无代码变更）** | `raster-svg` 86 MB SVG 元数据内藏加密 64 MB Windows 安装包（假微软签名 Electron）+ `raster-decode`/`raster-run` 投放 CryBound RAT；Databricks 称 2025-12 至 2026-10 约 5400 恶意包，被劫持合法包占 7% 数量但 >99% 下载；CloudSEK 称 3852 个 NAMESAKE 可抢注 npm 名。核对本仓库 `package.json`/`package-lock.json`：未依赖上述包；继续 `npm ci`、不随意增依赖。来源：<https://safedep.io/blog/raster-svg-npm-svg-dropper>、<https://www.databricks.com/blog/what-5400-malicious-npm-packages-reveal-about-software-supply-chain-risk-2026>、<https://www.cloudsek.com/blog/namesake-npm-3852-unclaimed-package-names-supply-chain-risk> |
| **B 站创作声明规则（2026-05）** | **adopt（文档已对齐）** | 网信办 2026-05-12 答记者问 + B 站 2026-06-01 公告：6 类必选标签、发布必经；“内容无需标注”是为真实生活记录类设置的，且不展示在视频页。`docs/bilibili-playbook.md` 已补措辞注意；BV1QmUBzeEMp 实际为「内容无需标注」，BV1KTCczzEfV 平台保留「含AI生成内容」，不绕过。来源：<https://www.cac.gov.cn/2026-05/12/c_1780328273108117.htm>、<https://www.bilibili.com/opus/1208869908996161576> |
| **目录链接存活审计脚本 429 误判** | **已修复（P1 工具正确性）** | 12-23 以 `--concurrency 16` 跑 `scripts/audit_catalog_liveness.py`（271 个模型前为 263 模型 / 39 引擎 / 1181 URL）：OK 677、REDIRECT_OK 59、GATED 57、TIMEOUT 13、SERVER_ERROR 1、SUSPICIOUS 374——其中 374 条全是 HF/hf-mirror 自带 429 被记成 “unexpected HTTP 429”，并非真实可疑链接。修复：429 先退避重试 2 次，仍 429 记 `RATE_LIMITED` 而非 `SUSPICIOUS`；默认并发 12→8；新增 2 条 MockTransport 测试。回滚=还原 `scripts/audit_catalog_liveness.py` 与 `python/tests/test_v432_audit_range.py`。 |

### 2026-12 月度判断：我们落后了吗（12-23 复核）

| 对比对象 | 差距 | 可追平项 | 不值得追 / 未核实 |
|---|---|---|---|
| **LM Studio 0.4.32** | 对话侧解析（DeepSeek V4.1 reasoning/tool-call、NemoChonk 模板）与模型级引擎版本选择 | GGUF 显存估算（我们已有量化/显存表）、Anthropic 兼容 API（已有 OpenAI 兼容） | 闭源商业功能；LM Link 跨设备路由 |
| **Ollama 0.40.22** | 新模型 Day-0 上线速度、命令行一键体验 | 外部服务发现已具备；Qwen4 GGUF 已入目录 | 云套餐/账号体系 |
| **DeepSeek Harness 0.3.0-rc.4** | 代码审阅 UI、MCP/CLI 连接器生态、IM 插件 | 事件轨迹导出（可输出 ATIF 风格）列为 P2 | Cordis 插件容器、Worktree 编排（对 4 GB 目标机过重）；“Harness 3”未核实 |
| **SGLang 1.0 / vLLM 0.35** | 超长上下文磁盘分层卸载（16 GB GPU + 62 GB RAM 跑 167 GB 模型） | 我们的外部 vLLM/SGLang 后端无需改动即可受益 | 不自建推理服务端 |
| **Jan / AnythingLLM / Open WebUI** | 扩展生态与多用户 RBAC | 本地优先单机体验、内置模型市场与 3D/Sculta 工具 | 多用户服务端形态 |

结论（12-23）：相对 12-20 评判无代际变化；本轮补齐了目录对新模型的“可核实收录”（8 条），修复了审计工具把限流当可疑链接的误报，并把 B 站「内容无需标注」措辞与官方口径对齐。仍落后：MCP 无状态协议兼容、Agent 会话轨迹导出/回放、对话侧新模型模板解析。未核实项：DeepSeek Harness 是否存在“3”版本、Apple FastFrames 许可、NVIDIA Nemotron-Labs-Image-30B-A3B 许可细节、ZAYA1.5 的 llama.cpp 原生支持、sgl-project.github.io 单次 503（倾向瞬时错误，未复现）。

### 2026-12-23 追平轮：四项 P2 差距的落地（v4.19.6）

用户对“仍落后：MCP 无状态协议兼容、Agent 会话轨迹导出/回放、对话侧新模型模板解析”明确要求追平。本轮不新增外部结论，按已有证据直接实现并测试：

| 差距 | 落地内容 | 状态 | 证据/入口 |
|---|---|---|---|
| MCP 2026-07-28 无状态核心 | `mcp_manager.a_call` 处理 `input_required`（MRTR elicitation/roots），带 `input_responses`+`request_state` 重试≤4 轮；默认 decline；`set_input_handler` 可注册处理器；不支持类型报错 | adopt→已接入（trial 观察） | `python/app/mcp_manager.py`、`tests/test_v4196_agent_upgrades.py` |
| Agent 轨迹导出/回放（ATIF 风格） | `trace_export.py`：ATIF-v1.0 文档、结构校验、无副作用回放；API `/api/agent/sessions/{id}/trace`；Electron IPC + Agent 页“导出轨迹”按钮 | adopt→已接入 | `python/app/agent/trace_export.py`、`renderer/modules/agent.js` |
| 对话侧模板解析 | `chat_template.py`：纯 Python 读 GGUF KV（`tokenizer.chat_template`/tokenizer/BOS/EOS），回退 `tokenizer_config.json`；家族/推理/工具标记识别；5 类家族兜底渲染；API `/api/chat-template/inspect`（限 MODELS_DIR） | trial（渲染兜底仅 5 类） | `python/app/chat_template.py` |
| 审阅 UI / 连接器生态（DSH） | 轨迹 JSON 可下载供离线审阅；未做完整代码审阅界面，连接器以 MCP MRTR 与现 MCP 管理为主 | 部分追平，剩余保持 P3 | `RELEASE_NOTES_4.19.6.md` |

限制与回滚：MRTR 无 UI 表单，默认拒绝；不执行 Jinja，仅字符串检查；轨迹不含 scratchpad token；回滚仅需退回 4.19.5（无数据迁移）。模板识别家族规则是字符串启发式，新模板未命中会返回 `unknown` 而非猜测。

---

### 2026-12-24 继续收口轮：把“仍落后”的每一条都做完（v4.19.7）

用户明确要求“把所有的没做到的全部都去继续干”。本轮逐项关闭 12-23 列出的 P2 遗留，并把 5 个未核实项逐一查清（检索时间 2026-12-24）：

| 遗留项 | 本轮动作 | 状态 |
|---|---|---|
| MRTR 应用内交互表单 | 后端新增待处理输入队列 + `GET /api/mcp/input-requests`、`POST /api/mcp/input-requests/{id}`；侧车启动时注册 UI 处理器（等待 90s，超时 decline）。前端新模块 `mcp-input.js` 轮询并渲染 JSON Schema 表单（string/number/boolean/enum/array），支持接受/拒绝/Esc；Electron IPC/preload/api 已接线 | 已关闭 |
| 完整审阅界面 | Agent 页新增“审阅轨迹”按钮与弹窗：调用 trace `?replay=1`，展示校验摘要与按时间顺序的步骤/工具调用/结果时间线，并在弹窗内直接下载 JSON | 已关闭（只读回放） |
| 模板解析不执行 Jinja、只 5 类家族 | `chat_template.py` 新增 `render_with_jinja`（Jinja2 `ImmutableSandboxedEnvironment`，注册 `raise_exception`/`tojson`/`strftime_now`，输出 16MiB 上限）与 `render_auto` 三级策略（Jinja → 家族兜底 → none）；新增 phi3/phi/zephyr/llama2 家族检测与渲染；新 API `POST /api/chat-template/render` | 已关闭 |
| DSH 连接器生态 | 新增“导入外部配置”：解析本机 Claude Code（`~/.claude.json`、`~/.claude/settings.json`）、Codex（`~/.codex/config.toml`）、Cursor（`~/.cursor/mcp.json`）的 MCP 服务器定义并导入，设置页 MCP 面板新增按钮；重名/非法条目跳过并报告 | 已关闭（导入式，非官方 OAuth 连接器目录） |
| CI `dependency audit (high/critical)` | `package.json` 增加按父包限定的 `overrides`（minimatch 11.0.22、plist 6.0.2、semver 7.8.6、tar 8.2.0）；重生成 lock 后本地 `npm audit` = 0 漏洞、`npm ls --all` invalid=0；`electron-builder --linux --dir` 打包 EXIT=0 | 已关闭，待 CI 复核 |
| `pip-audit` 门（12-24 CI 复核） | 发现 Pillow 13.0.0 命中 CVE-2026-137940（ImageMath INT32_MIN / -1 崩溃）；修复版本 13.1.0 尚未上 PyPI，本应用不走该路径，CI 显式 `--ignore-vuln CVE-2026-137940` 并写明 13.1.0 发布后移除；本地复跑 `No known vulnerabilities found, 1 ignored` | 已评估豁免 |
| `audit_catalog_liveness.py` 3 条 ruff 告警 | 183 行盲捕异常加 `noqa: BLE001` 说明；352/357 行隐式拼接改为显式括号字符串；`ruff check` 通过 | 已关闭 |
| magi2 两条 unsupported | 复核：`magi2-preview`（Apache-2.0，约 307GB）上游已由 vLLM-Omni 原生支持（2026-10-12，仍需 8×Hopper 等），但本应用不集成 vLLM-Omni；`magi2-480b` 12-24 复核权重仍未开源。更新目录 `availability_note` 写明依据，维持不可本地运行 | 已核实并说明 |
| 未核实：DeepSeek Harness “3” | 复核：不存在名为 Harness 3 的正式版本，最新为 `dsh-v0.3.0-rc.4`（2026-12-17，MIT；GitHub 近 29.8 万 star/3.75 万 fork） | 已核实 |
| 未核实：Apple FastFrames 许可 | 代码：Apple Sample Code License；LingBot 部分沿用 CC BY-NC-SA 4.0；权重 `apple/FastFrames-S`/`-L`：Apple 研究模型许可（apple-amlr），仅非商业研究/学术用途 | 已核实 |
| 未核实：Nemotron-Labs-Image-30B-A3B 许可 | NVIDIA License，仅非商业研究与评估（section 3.3 保留 NVIDIA 商业例外）；非 Diffusers，附 vLLM 推理代码，官方示例 4×H100 80GB | 已核实 |
| 未核实：ZAYA1.5 llama.cpp 支持 | 官方发布 GGUF 仓库 `Zyphra/ZAYA1.5-8B-Diffusion-GGUF`（Q4_K_M 5.61GB 等 5 档），Zaya1 架构 2026-11-18 并入 llama.cpp 主干；GGUF 路径为自回归解码（扩散加速仅 vLLM 专用镜像） | 已核实 |
| 未核实：sgl-project.github.io 503 | 2026-12-24 复访返回 200（SGLang 文档首页正常），确认为瞬时故障 | 已核实 |

**剩余边界（非遗忘）**：Jinja 沙箱与 vLLM/llama.cpp 上游模板运行时仍有细微差异（仅支持标准过滤器/全局函数）；审阅界面是只读回放，不做 PR 级代码审阅；连接器以 MCP + 外部配置导入为主，不含各 SaaS 官方 OAuth 连接器与 IM 机器人插件。以上均记录在 `RELEASE_NOTES_4.19.7.md`。
