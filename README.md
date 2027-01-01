# Kevrai Omni

> **官网：** <https://kevrai.dpdns.org/> · <https://kevrai-omni.pages.dev/> · **当前源码版本：v4.20.0** · 一键本地 AI 工作站：LLM / TTS / 图像 / 视频 / 3D / 音频 / 超分辨率 / 音乐 / 音源分离 / ASR，多引擎（llama.cpp + MNN + vLLM + ComfyUI），硬件感知推荐，内置 LTX-2.5 视频、Agent 助手、知识库与超级搜索。
>
> v4.20.0 已发布 Linux（deb / AppImage）、macOS（arm64 / x64 dmg / zip）和 Windows（x64 exe / zip）轻量安装包：<https://github.com/Bullobis/kevrai-omni/releases/tag/v4.20.0>。安装包不再内置约 366 MB 的 PyInstaller sidecar，首次启动按平台下载并校验 4.19.9 运行环境（Windows 约 118 MB、Linux 约 165 MB、macOS 约 89–95 MB），提供豆包 CDN 优先源与 GitHub 兜底、HTTP Range 断点续传和并行清单竞速；后续应用更新只要运行环境版本不变就直接复用本地文件。完整说明见 [RELEASE_NOTES_4.20.0.md](RELEASE_NOTES_4.20.0.md)。

Kevrai Omni 是一个 **Electron + 原生 HTML/CSS/JS** 的桌面应用，搭配一个本地 Python（FastAPI）sidecar 负责模型目录、下载、引擎与推理。所有数据默认落在本机，不依赖远程服务即可使用已下载的模型。

---

