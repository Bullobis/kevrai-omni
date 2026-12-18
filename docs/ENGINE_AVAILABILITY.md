# 引擎池可用性：每个引擎到底能不能在应用内跑

模型市场卡片早已用 `python/app/availability.py` 给出 `native / external / unsupported`
三种判定；**引擎市场（`/api/engines`）此前没有**：一个引擎显示「已安装」，
点进去却发现没有端点，或只能下载不能运行。2026-12-18 起 `/api/engines` 的每条记录
多一个 `availability` 字段（`availability.describe_engine(id)`），引擎页卡片同步显示：

- **可直接运行**（`native`）：应用内有真实 HTTP 端点，卡片 tooltip 给出端点路径。
  例：`llama.cpp` `/api/engines`、`mnn` `/api/mnn/load`、`diffusers`
  `/api/multimodal/generate-image`、`faster-whisper` `/api/asr/transcribe`、
  `kokoro-engine` / `chatterbox` / `ming-tts` `/api/local/tts` 或 `/api/tts-ming/synthesize`、
  `rapidocr` `/api/ocr/recognize`、`pymupdf`（内置）、`insightface`、`onnxruntime`、
  3D 系列 `/api/3d/generate` 等（`catalog/engines.json` 39 个引擎中 26 个为 native）。
- **需外部服务**（`external`）：`vllm`、`sglang`、`sglang-omni`、`ollama`、`comfyui`、
  `comfyui-fl-minimaxmusic3`、`mlx` 与 `fish-speech`、`f5-tts`、`cosyvoice`、`spark-tts`、
  `indextts`、`gpt-sovits`（12 个）。卡片写明服务名与「应用不负责拉起该进程」，
  需按提示启动服务后，在引擎页顶部「外部推理服务」卡片填写地址（vLLM / SGLang / Ollama
  等 OpenAI 兼容服务）或在工作流中指向 ComfyUI。
- **暂不可在应用内运行**（`unsupported`）：没有适配器的条目不会伪装成 native，卡片直接提示。

判定表在 `availability.ENGINE_EXTRA_NATIVE`（补充非同名运行时）与
`engine_router.EXTERNAL_ENGINE_SERVICES`（外部服务名），测试
`python/tests/test_engine_availability.py` 锁定分类与 `catalog/engines.json` 的 39 个 id。
