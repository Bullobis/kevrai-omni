# Kevrai Omni v4.18.6

> 2026-12-05。Linux AppImage/deb、Windows NSIS 安装器 + 便携 zip、macOS dmg（x64 + arm64）由 GitHub Actions 原生构建。安装包内置冻结 sidecar 与 pip-runner。

## 重点变化

- **MNN 市场改为卡片网格**：桌面 3 列、窄屏 1 列，单卡展示名称、类型、量化、体积、内存建议、仓库与下载按钮，和主模型市场保持一致。
- **MNN 页面改为顶部子页签**：「模型市场 / 已下载 / 格式转换」一键切换，格式转换不再需要滚过市场和已下载长列表才能找到。
- **MNN 对话支持图片附件**：对话卡新增「🖼 图片」按钮、附件 chip 与移除按钮；最多 4 张，通过 Electron IPC 传到 sidecar 的 `/api/mnn/chat`。
- **Qwen3.5 全系按视觉模型标注**：核对 ModelScope 文件树后确认 Qwen3.5 各尺寸均带 `visual.mnn`；静态精选 9B / 4B 与在线目录统一显示「视觉」，不再误标为纯文本。

## 修复

- **MNN 多模态输入格式**：改用 `<img>绝对路径</img>` 纯字符串占位，不再传 `image_0` + `images` 数组。旧写法在 MNN 3.6.1 + Qwen3-VL-2B 上会 SIGSEGV，或让请求挂起超过 180 秒。
- **MNN 生成长度失控**：Qwen3.5 的 `config.json` 默认 `max_new_tokens=8192`，简单图片问题会生成数分钟。加载时通过 sidecar 自己的 `.kevrai-runtime.json` 将上限压到 512，不改用户原始配置。
- **MNN 对话 IPC 超时**：从默认 30 秒放宽到 120 秒，覆盖 2B 视觉模型在 CPU 上的正常图片编码与生成耗时。
- **ASR 语言下拉框原始 key**：首次启动时 i18n 字典尚未加载，`asr.autoDetect` 会以字面量出现在下拉框；改为渲染时取译文。
- **3D 页面初始状态占位**：首次进入时不再短暂显示带 `{miss}` 的模板文案；外部 AI 服务未启动时，连接错误改为可读提示，不再直接暴露 `ConnectError / Errno 111`。

## 实机验证

- Qwen3.5-2B（1.27GB）通过真实 MNN 链路识别 `vision-test.png`：正确读出 **KEVRAI 42**；识别数字图回答 **4**。
- Qwen3-VL-2B 对照：形状可识别，但数字曾出现幻觉，因此本档优先推荐 Qwen3.5-2B。
- MNN 页面实测：市场搜索 `Qwen3.5` 显示 13 / 182 条，静态 9B / 4B 均标「视觉」；已下载计数 9；格式转换卡片首屏可见。
- 文本对话实测返回「收到」，耗时 4.72 秒；图片问答耗时约 30 秒。

## 回归

- Python 全量：**2874 passed，0 failed**（9:13）。
- Renderer 全量：**493 passed，0 failed**。
- `ruff check python/app python/tests`、全部 Renderer/Electron JS `node --check`、`git diff --check` 均通过。
- 版本一致性：`package.json` / `pyproject.toml` / `app.__version__` 均为 `4.18.6`。

## 已知限制

- Qwen3.5-4B 权重约 2.9GB，当前 4GB 内存的测试机未加载，未伪造其运行结果。
- Qwen3.5 即使被要求「只回答、不分析」，仍可能输出一段 reasoning；现在由 512 token 上限约束，不会无限拖长。
- 图片附件只随当前轮发送；多轮历史保存的是文件名文本，后续追问不会自动重新附带原图。
- Windows 与 macOS 安装包由 GitHub Actions 构建，未在本机实机运行。