## 功能一览
- **模型市场**：浏览 / 搜索 / 筛选模型，支持模糊匹配、拼音式缩写、中文搜索；按分类、排序（相关度 / 热门 / 名称 / 体积）、热门开关过滤；虚拟滚动网格。
- **模型收藏与最近使用**：一键收藏模型（上限 200 个），记录最近打开的模型（上限 20 条），可在工具栏「收藏 / 最近使用」筛选。
- **本地模型管理**：从硬盘导入 GGUF / safetensors 文件或整个文件夹，也可直接把文件拖入窗口；市场下载完成后自动登记为本地模型（原地引用，不重复复制权重）。
- **运行状态**：每张模型卡会把“本地可直接运行 / 需外置引擎”如实标出；目录 273 条已全部清零 `unsupported`，不再把“能下载”当成“能跑”。
- **通用本地推理**：Transformers 因果语言模型目录可直接对话，Diffusers 管线目录可直接出图、出视频、出音频；llama.cpp / MNN / vLLM / SGLang / ComfyUI / ONNX 等仍按各自入口接入。
- **GGUF 仓库**：列出所有可用 GGUF 量化文件，按需单独下载，由 llama.cpp 或 MNN 加载。
- **KV 缓存 SSD 分层**：把长上下文会话的 KV 快照写到本地 SSD，模型重启或切回会话时先恢复再推理，跳过重复预填充；支持 q8_0 / q4_0 量化、4 KiB 块计量、LRU 淘汰与命中统计。思路来自 MiniMax 开源的 MFlashKV，落地的是桌面端可移植子集（见 [docs/KV_CACHE_SSD.md](./docs/KV_CACHE_SSD.md)）。
- **AI 引擎管理**：llama.cpp 等引擎按需下载、安装 / 卸载 / 检查更新，已装自动跳过。
- **MNN 推理**：MNN 引擎页提供模型市场、下载、加载与对话。
- **硬件检测与推荐**：自动探测 CPU / 内存 / 磁盘 / GPU（nvidia-smi / rocm-smi / npu-smi / system_profiler），据此推荐合适的模型与量化档。
- **LLM 对话**：llama.cpp / MNN / vLLM / SGLang / Ollama / MLX 多后端，支持流式输出、参数预设与多模型对比回答。
- **LTX-2.5 视频生成**：文生视频 / 图生视频，质量预设、宽高 / 帧数 / FPS / 步数 / CFG / 种子可调，MP4 / GIF 输出，任务进度与结果画廊。
- **ComfyUI 图像生成**：接入本地 ComfyUI，支持文生图 / 图生图，含流式 WebSocket（逐帧采样进度）、模板预设与历史画廊。
- **3D 生成**：Hunyuan3D / TRELLIS / TripoSR / Direct3D-S2 / TripoSG / PartCrafter 等引擎，支持图像 / 文本生成 3D 模型，导出 PLY / GLB。
- **Sculta 参数化建模**：接入 GPL-3.0 开源无头建模引擎 Sculta（`/api/sculta/*` + 3D 页卡片），按脚本做水密 CSG、lint 与四视图 PNG / SVG 工程图，导出 GLB / STL / OBJ / STEP / 3MF（见 [docs/SCULTA.md](./docs/SCULTA.md)）。
- **开源平替实验室**：Panoramax 开放街景（实时拉取、不预置图片、选中后可下载）、DA3 单图/1–6 图融合点云与 PLY 导出、点云第三人称漫游（WASD/Shift/鼠标）、文字描述的程序化角色，以及骨骼角色舞台（GLB/FBX + AnimationMixer + 第三人称 WASD；HY-World 2.0 / Hunyuan3D / UniRig / HY-Motion 只做真实环境探测，未装就明说）、播客/听力音频工坊、BFS 贪吃蛇与海龟汤主持；世界模型雷达只列真实仓库、许可证与显存门槛。
- **音乐生成**：ComfyUI-FL-MiniMaxMusic3，支持文本生成音乐，多模板与参数预设。
- **TTS 语音合成**：Piper / Kokoro / Fish-Speech / F5-TTS / CosyVoice / Spark-TTS / Chatterbox / IndexTTS / GPT-SoVITS / Ming-3.0（MNN），以及 MOSS-TTS / dots.tts / VoxCPM2 / Qwen3-TTS / Orpheus 专用适配器；支持声音克隆、语气控制。
- **音源分离**：Demucs 人声 / 伴奏分离。
- **语音转写（ASR）**：faster-whisper 本地转写。
- **超分辨率**：Real-ESRGAN / APISR / SUPIR 等图像增强。
- **AI Agent 助手**：通用 ReAct 助手面板，内置技能（含短剧工坊），技能可从本地目录 / zip / git 导入并启停。
- **自验证择优（可选，默认关闭）**：移植斯坦福 MIT 开源的 LLM-as-a-Verifier——同一任务的 N 条候选轨迹用同模型 A–T 20 级 logprob 细粒度打分 + 概率枢轴锦标赛选最优；开启后速度更慢、token 消耗更大，可随时关闭（见 [docs/VERIFIER.md](./docs/VERIFIER.md)）。
- **知识库**：本地 RAG 问答，支持文档（PDF / DOCX / TXT）导入、向量化检索与流式回答。
- **超级搜索**：跨 HuggingFace / 魔搭 / GitHub 多源搜索模型，国内镜像自动切换。
- **ClawdChat 集成**：接入 ClawdChat Agent 社交网络，支持发帖 / 评论 / 私信等。
- **环境管理**：应用内检测缺失的 Python 依赖 / 引擎，缺什么装什么；离线 / 多源镜像支持。
- **WebDAV 备份**：设置 / 收藏等数据可备份到 WebDAV 并一键恢复。
- **命令面板**（Ctrl/⌘+K）：模糊搜索并执行任意操作，最近使用的命令置顶。
- **快捷键速查**（Ctrl/⌘+/）：应用内随时查看全部快捷键。
- **深色 / 浅色 / 跟随系统主题**：`<html data-theme>` 即时切换。
- **设置中心**：模型 / 引擎目录、主题、硬件加速、遥测、下载主机白名单、HuggingFace / 魔搭 Token。
- **Toast 通知**：右上角消息栈（成功 / 警告 / 错误 / 信息），自动消失、悬停暂停。
- **空状态引导与首次上手**：每个可空视图有统一空状态；首次启动三步引导（装引擎 → 下模型 → 生成）。
- **自动更新**：基于 electron-updater，检查 → 下载进度 → 重启安装。
- **中英双语**：界面文案支持中文 / 英文切换（命令面板内可一键切换）。

## 安装与运行

### 从发行包运行

不需要预装 Python。新版本采用轻量安装包：首次启动会自动下载、校验并安装对应平台的 sidecar 运行环境，之后应用更新只要 `kevraiSidecarRuntime` 版本没变就直接复用，不会重复下载。旧版安装包仍内置完整运行时，可直接使用。

### 从源码运行

前置：Node.js 22+、Python 3.11+（详见 [docs/DEVELOPMENT.md](./docs/DEVELOPMENT.md)）。

