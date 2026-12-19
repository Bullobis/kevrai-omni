# Kevrai Omni v4.19.4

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
