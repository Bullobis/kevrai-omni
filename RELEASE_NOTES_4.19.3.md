# Kevrai Omni v4.19.3

> 本版为重发版（同版本号 v4.19.3，2026-12-19）：在首版 4.19.3（hybrid-engine v1.2.0、引擎可运行性、
> 本机外部服务发现）的基础上，把 **hybrid-engine 一路升到 v1.5.0**，新增 Qwen3.5-0.8B 文本+图像、
> Whisper 语音转写、Piper 语音合成、sd-turbo 文生图。初版 4.19.3 的内容保留在文末。

> 本版一件事：把 **hybrid-engine 从 v1.2.0 一路升级到 v1.5.0**，并把上游新增的
> **Qwen3.5-0.8B（文本+图像）、Whisper 语音转写、Piper 语音合成、sd-turbo 文生图** 全部接成
> 真模型、真推理、可点击的功能，而不是只显示版本号。

## 重点变化

### 1. hybrid-engine v1.3.0–v1.5.0 全量接入

上游三版新增的能力，在本版引擎页的 hybrid 卡片里全部可用：

| 能力 | 上游模块 | 在 Kevrai 里的用法 | 本机实测（2 核 4 GB） |
| --- | --- | --- | --- |
| AVX-512 C 内核 | `runtime/fastgemv.py`（v1.3.0） | 自动探测，GCC 编译失败静默退回 numpy | `qwen35-q8.hbe` backend=fast |
| Qwen3.5-0.8B 对话 | `runtime/q35/`（v1.4.0） | 模型下拉里选 `qwen35-q8.hbe` →「对话」 | 17 提示 token / 43 生成 token，prefill 4.6 s、decode 5.2 tok/s，整请求 14 s |
| Whisper-tiny 转写 | `runtime/whisper/`（v1.5.0） | 卡片「语音转文字」区，选音频 →「开始转写」 | `jfk.flac` 2.0 s 出全句，整请求 2.6 s |
| Piper VITS 语音合成 | `runtime/tts/`（v1.5.0） | 卡片「语音合成」区，zh / en 音色 | zh 4.2 s 生成 2.24 s 音频，en 3.8 s 生成 2.04 s 音频（RTF ≈ 1.7） |
| sd-turbo 文生图 | `runtime/diffusion/`（v1.5.0） | 卡片「文生图」区，2 步出图 | 512×512 2 步 82 s，PNG 540 KB |

- `status.features` 从 7 项扩到 12 项（新增 `fast` / `q35` / `whisper` / `tts` / `diffusion`），卡片底部逐项显示；
- 新增 `status.modalities`：每种模态**现在能不能真跑**、缺哪个文件就写明原因，缺模型时按钮禁用并悬停显示原因，
  不再出现"有按钮但点了报错"；
- 模型下拉按类型标注（Qwen3.5 对话 / 语音识别 / 对话 / 字符级），并自动找到家族词表
  （`qwen35.tokenizer.json`、`whisper.tokenizer.json`）；排序改为「可用 → 对话/多模态 → q8 → 大文件优先」；
- 新接口 `POST /api/hybrid/transcribe`、`POST /api/hybrid/tts`、`POST /api/hybrid/image`，
  以及 Electron IPC `api:hybrid:transcribe|tts|image` 桥接；
- 顺手修掉一个既有漏洞：`/api/hybrid/chat` 的请求模型此前没声明 `max_pos` / `lookup`，前端传来的这两个值
  会被静默丢弃；本版补上，并新增 `threads` / `backend`（`auto|fast|numpy`）；
- `chat()` 遇到 Whisper 容器会明确拒绝并指向「语音转文字」；`generate()`/`bench()` 对对话/ASR 容器
  给出可读错误，不再是「缺少 .tok.json」；
- 上游 `runtime/serve.py --engine q35` 目前仍没有音频/图像生成端点，因此这三种模态在 Kevrai 侧走子进程 CLI。

详见 `docs/HYBRID_ENGINE.md`。

## 验证

- Python 全量 **3035 passed**；渲染层 **546 passed**；Electron **23 passed**；`ruff` / `mypy` 干净；
- `docs/TECH_RADAR.md` 同步更新到 hybrid-engine 1.5.0，写明本机实测数字与上游尚未提供的端点。

---

## 首版 4.19.3 内容（hybrid-engine v1.2.0 / 引擎可运行性 / 外部服务发现）

> 本版两件事：把 **hybrid-engine 升级到 v1.2.0**（修掉 float64 泄漏后真模型从约 1 tok/s 到约 12 tok/s），
> 以及把"引擎市场里到底哪些引擎真的能跑"变成可验证的事实——不可运行的会明说，
> 需外部服务的能一键发现并连接，不再出现"装了却用不了"的沉默。

## 重点变化

### 1. hybrid-engine v1.2.0 接入