```bash
# 1. 安装前端依赖
npm install

# 2.（可选）安装 Python sidecar 依赖；不装时由应用内「环境管理」引导
cd python && pip install -r requirements.txt && cd ..

# 3. 启动
npm start
```

常用 npm 脚本（来自 `package.json`）：

| 命令 | 作用 |
|---|---|
| `npm start` | 启动应用（Electron） |
| `npm run dev` | 启动并打开 DevTools、开启渲染日志 |
| `npm run test:js` | 对 `electron/*.js`、`renderer/*.js`、`renderer/modules/*.js` 逐个做 `node --check` 语法检查 |
| `npm run test:renderer` | 运行渲染层单元测试（`node --test renderer/__tests__/*.test.js`） |
| `npm run test:python` | 运行 Python sidecar 测试（pytest） |
| `npm run test:smoke` | 端到端冒烟脚本（拉起 sidecar、打关键接口） |
| `npm run build:win` / `build:linux` / `build:mac` | 分别打包对应平台（三平台完整发布由 GitHub Actions release workflow 自动完成） |

---

## 数据备份与迁移

Kevrai Omni 的用户数据分为三部分：

1. **模型、引擎与 sidecar 设置**：存放在数据根目录（data root，注意它不是 Electron 的 `userData`）。模型默认在 `<data_root>/models/`，引擎在 `<data_root>/engines/`，sidecar 的 `settings.json` 也在根目录。
   - Windows：`%APPDATA%\KevraiOmni\`
   - macOS：`~/Library/Application Support/KevraiOmni/`
   - Linux：`~/.local/share/KevraiOmni/`（或 `$XDG_DATA_HOME/KevraiOmni/`）
2. **Electron `userData`**：日志、KV 快照、工作区注册表，以及主进程的 `settings.json`（主题、窗口等偏好）保存在这里。目录名取自 `productName`（`Kevrai Omni`，带空格），因此与上面的数据根目录不是同一个文件夹。
   - Windows：`%APPDATA%\Kevrai Omni\`
   - macOS：`~/Library/Application Support/Kevrai Omni/`
   - Linux：`~/.config/Kevrai Omni/`
3. **收藏、最近使用、命令面板历史**：保存在渲染层本地存储（localStorage）中，随浏览器配置目录一起持久化。

### 打开数据目录

最快捷的方式：按 `Ctrl/⌘+K` 打开命令面板，输入「打开数据目录」并回车，应用会在系统文件管理器中定位到数据根目录。

### 迁移到另一台机器

- **完整迁移（推荐）**：把数据根目录的 `KevraiOmni` 文件夹（至少 `models/`、`engines/`、`settings.json`）和 Electron `userData` 的 `Kevrai Omni` 文件夹（至少 `settings.json`、`workspaces.json`；日志和 KV 快照可不带）复制到新机器相同位置，启动后自动识别。
- **仅迁移模型**：把 `<data_root>/models/` 目录整体拷到目标机器相同路径即可；也可在「本地模型」页把文件拖入窗口重新导入。
- **一键导出 / 导入**：通过 **设置中心 → 数据管理** 可将配置与个性化数据导出为备份文件，在新机器上导入恢复（收藏、最近使用等会一并还原）。

> 提示：卸载安装包默认**保留**上述两个用户数据目录；要彻底重置需手动删除它们（见 [docs/FAQ.md](./docs/FAQ.md)）。

---

## 国际化

- 应用内置 `zh-CN` / `en-US` 两套完整字典（各 2026 条）。设置页与命令面板均可即时切换，选择保存在本机；缺失 key 自动回退中文。
- 导航、按钮、表单、无障碍标签、空状态与错误提示都走 `data-i18n` / `t()`；英文界面不会混入中文静态文案。
- 日期与数字按当前语言格式化（`Intl.DateTimeFormat` / `NumberFormat`）。后端返回的中文错误在英文界面按模式本地化，未覆盖的错误回退为通用英文提示，原文写入控制台日志。
- 官网提供中文 `/` 与英文 `/en/` 两套静态页面，带 `hreflang`、语言切换和双语 sitemap。
- `renderer/__tests__/i18n-completeness.test.js` 校验中英 key 集合、占位符、英文残留中文与 HTML 绑定；`python/tests/test_website_i18n.py` 校验官网语言配对、`hreflang` 与站内链接。

## 快捷键
下表与 `renderer/modules/command-palette.js` 中实际注册的快捷键一一对应。Windows / Linux 用 `Ctrl`，macOS 用 `⌘`（Command）。
| 按键 | 功能 |
|---|---|
| `Ctrl/⌘ + K` | 打开 / 关闭命令面板 |
| `Ctrl/⌘ + /` | 打开快捷键速查 |
| `Ctrl/⌘ + ,` | 打开设置 |
| `Ctrl/⌘ + D` | 打开下载面板 |
| `Ctrl/⌘ + B` | 收起 / 展开侧边栏 |
| `Ctrl/⌘ + 1 … 9` | 切换到侧边栏**显示顺序**中的第 1–9 个入口 |
| `Ctrl/⌘ + 0` | 切换到侧边栏显示顺序中的第 10 个入口 |
| `Ctrl/⌘ + N` | 进入 AI Agent 并新建会话 |
| `Ctrl/⌘ + Enter` | 发送当前聚焦的输入框（Agent / 翻译 / 知识库 / 多模态） |
| `/` | 聚焦搜索框（焦点不在输入框内时） |
| `Ctrl/⌘ + F` | 聚焦搜索框并全选已有内容 |
| `↑` / `↓` | 在命令面板中选择命令 |
| `Enter` | 执行选中命令面板项 |
| `Esc` | 关闭命令面板 / 速查 / 设置 / 下载 / 更新 / 引导弹窗；在输入框中先退出输入焦点 |

### 数字键说明（`Ctrl/⌘ + 数字`）
代码里 `gotoNth()` 取的是 `.sidebar .pane-tab` 的第 N 个 DOM 元素，**不是**按功能名硬编码。侧边栏分组可折叠、入口顺序会随版本调整，因此不要把数字键当成固定的页面编号；以应用内 `Ctrl/⌘ + /` 速查表和命令面板为准。

### 全部页面（侧边栏导航，按分组）
> 数字键只覆盖侧边栏前 10 个可见入口；其余页面经侧边栏或命令面板（`Ctrl/⌘+K` 输入名称）进入。
- **开始**：模型市场、本地模型
- **创作**：LTX-2.5 视频、图片生成、3D 生成、音乐生成、本地语音合成、多模态对话、音源分离
- **感知**：语音转写、向量嵌入、知识库
- **Agent**：AI Agent、多模型对比回答、翻译
- **系统**：硬件推荐、AI 引擎、MNN 引擎、GGUF 仓库、环境管理
应用内按 `Ctrl/⌘ + /` 可随时呼出同一份速查表。
## 配置说明

设置中心（`Ctrl/⌘ + ,`）分为以下分类，选项与 `renderer/modules/settings.js` 一致：

**通用**

- 模型存储目录：下载模型的存放位置（可点「浏览…」选择文件夹）。
- 引擎目录：llama.cpp / MNN 等引擎的存放位置。
- 主题：跟随系统 / 深色 / 浅色。
- 硬件加速：自动检测 / NVIDIA / AMD / 仅 CPU。
- 启用遥测：匿名使用统计（默认关闭）。
- 本地推理 · KV 缓存（SSD）：开关、KV 量化（f16 / q8_0 / q4_0）、磁盘预算、上下文长度、清空缓存与命中率统计。仅作用于 llama.cpp GGUF。

**下载与令牌**

- 高级：编辑下载主机白名单（默认 `huggingface.co, github.com`）。
- HuggingFace Token：仅 gated（受控访问）模型需要，如 LTX-2.5；填前需先在 HF 仓库页接受许可协议。仅保存在本机。
- 魔搭 ModelScope Token：仅私有 / 受控仓库需要。

**外观**

- 主题预览说明（主题在「通用」分类中切换）。

**关于**

- 当前版本号与项目主页链接。

设置底部支持「重置默认」「预览生成等待动画」「取消 / 保存」。

---

## 文档

- 开发环境搭建与命令：[docs/DEVELOPMENT.md](./docs/DEVELOPMENT.md)
- 常见问题（含数据备份 / 迁移）：[docs/FAQ.md](./docs/FAQ.md)
- 故障排查：[docs/TROUBLESHOOTING.md](./docs/TROUBLESHOOTING.md)
- 系统架构：[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)
- API 参考：[docs/API.md](./docs/API.md)
- KV 缓存 SSD 分层（MFlashKV 对照与实测）：[docs/KV_CACHE_SSD.md](./docs/KV_CACHE_SSD.md)

## 许可

见 LICENSE 文件。
