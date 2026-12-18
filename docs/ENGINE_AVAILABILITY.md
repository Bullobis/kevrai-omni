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

## 本机外部服务自动发现（2026-12-18 起）

external 引擎以前只给一个要手填地址的输入框，用户并不知道服务是否在跑、在哪个端口，
于是"要用就得猜"。`python/app/external_probe.py` 按各项目的**官方默认端口**做一次
短超时（0.8 s）探测，不扫端口、不猜地址：

| 引擎 | 默认地址 | 探测路径 |
| --- | --- | --- |
| vLLM | `127.0.0.1:8000` | `/v1/models` |
| SGLang | `127.0.0.1:30000` | `/v1/models` |
| Ollama | `127.0.0.1:11434` | `/api/tags` |
| ComfyUI | `127.0.0.1:8188` | `/system_stats` |
| MLX | `127.0.0.1:8080` | `/v1/models` |
| Fish Speech | `127.0.0.1:8080` | `/v1/health` |
| GPT-SoVITS | `127.0.0.1:9880` | `/docs` |
| CosyVoice | `127.0.0.1:50000` | `/docs` |

（SGLang-Omni 没有一致的默认端口，因此不登记——宁可不猜。）

- `GET /api/engines/external-scan[?force=true]`：返回在线服务与解析到的模型名，结果缓存 20 s。
- 引擎页外部服务卡片的「扫描本机服务」按钮列出结果，点「使用」直接填入地址/模型并保存。
- 扫描到之后，引擎卡片上的「需外部服务：X」会变成「本机已检测到：X」，并给出一句
  "已在本机检测到 X：地址"的提示；external 引擎的主按钮也从「安装」改为「连接服务」
  （安装只拿源码/依赖，真正能用是连上已在跑的服务），安装降级为次按钮「安装依赖 / 源码」。
- 探测并发 8 路、单次超时 0.8 s，实测 9 个地址约 0.2 s 返回；连不上就是不报，绝不伪报。

判定表在 `availability.ENGINE_EXTRA_NATIVE`（补充非同名运行时）与
`engine_router.EXTERNAL_ENGINE_SERVICES`（外部服务名），测试
`python/tests/test_engine_availability.py` 锁定分类与 `catalog/engines.json` 的 39 个 id；
`python/tests/test_external_probe.py` 用本地假服务锁定 OpenAI/Ollama 解析、缓存与"不误报"；
`renderer/__tests__/engine-availability.test.js` 锁定标签、连接按钮与扫描链路。
