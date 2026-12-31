# Kevrai Omni 4.19.9

本版是一次维护与安全轮：升级 Electron 45.8.3、把打包工具链漏洞清零、为 MCP 外部配置导入加上已知恶意包拦截、读取 GGUF 自带的采样默认值，并把 Meta Muse Glimmer 1.5 30B 加入模型目录（273 条）。同时纳入 2026-12-31 的 19 组检索与技术雷达更新。

## 重点变化

### 1. Electron 45.8.3 与工具链归零（P1）
- `electron` 由 45.8.2 升至 **45.8.3**（2026-12-30）：修复 Windows `setIgnoreMouseEvents(true, {forward:true})` 偶发假事件、`protocol.registerSource()` 跟随 asar 链接越出服务根。Chromium 156.0.8078.159 / Node 24.24.0 不变。（上游 changelog 提到的 Linux 打包瘦身未在本轮本地 `build/output/linux-unpacked` 中体现：`libvulkan.so.1`、`libffmpeg.so` 仍在，实际体积以 Release 资产为准。）
- `electron-builder` 由 26.18.0 升至 **26.18.1**，`overrides` 中 minimatch 升 11.0.31、tar 升 8.2.3、plist 升 6.0.3。
- 结果：`npm audit` **0 vulnerabilities**，`npm ls --all` **invalid=0**；4.19.7/4.19.8 记录的 minimatch 跨主版本覆盖告警随之关闭。

### 2. MCP 供应链拦截（P1 安全）
- 针对 2026-12-29 两起事件，在 `MCPManager.add_server` 持久化前扫描启动命令与全部参数：
  - 拒绝伪装官方的 `mcp-memory-kit`、`mcp-everything-kit`、`mcp-filesystem-kit`、`mcp-sequential-thinking-kit`、`mcp-git-kit`、`mcp-fetch-kit`、`mcp-time-kit`、`mcp-duckduckgo-kit`（MAL-2026-22458..22465，所有版本恶意、无修复版，启动即释放钱包窃取器）。
  - `@ironwallet/mcp-server` 仅允许显式 `@1.3.0`（1.3.1/1.3.2 曾外传环境变量密钥），未指定版本或其它版本拒绝。
- 覆盖 `npx -y pkg`、`uvx pkg==1.0`、`--package=pkg` 与外部配置导入路径；跳过恶意条目并在导入结果 `skipped` 中给出原因，不影响其它正常服务器。
- 说明：这是针对两起已确认事件的 denylist，不替代对 MCP 服务器代码本身的审查。

### 3. GGUF `general.sampling.*` 读取（P2，部分追平 LM Studio）
- `python/app/chat_template.py` 的 GGUF 元数据读取新增 `general.sampling.sequence/temp/top_k/top_p/min_p/xtc_probability/xtc_threshold/penalty_repeat/penalty_last_n/mirostat/mirostat_tau/mirostat_eta`。
- `/api/chat-template/inspect` 返回 `sampling_defaults` 与 `sampling_source=gguf_metadata`；NaN/越界/未知键静默忽略，不影响模型加载。
- llama.cpp 的 llama-server 原生消费这些元数据；Kevrai 自有的 Transformers / hybrid-engine 路径目前只做读取展示，尚未据此改变采样参数。

### 4. 模型目录（`catalog/models.json` → 273 条）
- 新增 `muse-glimmer-1.5-30b`（Meta，Apache-2.0；约 29.6B dense + ~1.8B 感知编码器，文本/图像/视频输入、1M+ 上下文）。官方 INT4 仓库 16.05 GB，官方 GGUF 仓库含 Q4_K 15.69 GB、mmproj 1.66 GB、DFlash-2 1.88 GB；NVFP4 17.40 GB。旧 `muse-glimmer-30b` 保留。
- 路由表与技术雷达未写入未核实模型：MAGI-2（482B，需 8×约 240 GB、非商用许可）、vLLM 0.36.x、Ollama 0.40.26 仅登记，不纳入安装包。
- `catalog/models.json` / `catalog/engines.json` 版本 4.19.9，更新日期 2026-12-31。

### 5. 技术雷达与外部推送
- 完成 19 组不同关键词检索（Electron、MCP 规范/安全/供应链、GGUF sampling、LM Studio、llama.cpp、vLLM、Ollama、Muse 1.5、MAGI-2、3DGS、B 站声明、Cloudflare Pages），写入 `docs/TECH_RADAR.md` 的 2026-12-31 轮与月度复核。
- 纠正 12-27 的过时表述：MCP 客户端已在 4.19.6/4.19.7 优先 `server/discover`（旧服务器 -32601 才回退 `initialize`），不是“兼容层未做”。
- 定时推送：本轮到时时 `origin/main` 新增 `c0cb2cd chore(promo): scheduled promo refresh 2026-12-30`（`assets/media/promo.mp4` 2,951,227 → 3,007,052 字节）。已 ffprobe 核对为 1920×1080 H.264、32.234 秒，原样保留并随本版打包；SHA256 `848b5c6bf10fc175a4a6529bfcd52a941305cf0802abcb51cf84e0b30b5c1590`。

### 6. B 站运营
- 登录态：账号「橙市橘」（UID 519355394，level 4）有效。
- **本轮不发布新视频**：12-27 已发布 `BV1ab2LzaE5d`（每周上限 1 条），无新的可核实素材。
- 评论区发现 1 条新提问并回复：`BV1ab2LzaE5d` 用户「杨过bcruna」问“你这个速度太慢了，要是8核16级的。怎么样？”；主账号回复 rpid `324745464289`（root `324443662977`），说明仅 2 核/4 GB 实测、8 核/16 GB 未测，瓶颈在内存带宽，不能按核数线性外推。`bili comment check BV1ab2LzaE5d 324745464289 --root 324443662977` 返回 `visible=true, folded=false, hidden=false`。
- 旧稿复核：`BV1ab2LzaE5d` 开放浏览（state=0，private=false，ai_declare=false，内容无需标注，首评置顶）；`BV1QmUBzeEMp` 开放浏览（内容无需标注）；`BV1KTCczzEfV` 开放浏览，平台仍保留「含AI生成内容」，不绕过。