- 自动兼容上游 v1.1 / v1.2 的签名差异（用 `inspect.signature` 判断，旧引擎不传新参数）：
  新增 **上下文上限 `max_pos`**（256–8192，默认 2048，KV 缓存预分配到该长度）与
  **prompt-lookup 投机解码 `lookup`**（0–8，默认关闭，仅贪心有效）；
- `ContextLengthError` 转成可读返回：`{"ok": false, "code": "context_length", "prompt_tokens": N,
  "max_pos": M}`，前端直接提示"缩短对话或把 max_pos 调大"，不再是一段异常栈；
- `status.features` 增加 `kv_cache` / `stream` / `lookup` / `max_pos` 四项源码级探测，
  引擎卡片底部逐项显示；hybrid 卡片在 Qwen 对话模式下新增「上下文上限」「lookup 投机解码」两个输入框；
- 返回体新增 `finish_reason`、`kv_n` 与 `lookup{requested,rounds,drafted,accepted}`，能看出投机到底中了几次；
- **v1.2.0 修掉 float64 泄漏后，全驻留 24 层才算是能用的速度**：本机 2 核 4 GB 实测
  `dev_layers=24` 生成 13 token 的回答 **12.1 tok/s**（RSS ≈ 2.3 GB），而 v1.1.0 约 1 tok/s、
  峰值 3.34 GB；因此 4 GB 机器的默认驻留层数从 8 恢复为 24。

详见 `docs/HYBRID_ENGINE.md`。

### 2. 引擎市场：每个引擎都说清"能不能真跑"

- `/api/engines` 的每条记录新增 `availability`：`native`（应用内有真实端点，附端点路径）/
  `external`（需用户先启动服务，附服务名与默认地址）/ `unsupported`（当前无适配器）。
  `catalog/engines.json` 的 39 个引擎全部有明确判定：**26 个 native、13 个 external、0 个 unsupported**；
- 引擎卡片显示「可直接运行 / 需外部服务：X / 暂不可在应用内运行」，鼠标悬停可看具体端点或服务名；
- 对外部服务引擎，卡片主按钮从「安装」改成 **「连接服务」**（安装只能拿到源码/依赖，真正能用是连上已在跑的服务），
  一键跳到外部服务卡片并预填官方默认地址；安装降级为次按钮「安装依赖 / 源码」。

详见 `docs/ENGINE_AVAILABILITY.md`。

### 3. 本机外部服务自动发现

- 新增 `GET /api/engines/external-scan`：按各项目**官方默认端口**探测
  vLLM(8000) / SGLang(30000) / Ollama(11434) / ComfyUI(8188) / MLX(8080) / Fish Speech(8080) /
  GPT-SoVITS(9880) / CosyVoice(50000)，8 路并发、单次 0.8 s 超时、结果缓存 20 s；
  不扫端口、不猜地址，连不上就是不报；
- 外部服务卡片新增「扫描本机服务」：列出在线服务与解析到的模型名，点「使用」自动填地址/模型并保存；
- 扫描到之后，该引擎卡片标签变成 **「本机已检测到：X」**，并提示"点「连接服务」把它设为外部运行时即可直接使用"。

### 4. 修复与清理

- `hybrid_runtime` 的仿真层 `status.note` 与 `chat()` 的说明改为 v1.2.0 实测口径，避免继续引用 v1.1.0 的 1 tok/s 数字；
- 引擎列表在扫描成功后会自动刷新，标签不必等下次启动才更新；
- 修掉 `test_hub_license_family.py` / `test_license_family.py` 的缺失末尾换行（ruff W292）。

## 验证

- Python 全量 **3027 passed**（新增 `test_external_probe.py` 7 项、`test_engine_availability.py` 7 项）；
- Renderer **546 passed**（新增 `engine-availability.test.js` 4 项）；Electron 主进程 **23 passed**；ruff / mypy 通过；
- 真模型实测（`qwen05b.hbe`，2 核 4 GB）：`release 1.2.0`、七项特性全 True；`dev_layers=24 / max_pos=512`
  12.1 tok/s；419 tokens 输入对 `max_pos=256` 返回 `code=context_length`；
- Electron + 冻结 sidecar 实机：引擎页 39 个卡片全部带可运行性标签；用本地假 OpenAI 服务验证
  「扫描本机服务 → 检测到 vLLM(127.0.0.1:8000, 2 个模型) → 使用 → 卡片显示"已连接"、标签变"本机已检测到"」。

## 已知限制

- 外部服务的 TTS 系（Fish Speech / F5-TTS / CosyVoice / Spark-TTS / IndexTTS / GPT-SoVITS）只做发现与连接，
  应用内还没有各自的合成请求适配器——它们的 API 形态不一致，未实测的适配器不会凭猜测写进代码；
- 引擎页的 `unsupported` 分类目前为空，新增目录条目若没有适配器会落在这里并被明确标出。