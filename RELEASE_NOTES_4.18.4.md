# Kevrai Omni v4.18.4

> 2026-12-02。Linux AppImage/deb、Windows NSIS 安装器 + 便携 zip、macOS dmg（x64 + arm64）由 GitHub Actions 原生构建。安装包内置冻结 sidecar 与 pip-runner。

## 重点变化

- **下载源按实测速度和延迟选择**：引擎资产不再按候选顺序碰运气。下载前并发探测 github.com 与 gh-proxy.com / ghfast.top / ghproxy.net，测量首字节延迟和前 512 KiB 吞吐，按 0.7×速度 + 0.3×延迟排序，慢源站不会再因为「反正能连上」长期占住下载。`KEVRAI_ENGINE_SPEED_PROBE=0` 可关闭。
- **GitHub 镜像覆盖更完整**：release 资产新增 `ghproxy.net`；release 页面解析在 api.github.com 限流时可走镜像；源码引擎的 `git clone` 支持 `gh-proxy.com` smart HTTP 回退。
- **自动更新修复与增强**：更新源同样并发测速选源，优先走可达镜像；启动 20 秒后静默检查、每 6 小时复查，发现新版只在标题栏加圆点，不弹窗、不自动下载；手动检查会合并在途请求而不是返回 busy；某个镜像下载失败会自动换下一个；deb 版明确提示改用安装包，不再抛 `APPIMAGE env is not defined`。
- **版本号 IPC 修正**：`getAppVersion()` 原来会触发一次完整联网更新检查，现在直接返回本地版本（实测 10 ms 级）。

## 引擎与运行时修复

- **Ollama 不再被当作 llama.cpp 之外的第二引擎**：GGUF 只列 `llama.cpp`；Ollama 在引擎说明中明确为「本地 LLM 服务与管理器，推理内核为 llama.cpp/ggml」。
- **多引擎依赖隔离**：所有 runtime 启动前收敛 `sys.path`，避免 httpx/httpcore 等共享包版本串台；为旧版 httpcore2 打 SSL context 兼容补丁。
- **引擎安装落库**：`ensure_engine` 成功后写 manifest，启动时对账 `status.json` 与 `engines/pip-*`，llama.cpp、MNN、Faster Whisper、sentence-transformers、Demucs、Piper、RapidOCR 不再显示「已装但未记录」。
- **ASR VAD 自动降级**：onnxruntime VAD 不可用时自动 `vad_filter=False` 重试，响应带 `vad_fallback`。
- **OCR 冻结版修复**：sidecar 显式收集 `numpy.core.multiarray`，安装包内 OCR 不再报 `No module named 'numpy.core.multiarray'`；rapidocr 依赖固定 `numpy<2`。
- **GGUF 启动参数**：llama-server 加 `--jinja -c 4096`，失败时输出完整 stderr 尾部。
- **MNN 目录校验**：要求 `llm_config.json` / `llm.mnn` / `llm.mnn.weight`，删除错误目录条目；翻译接口可直接使用已加载的 MNN 大脑。
- **Agent 防循环**：同一发现类工具连续 3 次纠正、5 次终止，小模型复杂任务不再无限 `search_models`。

## 验证

- Python 全量：**2849 passed，7 warnings，0 failed**（786 秒）。
- JS 语法检查 75 个文件通过；renderer 全量 **475 pass，0 fail**（550 秒）。
- 实机：7 个引擎已安装状态正确；GGUF 真实拉起并通过健康检查；翻译、MNN 加载、冻结 OCR、ASR 均有真实响应。
- 下载选源实机：llama.cpp b12870 四候选测速（直连 418 KB/s / gh-proxy 257 KB/s / ghproxy.net 6 KB/s），按综合分正确排序。
- 自动更新实机：强制 `gh-proxy.com` feed 返回「已是最新版本」；deb 环境显示明确不支持提示。

## 已知限制

- 本机无 GPU、3.9 GiB 内存，视频/3D/音乐/多模态的 torch、diffusers、transformers 依赖未做真实推理验收。
- Windows 与 macOS 安装包由 GitHub Actions 构建，未在本机实机运行。
- deb 不支持应用内自更新，需下载新安装包；AppImage 支持。