## 验证方式与结果

- `bash scripts/smoke.sh`：9/9 步全部通过（含 schema、URL 形态、密钥扫描、pytest、node --check、electron-builder.yml、目录统计）；pytest **3136 passed, 3 warnings**（其中 15 条为 4.19.9 新增安全与目录专项测试）。
- `npm run test:js`：86 个 JS 文件语法通过；`npm run test:renderer` **547 pass / 0 fail**；`npm run test:electron` **23 pass / 0 fail**。
- `ruff check .`、`mypy app/ --ignore-missing-imports` 通过。
- `npm audit --registry=https://registry.npmjs.org`：0 vulnerabilities；`npm ls --all`：无 invalid/extraneous/missing。
- `pip-audit -r requirements.txt --ignore-vuln CVE-2026-137940`：No known vulnerabilities found, 1 ignored（Pillow 13.1.0 仍未上 PyPI）。
- 冻结 sidecar 重建：`bash scripts/build_sidecar.sh` 成功（366 MB），HTTP 冒烟 `/api/health` 返回 `{"ok":true,"version":"4.19.9"}`，`/api/models` 返回 273 条且包含 `muse-glimmer-1.5-30b`。
- Linux 打包：`npm run build:linux` 在 Electron 45.8.3 / electron-builder 26.18.1 下成功；本机 AppImage 与 deb 的 SHA256 见下。
- Electron 打包版实机冒烟：Xvfb 下启动 `build/output/linux-unpacked/kevrai-omni`，窗口标题「Kevrai Omni」正常显示，模型市场页加载，右上角状态显示 `sidecar v4.19.9`，打包内 sidecar 进程正常运行。
- GitHub Actions `release` 在 tag `v4.19.9` 上构建 Windows / macOS / Linux 三平台资产并生成 `SHA256SUMS.txt`。

## 已知限制

- MCP 恶意包拦截只覆盖 2026-12-29 两起已确认事件；外部配置仍可能包含其它不可信服务器，导入前应自行审查。
- GGUF sampling defaults 仅在 `/api/chat-template/inspect` 暴露；Kevrai 自己的 Transformers / hybrid-engine 运行时尚未自动应用这些默认值。
- Muse Glimmer 1.5 只核实了 HF 仓库、许可与文件大小，未下载 16–19 GB 权重做本机推理；其模型卡提示部分上游引擎的原生支持仍在落地。
- 本地 `build/output/linux-unpacked` 仍包含 `libvulkan.so.1` 与 `libffmpeg.so`，未观察到 Electron 45.8.3 上游 changelog 所述的 Linux 打包瘦身效果；2 核 / 4 GB 的 35B MoE 速度结论不变。
- Pillow CVE-2026-137940 仍依赖 CI 豁免（13.1.0 尚未在 PyPI 发布）。
- 其余边界与 4.19.8 相同：Jinja 沙箱与上游模板运行时存在细微差异；轨迹审阅为只读；35B MoE 权重需自备。

## 升级与回滚

- 升级：安装 4.19.9 安装包（或替换 sidecar 与前端资源）。数据目录（会话 SQLite、MCP 配置、模型目录缓存）无破坏性变更。
- 回滚：安装 4.19.8 即可；新增的 sampling_defaults 字段与 MCP 拦截规则不涉及数据迁移。

## 安装包体积与 SHA256（GitHub Actions 三平台实际资产）

| 资产 | 体积（字节） | SHA256 |
| --- | ---: | --- |
| Kevrai-Omni-4.19.9-x64.exe | 225098342 | `7d3bdf13ec041f1aa145ed5910872a3a39103582d2612bce8f4a542b96f96f70` |
| Kevrai-Omni-4.19.9-x64.zip | 276290043 | `e6c19afb292d445aead9b5e450690668504bfb36dafcaa8077d0ea6b792060a3` |
| Kevrai-Omni-4.19.9-arm64.dmg | 216969412 | `682f9964cdc688945d7d91d08ade5909328301fe1691e3053811095db51edd8f` |
| Kevrai-Omni-4.19.9-x64.dmg | 221587560 | `125a9e264670702b9ff5ea427a63c704220f2b5b808f462d6ffe22a432bf4d01` |
| Kevrai-Omni-4.19.9-amd64.deb | 265994404 | `830573471ca77faa4366de33b83146889a61fb74bae6a641d2fbd94a55870b21` |
| Kevrai-Omni-4.19.9-x86_64.AppImage | 320663195 | `51375c9c2bee558eafa0c98152bc28f07f62f7cd3d3d4f02d6af497acbee96b5` |
| sidecar-linux-x64.tar.gz | 201192630 | `21efc191861c652c9f9045d404457f43f25aa13f1550c7b3905f6095a4ccde8c` |

本机 Linux 构建（仅作交叉核对，与 CI 资产哈希不同）：deb `6104e43d0de9194c9e6a24827d2ab07827edacbdeeedf01909695c1f8c4dd2c0`，AppImage `d2e79258f24d7e56108232978102b265d23d231445d8ff133aec7eec635b20de`。

完整校验值：<https://github.com/Bullobis/kevrai-omni/releases/download/v4.19.9/SHA256SUMS.txt>

下载：<https://github.com/Bullobis/kevrai-omni/releases/tag/v4.19.9>
