# 技术雷达 · 2026-12-14

本页记录 2026-12-13 起、2026-12-14 补充的一轮外部核实。每条给出结论、证据、接入点与回滚方式。
只写能追溯到来源的内容；厂商宣传与第三方转述冲突时，以官方仓库 / 官方文档 / 许可证文件为准。

## 结论速览

| 技术 | 结论 | 许可证 | 对 Kevrai 的意义 |
| --- | --- | --- | --- |
| Magnitude 0.3.x | adopt / external | Apache-2.0 | GPU/RAM/SSD 专家分层，接超大稀疏 MoE |
| hybrid-engine 1.5.0 | adopt / 真模型 + 多模态 + 仿真 | MIT | **v1.5.0（2026-12-19）**：Whisper-tiny ASR、Piper VITS TTS（zh/en）、sd-turbo 文生图；v1.4.0：Qwen3.5-0.8B 文本+图像；v1.3.0：可选 AVX-512 C 内核（失败回退 numpy）；v1.2.0：KV 预分配 max_pos、真逐 token SSE、prompt-lookup 投机、ContextLengthError；v1.1.0 Qwen2.5-0.5B 对话 + OpenAI 兼容服务；v1.0.0 runtime/ 真引擎；仿真层保留。**Kevrai 已全部接入**（`/api/hybrid/transcribe|tts|image`，引擎页三块真模型 UI） |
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
