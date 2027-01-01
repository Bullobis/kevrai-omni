# Kevrai Omni 4.20.0

本版是 **轻量安装包** 的第一个正式版本：安装包不再内置约 366 MB 的 PyInstaller sidecar，改为首次启动时按平台下载、校验并安装运行环境；后续应用更新只要 `kevraiSidecarRuntime` 版本不变就直接复用本地运行环境，不再重复下载。同时补齐了下载断点续传、国内 CDN 加速、自动更新元数据和引导页视觉统一。

## 重点变化

### 1. 轻量安装包 + 首次启动下载运行环境
- `electron-builder.yml` 的 `extraResources` 移除 `python/dist/sidecar`；默认安装包只包含 Electron、渲染层、模型目录和 sidecar 源码。
- `package.json` 新增 `kevraiSidecarRuntime`（本版为 `4.19.9`），把应用版本和运行环境版本解耦。
- 运行环境安装到 `<userData>/runtimes/sidecar/<runtimeVersion>/<platform>-<arch>/`，应用更新不会清空 `userData`。
- 新增纯 Node 模块 `electron/sidecar-runtime.js`：平台键、清单候选、资产选择、tar 路径穿越校验、SHA256、解压目录定位。
- 打包版启动时如果没有内置或已托管的运行环境，直接进入应用内引导页，不再等待系统 Python 探测超时。

### 2. 下载可靠性与国内网络优化
- 清单获取改为 GitHub / gh-proxy / ghproxy **并行竞速**，谁先返回有效清单就用谁，避免 GitHub 超时拖慢首次启动。
- 下载支持 **HTTP Range 断点续传**：未完成压缩包保存在 `<userData>/runtimes/sidecar/.downloads/`，切换镜像或重启应用后都能继续下载。
- 每个来源失败最多自动重试 2 次，再回退下一个来源；所有来源共用同一份 `sha256` 和文件大小校验。
- 下载前检查剩余磁盘空间，空间不足时直接给出需要/剩余 MB，不会下完 157 MB 才在解压阶段失败。
- 引导页显示已下载大小、MB/s、剩余时间和所需运行环境版本；进度日志限制到约每秒 4 次，避免上万条刷屏。
- 支持稳定豆包短链 `https://aka.doubaocdn.com/s/...`：短链 302 跳转到动态签名的 `byteimg.com` 地址，下载白名单加入 `doubaocdn.com` 与 `byteimg.com`，并支持在清单中用 `urls` 配置国内 CDN 优先、GitHub 兜底。
- 新增 `runtime-mirrors.json` 与 `scripts/package_runtime.py`：release 工作流生成 `sidecar-manifest.json` 时自动注入国内镜像；标记 `canonical` 的镜像文件经大小/SHA256 校验后直接作为 Release 运行环境资产，保证清单校验值与 CDN 文件一致。

### 3. 自动更新修复
- macOS 构建目标增加 `zip`，满足 electron-updater / Squirrel.Mac 对 zip 更新的要求；macOS artifact 文件名带 `mac` 架构，避免与 Windows zip 重名。
- CI 将两个 macOS 架构的 `latest-mac.yml` 合并为单个 feed，`files[]` 同时包含 dmg 与 zip 条目。
- `latest.yml` / `latest-linux.yml` / `latest-mac.yml` 与 `.blockmap` 随 Release 一起发布；Linux AppImage 支持应用内更新，`.deb` 仍不支持应用内更新。

### 4. 引导页与发布流程
- `renderer/bootstrap.html` / `bootstrap.js` 改为与主界面一致的中性平静风格：去除蓝紫渐变、渐变按钮和渐变进度条，支持浅色/深色与 `prefers-reduced-motion`。
- 运行环境未安装时隐藏“重试启动”按钮，避免点击后才报“仍失败”。
- `scripts/build_linux.sh` 只清理 Linux 产物，不再误删 `build/output` 里的 Windows 安装包。
- `scripts/release.sh` 默认停用旧的本地发布流程，防止上传缺少四平台 runtime 与 `sidecar-manifest.json` 的 Release；正式发布统一走 `.github/workflows/release.yml`。
- 新增 `docs/RUNTIME_DOWNLOAD.md`，记录运行环境路径、版本复用、镜像配置与离线包思路。

## 升级说明

- **从 4.19.x 升级到 4.20.0**：这是首个轻量安装包，首次启动会下载一次对应平台的运行环境（约 85–165 MB，因平台而异）；下载完成后即可正常使用。
- **从 4.20.0 升级到后续版本**：只要 `kevraiSidecarRuntime` 仍为 `4.19.9`，直接复用已安装的运行环境，不重复下载。
- 数据目录（模型、引擎、会话 SQLite、MCP 配置、设置）无破坏性变更。

## 已知限制

- macOS 安装包仍未签名/公证，Squirrel.Mac 应用内自动更新的实际可用性依赖后续签名流程。
- Windows 未签名安装包首次运行时可能触发 SmartScreen 提示。
- Linux `.deb` 不支持应用内自动更新，AppImage 支持。
- 首次启动下载依赖 GitHub / 国内镜像网络；全部镜像不可用时需检查网络后重试，已下载部分支持断点续传。

## 验证方式

- `npm run test:python`、`npm run test:js`、`npm run test:electron`、`npm run test:renderer`
- `electron/__tests__/download-resume.test.js` 覆盖 Range 解析、续传计划与进度文本
- `python/tests/test_ui_calm.py` 覆盖引导页平静主题与重试按钮显隐
- Linux 实机端到端：本地 HTTPS feed 首次启动下载 157 MB → SHA256 校验 → 解压 → 启动 sidecar → 进入主界面；预置 10 MB 半成品文件后验证服务端收到 `Range` 请求并返回 `206` 续传成功
- 豆包短链实测：`scripts/package_runtime.py` 从豆包短链下载并校验通过，生成含 `urls` 的 `runtime-entry.json`
- 正式发布由 GitHub Actions `release` 工作流构建 Windows / Linux / macOS 安装包、运行环境压缩包与 `sidecar-manifest.json`
