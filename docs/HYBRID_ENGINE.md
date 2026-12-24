# hybrid-engine × Kevrai：把两层结合变成可测的一件事

2026-12-14 起，Kevrai 接入 [hybrid-engine](https://github.com/Bullobis/hybrid-engine)
（MIT），接在已有的 Magnitude 卡片之后。**2026-12-15 该仓库发布 v1.0.0：从公式仿真变成真引擎**；
**2026-12-16 的 v1.1.0 又接入了真模型 Qwen2.5-0.5B-Instruct 与 OpenAI 兼容服务**；
**2026-12-18 的 v1.2.0 修掉 float64 泄漏并把 KV 缓存预分配到 `max_pos`、真逐 token SSE、
prompt-lookup 投机解码与 `ContextLengthError` 一并接入**；
**2026-12-19 的 v1.3.0–v1.5.0 又把 AVX-512 C 内核、Qwen3.5-0.8B（文本+图像）、Whisper 转写、
Piper 语音合成、sd-turbo 文生图接进同一个仓库**；**2026-12-23 的 v1.6.0–v1.10.0 加上两个 35B MoE 文本运行时
（Qwen3.5-35B-A3B / Qwen4-35B-A3B）、AVX2/NEON 内核、Q4×Q8 激活量化、MTP 投机与 MoE 的 OpenAI serve**，
Kevrai 已全部接入（35B 权重需自备）。这一页讲两半：

| 半 | 目录 | 它是什么 | 本项目怎么用 |
| --- | --- | --- | --- |
| 真引擎 · 字符级 | `runtime/engine.py` | 真权重点盘、真 `pread`、int8 反量化、token 循环、投机回滚 | 选 `tiny_moe.hbe` →「生成」「同机基准」按钮，**真出 token** |
| 真引擎 · Qwen 对话（v1.1.0） | `runtime/qwen.py` | Qwen2.5-0.5B-Instruct 手写 numpy 前向（GQA / RoPE / SwiGLU / KV 缓存） | 选 `qwen05b.hbe` →「对话（Qwen）」按钮，**真模型回答** |
| OpenAI 兼容服务（v1.1.0） | `runtime/serve.py` | 把 Qwen 暴露成 `/v1/models`、`/v1/chat/completions`（含 SSE） | 卡片底部的「检测服务 / 设为外部运行时」 |
| Qwen3.5 对话（v1.4.0） | `runtime/q35/` | Qwen3.5-0.8B：18 层 Gated DeltaNet + 6 层 GQA + 12 层视觉塔，文本+图像 | 选 `qwen35-q8.hbe` →「对话」按钮，**真模型回答** |
| 语音转文字（v1.5.0） | `runtime/whisper/` | Whisper-tiny，log-mel + 编码器/解码器全手写 | 卡片「语音转文字」区，选音频 →「开始转写」 |
| 语音合成（v1.5.0） | `runtime/tts/` | Piper VITS（espeak 音素 + onnxruntime），zh / en 音色 | 卡片「语音合成」区，填文本 →「合成语音」 |
| 文生图（v1.5.0） | `runtime/diffusion/` | sd-turbo（CLIP ViT-L + UNet + VAE 全 numpy） | 卡片「文生图」区，填提示词 →「生成图片」 |
| Qwen3.5-35B-A3B（v1.6.0） | `runtime/q35moe/` | 官方 GPTQ-Int4（24.5 GB，14 分片原地 mmap），2 核 / 4 GB 约 0.30 tok/s | 卡片「35B MoE」区，权重就绪后选引擎 →「35B MoE 对话」 |
| Qwen4-35B-A3B（v1.7.0） | `runtime/qwen4moe/` | 社区 GPTQ-Int4（66.95 GB，20 分片原地 mmap；`--act8` / `--mtp` 默认关） | 同上；仅 Qwen4 显示激活量化与 MTP 输入 |
| 35B 内核（v1.8.0–v1.10.0） | `runtime/csrc/q35moe_kernels.cpp` | C++17 按需编译：AVX-512 / AVX2+FMA / ARM64 NEON / 标量；无编译器回退 numpy | `status.features.kernels/avx2/neon/prefetch` 源码级探测 |
| 策略仿真 | `hybrid_engine/` | 用公式代替硬件的调度仿真 | 「运行仿真」「扫 K×W」「容量→预览」 |

**两半的 tok/s 不可互相引用**：真引擎是 3 层 / 8 专家 / 2.6 M 参数的字符级模型，
仿真是 62 层 / 256 专家 / 230 B 的形态估算。前者回答「能不能跑、跑多快」，后者回答「这套调度成不成立」。

## v1.2.0 接入要点（2026-12-18）

- `qwen.py` 的 `Qwen2(path, dev_layers=4, max_pos=2048, embed_fp32=True)` 新增 `max_pos`
  （KV 预分配上限，超长会抛 `ContextLengthError`）；`generate(..., lookup=N)` 开启
  prompt-lookup 投机解码（仅贪心 `temperature=0` 有效，返回 `spec_rounds/spec_drafted/spec_accepted`）。
  `hybrid_runtime.py` 用 `inspect.signature` 自动兼容 v1.1 / v1.2 的签名：旧引擎不传新参数，
  新引擎按 `max_pos`（256–8192，默认 2048）与 `lookup`（0–8，默认 0）传入。
- `status.features` 增加 `kv_cache` / `stream` / `lookup` / `max_pos` 四个源码级特征，卡片底部
  逐项显示；`status.note` 与 `chat()` 的 `note` 均标明 v1.2.0。
- 超长上下文返回可读错误：`{"ok": false, "code": "context_length", "prompt_tokens": N,
  "max_pos": M, "error": "上下文超过上限…请缩短对话或把 max_pos 调大后重试"}`，前端直接展示。
- 前端引擎页 hybrid 卡片新增 **上下文上限（max_pos）** 与 **lookup 投机解码** 两个输入
  （仅 Qwen 对话模式可见）；实测 2 核 4 GB 机器上 `dev_layers=24` 从 v1.1.0 的约 1 tok/s
  提升到约 12 tok/s（RSS ≈ 2.3 GB），因此低内存机的默认驻留层数恢复为 24。
- 本机实测（`qwen05b.hbe`，2 核 4 GB）：`dev_layers=8 / max_pos=1024 / lookup=4` 回答「2」，
  prefill 1.99 s；`dev_layers=24 / max_pos=512` 12.1 tok/s；prompt 419 tokens 超过
  `max_pos=256` 时返回 `code=context_length` 可读错误。

## v1.3.0–v1.5.0 接入要点（2026-12-19）

- `status.features` 再增 5 个源码级特征：`fast`（`runtime/fastgemv.py`，AVX-512 C 内核，首次自动
  gcc 编译，失败静默回退 numpy）、`q35`（`runtime/q35/model.py`）、`whisper`（`runtime/whisper/model.py`）、
  `tts`（`runtime/tts/piper.py`）、`diffusion`（`runtime/diffusion/pipeline.py`），共 12 项，卡片底部逐项显示。
- `status.modalities` 给出每种模态**现在是否真能跑**：`asr` 要 `models/whisper-tiny.hbe`、`tts` 要
  `models/voices/<lang>/*.onnx(.json)`、`image` 要 `models/sd-turbo/{model_index.json,unet/}`、
  `qwen35` 要 `qwen35-*.hbe` + `qwen35.chat_template.jinja`；缺什么就在 `reason` 写明，前端按钮禁用并悬停显示原因。
- **模型分类**：`list_models` 每项新增 `kind`（`char | chat | qwen35 | asr`）、`asr`、`multimodal`；
  `qwen35-q8.hbe` / `whisper-tiny.hbe` 自动找家族词表 `qwen35.tokenizer.json` / `whisper.tokenizer.json`；
  排序为「可用 → 非 draft → 对话/多模态 → 非 q4 → 含 q8 → 大文件优先」。
- **分派**：`chat()` 遇 `qwen35` 走 `runtime.q35.cli.Q35Chat` 驱动（`n` ≤ 96，`temp` ≤ 2，`backend=auto|fast|numpy`，
  多轮历史拍平为「用户：/助手：」文本），遇 `whisper` 明确拒绝并指向语音转文字；`generate()`/`bench()`
  对对话/ASR 容器给出可读错误而不是「缺少 .tok.json」。
- **新增接口**：`POST /api/hybrid/transcribe`（base64 或 data URI 音频，≤ 25 MB，`--json` 解析）、
  `POST /api/hybrid/tts`（文本经 stdin，`-lang zh|en`，语速 0.5–2.0，返回 `data:audio/wav;base64,…`）、
  `POST /api/hybrid/image`（提示词 ≤ 400 字，步数 1–4，边长 256–768 且为 64 的倍数，H W 顺序传入，
  返回 `data:image/png;base64,…`）；`HybridChatReq` 补上此前被 pydantic 丢弃的 `max_pos`/`lookup`，并新增
  `threads`/`backend`。Electron 新增 `api:hybrid:transcribe|tts|image` 三个 IPC（240s / 240s / 480s 超时）。
- **本机实测（2 核 4 GB，hybrid-engine v1.5.0 真实 checkout）**：Whisper 转写 `jfk.flac` 2.0 s 得
  “And so my fellow Americans ask not what your country can do for you…”，整请求 2.6 s；Piper zh 4.2 s 生成
  2.24 s 音频（RTF ≈ 1.7）、en 3.8 s 生成 2.04 s 音频；sd-turbo 512×512 2 步 82 s 出 PNG（540 KB）；
  `qwen35-q8.hbe` 17 提示 token / 43 生成 token，prefill 4.6 s、decode 5.2 tok/s（backend=fast），
  整请求 14 s。**上游 `runtime/serve.py` 的 `--engine q35` 目前尚无 `/v1/audio/*`、`/v1/images/generations` 端点**，
  因此这三种模态在 Kevrai 侧只走子进程 CLI。

## v1.6.0–v1.10.0 接入要点（2026-12-24）

- **能力探测**：`status.features` 再增 10 个源码级标记：`q35moe`（`runtime/q35moe/model.py`）、
  `qwen4moe`（`runtime/qwen4moe/model.py`）、`kernels`（`runtime/csrc/q35moe_kernels.cpp` 或
  `runtime/q35moe/kernels.py`）、`avx2` / `neon`（内核源码导出 `q35moe_has_avx2/neon`）、
  `prefetch`（CLI 有 `--no-prefetch`）、`act8` 与 `mtp`（仅 `qwen4moe/cli.py` 的 `--act8`/`--mtp` 或
  `qwen4moe/mtp.py`）、`weight_adaptive`（`q35moe/ckpt.py` 的 `detect_prefix`）、`serve_moe`
  （`serve.py` 含 `MoEAdapter` 且支持 `qwen4moe`）。共 22 项，卡片底部汇总显示。
- **权重发现（`status.modalities.moe35`）**：`q35moe` 找 `QWEN35MOE_DIR`，`qwen4moe` 找 `QWEN4MOE_DIR`；
  未设置时依次扫 `<checkout>/models/*` 与 `<checkout>/..` 的同级目录（引擎文档默认下载到
  `hbe_work/qwen35moe`、`hbe_work/qwen4moe`，与 `hbe_work/repo` 同级）。只认
  `config.json` + `*.safetensors` 且 `model_type` / 架构名带 `moe` 的目录，Qwen3.5-0.8B 不会被误认成 35B。
  每项返回 `available / runtime / weights / env / label / weights_gb / reason`；权重不入库、不自动下载。
- **接口**：`POST /api/hybrid/moe-chat`（`HybridMoeReq`）调 `python -m runtime.q35moe.cli` 或
  `runtime.qwen4moe.cli`，参数 `--model-dir / --prompt / -n / --temperature / --seed / --backend /
  --threads / --max-pos / --packed / --report`，`--no-prefetch`、`--act8`、`--mtp D` 按需透传
  （`act8`/`mtp` 只对 qwen4moe 生效）。上限：`n` 1–96、`threads` 1–64、`max_pos` 256–32768（默认 4096）、
  `mtp` 0–8、超时 30–840 s（默认 600 s）；`weights_dir` 可显式覆盖但必须通过同一 checkpoint 校验（字段名避开 pydantic 的 `model_` 保留前缀）。
  输出解析 CLI 的文本、`backend=... load ... | prompt ... tok prefill ... | ... tok/s (ttft ...)` 统计行、
  可选 `mtp: drafts=... accepted=a/b` 与 `memory: ... VmHWM ...` 行；返回 `real=true` 与 `stats/report/params`。
  Electron 新增 `api:hybrid:moe-chat` IPC（900 s 超时），`preload.js` / `api.js` 同名桥。
- **UI**：引擎页 hybrid 卡片新增「v1.6.0–v1.10.0 · 35B MoE（权重自备）」区：两个引擎各一枚可用/不可用
  pill 与具体路径或缺失原因；**只有至少一个引擎权重就绪时才显示对话表单**，否则不显示必然失败的按钮。
  表单含引擎选择、`n≤96`、线程数、`max_pos`、问题；选 Qwen4 时才出现 `--act8` 与 `--mtp` 输入。
- **本机实测（2 核 / 4 GB，hybrid-engine v1.10.0 真实 checkout + 真实权重，2026-12-24）**：
  - Qwen3.5-35B-A3B（`/home/user/hbe_work/qwen35moe`，24 GB）：prompt `The capital of France is`，
    15 prompt tok、prefill 55.98 s、3 new tok 16.14 s = 0.19 tok/s，`backend=cpp`，VmHWM 2512 MB，整请求 73.2 s；
  - Qwen4-35B-A3B（`/home/user/hbe_work/qwen4moe`，64 GB）：同一 prompt，27 prompt tok、prefill 62.49 s、
    3 new tok 20.74 s = 0.14 tok/s，`backend=cpp`，VmHWM 2388 MB，整请求 84.5 s。
  - 以上 tok/s 低于上游文档的 0.30 / 0.47–0.55 tok/s，原因是共享宿主机有负载；两者均只输出 3 个 token
    （思考/回答开头），不能据此评价回答质量。`--act8` / `--mtp` 只验证了参数透传与解析（单测），未做真权重对比。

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

## 真模型这一半（v1.1.0，2026-12-16）

- 新增 `runtime/qwen.py`（Qwen2 结构：14 头 / 2 组 KV 的 GQA、RoPE、SwiGLU、RMSNorm、
  KV 缓存走同一套三级层存储）、`runtime/chat.py`（ChatML + 多轮 KV 复用）、
  `runtime/convert_qwen.py`（Hugging Face 权重 → `.hbe`，`--n-layers` 可裁层）、
  `runtime/serve.py`（OpenAI 兼容服务）、`runtime/bench_qwen.py`（`dev_layers` 容量扫描）、
  `runtime/st.py`、`tests/test_qwen.py`、`Qwen实测.md`、`qwen_tier_results.json`。
- **不需要 transformers / PyTorch**：词表用 `tokenizers.Tokenizer`（7 MB 的
  `models/qwen05b.tokenizer.json` 已入 git），前向是仓库自己的 numpy 代码。
- 容器 `models/qwen05b.hbe`（720 MB，块 32 非对称 int8，embedding 用 f16）**不进 git**，15 秒本地转换：
  `python3 -m runtime.convert_qwen --src <hf_qwen_dir> --out models/qwen05b --block 32`。
- 上游 `Qwen实测.md`（2 核 4 GB）：argmax 与 Hugging Face 一致 4/4、全词表最大 logit 差 0.20–0.49、
  贪心生成 22/24 逐 token 一致；全驻留 **0.99–1.20 tok/s**；`dev_layers=4` 层流式 0.45 tok/s、
  每 token 读 504 MB；峰值 RSS 2.25–3.34 GB。**这是 0.5B 模型在 CPU 上用 numpy 跑的速度**，
  比 llama.cpp 慢一个量级以上，价值在验证「这套层存储 + 反量化在真模型上成立」。
- 本机复测（同一台 2 核 4 GB 云主机，经 Kevrai 的驱动）：`1+1等于几？只回答数字。` → `2`，
  `load 3.4 s`、`prefill 36 s`（机器同时有其它进程）、2 个 token 的生成 2.07 tok/s、24 层各读一次共 447.8 MB。
- **`runtime/__version__` 上游没 bump，仍是 `1.0.0`**。所以 `status()` 另报 `release`：取 checkout 里
  最新的 `CHANGELOG-v*.md` 文件名（本版本 → `1.1.0`），能力探测看文件是否存在
  （`runtime/qwen.py`、`runtime/serve.py`），不靠版本号猜。
- `serve.py` 的流式是 SSE，但引擎先把整段算完再按 8 字符切片发出，不是逐 token 流；
  单请求串行（`threading.Lock`）；`tools` / `n>1` 返回 400；模型 id `qwen2.5-0.5b-hbe`。
- 服务启动：`python3 -m runtime.serve --port 8080`（默认端口 8080 在本机被 caddy 占，测试用 18123）。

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

- `status()`：找 checkout、找 `python3`、读版本（`hybrid_engine.__version__` / `runtime/__version__` /
  `release` 取自 `CHANGELOG-v*.md`）、`features`（`tiny_moe` / `qwen` / `serve`）、`models`（含 `chat` 标记）、
  `chat_models`；`list_models()` 同时认 `<stem>.tok.json` 与 `<stem>.tokenizer.json`；
- `simulate()`：一次仿真，带磁盘缓存（同参数第二次点击是毫秒级）；
- `sweep()`：K × W 扫描，回答「MTP 扩窗在这里值不值」，格点上限 16；
- `derive_from_plan()`：把容量规划换算成仿真要的「每条专家记录多大、显存能放几条」；
- `recommend()`：容量 + 预览一次返回；
- `inspect_model()` / `generate()` / `bench()`：真引擎（v1.0.0）；`_param_estimate()` 认 Qwen2 形状
  （Qwen2.5-0.5B = 494.0 M）；
- `chat()`（v1.1.0）：Qwen2.5-0.5B 对话。ChatML 拼装（`<|im_start|>role\n...<|im_end|>`，
  默认 system `You are a helpful assistant.`），`n ≤ 96`、`rp` 默认 1.1、`dev_layers ≤ 64`、超时 300 s；
  返回 `text / prompt_tokens / completion_tokens / tok_per_s / prefill_s / wall_s / load_s / residency`。
  `bench()` 对聊天容器直接拒绝并提示走对话接口。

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
POST /api/hybrid/chat         # v1.1.0 Qwen2.5 / v1.4.0 Qwen3.5 对话（real=true）
POST /api/hybrid/transcribe   # v1.5.0 Whisper-tiny 转写（real=true）
POST /api/hybrid/tts          # v1.5.0 Piper VITS 合成，返回 wav data URI（real=true）
POST /api/hybrid/image        # v1.5.0 sd-turbo 文生图，返回 png data URI（real=true）
POST /api/hybrid/moe-chat     # v1.6/v1.7 35B MoE 对话（Qwen3.5/Qwen4，权重自备；real=true）
```

Electron / 渲染层：`api:hybrid:*` 13 个 IPC（simulate 180s、sweep 600s、generate/bench 180s、
chat 300s、transcribe/tts 240s、image 480s、moe-chat 900s 超时），`preload.js` 与 `api.js` 同名桥，引擎页的 hybrid 卡片
「hybrid-engine · 真模型 + 调度仿真」。卡片按所选容器切换控件：
`chat` 容器（带 `.tokenizer.json`）用「问题 / 回答 token 上限 / 驻留层数 dev_layers」和「对话（Qwen）」按钮，
字符级 MoE 用原来的「提示词 / 投机草稿 K / 驻留记录数」和「生成 / 同机基准对比」。
卡片底部是 OpenAI 兼容服务区：填 `http://127.0.0.1:8080/v1` → 「检测服务」（走已有的
`api.vllmModels`）→ 「设为外部运行时」（`api.vllmConfig({base_url, model})`，与 Magnitude 卡片同一约定；写入的是
`~/.kevrai/config/vllm.json`，即设置页「外部推理服务」那一份配置，供 OpenAI 兼容客户端使用）。
子进程被信号杀掉（如 OOM 的 SIGKILL -9）时接口返回「子进程被信号 9 终止（SIGKILL，常见原因是内存不足…）」而不是裸退出码。

## 怎么用

1. `git clone https://github.com/Bullobis/hybrid-engine.git`（或用环境变量
   `KEVRAI_HYBRID_ENGINE` 指过去），`git checkout v1.0.0` 才有 `runtime/`。
2. 引擎页 → hybrid 卡片 → 填路径 → 「记住路径」。状态会分别显示发布版本（`release`）、
   真引擎包版本与仿真层版本，以及「Qwen 对话可用 / OpenAI 兼容服务可用」。
3. **真引擎（字符级）**：选 `tiny_moe.hbe` → 填提示词 → 「生成」，看到真 token 与实测 tok/s /
   接受率 / SSD 字节；「同机基准对比」跑 resident / stream / stream+spec 三档。
3b. **真模型（Qwen，v1.1.0）**：先按上面命令在 checkout 里生成 `models/qwen05b.hbe` →
   选 `qwen05b.hbe` → 填问题 → 「对话（Qwen）」。2 核 CPU 上 96 token 要 90 秒左右，所以上限 96。
   想用 OpenAI 兼容接口：在 checkout 里 `python3 -m runtime.serve --port 8080`，再在卡片底部检测并设为外部运行时。
   35B MoE（v1.6.0+）用 `python3 -m runtime.serve --engine q35moe|qwen4moe --model <权重目录> --port 8080`
   也能得到 OpenAI 兼容接口（含 SSE）。
3c. **35B MoE（v1.6.0–v1.10.0）**：用 `python3 -m tools.download_q35moe --dest /path/to/qwen35moe`
   或 `tools/download_qwen4.py --dest /path/to/qwen4moe` 下载 GPTQ-Int4 权重（24.5 GB / 67 GB），
   设置 `QWEN35MOE_DIR` / `QWEN4MOE_DIR`、放到 `models/<目录>` 或 checkout 同级；卡片「35B MoE」区
   两枚 pill 变「可用」后填问题 →「35B MoE 对话」。2 核 / 4 GB 下一次 8 token 的回答常需 1–5 分钟。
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
- **字符级真引擎不是聊天模型**：2.6 M 参数、字符级词表 159、语料 2 MB，输出是代码片段风格。
  它证明的是「这套三级驻留 + 投机在真代码路径上能跑」，不是「能当助手」。聊天用 v1.1.0 的 Qwen 容器。
- **Qwen 容器不进 git**：720 MB 的 `models/qwen05b.hbe` 要本地从 Hugging Face 权重转换（15 秒）；
  checkout 里没有它时卡片只列出 `tiny_moe.hbe` / `draft.hbe`，`chat()` 会明确说缺 `.tokenizer.json`。
- **Qwen 在 CPU 上很慢**：约 1 tok/s（全驻留），`dev_layers` 调低还要更慢；4 GB 内存的机器上
  峰值 RSS 2.25–3.34 GB。本机（2 核 4 GB）实测：Electron + 冻结 sidecar 同时运行、`dev_layers=4` 时
  可完成对话（0.71 tok/s）；`dev_layers=24` 在 Python 全量测试同时跑其它内存重测试时被子进程 OOM 杀掉
  （退出码 -9），所以 `test_qwen_chat_if_present_answers` 改为 `dev_layers=4 / n=4`（峰值约 2.25 GB），可用内存 < 2.5 GB 时跳过并说明原因。
  4 GB 机器在 Electron 里用 Qwen 建议 `dev_layers ≤ 8`，否则可能被系统 OOM。
- **Qwen 的回答不做质量承诺**：0.5B 模型，贪心解码，22/24 token 与 Hugging Face 一致；
  错字、答非所问是模型本身，不是接入层的事。
- **真引擎的 DEVICE 层是 RAM 里的固定 arena**，不是显存；没有 GPU kernel、没有 SIMD、
  单线程 numpy。绝对 tok/s 只能和它自己比。
- **仿真仍然不代替推理**：那边得出的 W/K 只是建议，实际加载仍走 llama.cpp / Magnitude。
- **v0.2.0 结论仍待真机复核**：相图用单 seed，成立条件边界要在真实路由轨迹上验。
- 与 KV 快照的关系不变：Magnitude 管自己的 KV，llama.cpp 继续用 slot 快照，
  同一模型不同时挂两套。

## 验收

```bash
cd python
python -m pytest -q tests/test_hybrid_runtime.py        # 40 passed（有 qwen05b.hbe 且可用内存 ≥ 2.5 GB）；否则 39 passed, 1 skipped
python -m ruff check app/ tests/
python -m mypy app/hybrid_runtime.py app/main.py
cd .. && node --test renderer/__tests__/hybrid-card.test.js renderer/__tests__/i18n-completeness.test.js
```

v1.1.0 的本机真模型验证（需 `models/qwen05b.hbe`，在 `/home/user/hbe_work/repo`）：

```bash
cd python && python -c "
from app import hybrid_runtime as h
print(h.chat({'engine_dir': '/home/user/hbe_work/repo', 'prompt': '1+1等于几？只回答数字。', 'n': 8}))"
```
