# Kevrai Omni 4.19.8

本版把 2026-12-24 已合入 `main`、但尚未打包发布的 **hybrid-engine v1.6.0–v1.10.0 接入** 正式收进安装包：在引擎页直接运行 35B 级 MoE（Qwen3.5-35B-A3B / Qwen4-35B-A3B），纯 CPU、权重原地 mmap，不需要转换或 GPU。同时补齐模型目录，并记录 2026-12-27 的 16 组研究与依赖/安全复核。

## 重点变化

### 1. hybrid-engine v1.6.0–v1.10.0：35B MoE 纯 CPU 运行时
- **能力探测**（`python/app/hybrid_runtime.py`）：`status.features` 新增 `q35moe` / `qwen4moe` / `kernels` / `avx2` / `neon` / `prefetch` / `act8` / `mtp` / `weight_adaptive` / `serve_moe` 10 个源码级标记；`status.modalities.moe35` 分别报告两个运行时的代码、权重目录、缺失原因与体积。
- **权重发现**：依次检查 `QWEN35MOE_DIR` / `QWEN4MOE_DIR`、`<checkout>/models/*`、`<checkout>/..` 同级目录；只认含 `config.json` + `*.safetensors` 且文本含 `moe` 的目录，避免把 Qwen3.5-0.8B 误认成 35B。权重不入库、不自动下载。
- **新接口**：`POST /api/hybrid/moe-chat`（`HybridMoeReq`）调用 `runtime.q35moe.cli` / `runtime.qwen4moe.cli`，解析文本、prefill/decode tok/s、MTP 接受率、内存报告；`n` 1–96、`threads` 1–64、`max_pos` 256–32768、`mtp` 0–8；`act8`/`mtp` 仅对 Qwen4 透传；单 token 时 `tok_per_s=null` 避免虚高。Electron 增加 `api:hybrid:moe-chat` IPC（900 s 超时）、preload/api 桥与中英文文案。
- **引擎页 UI**：hybrid 卡片新增「v1.6.0–v1.10.0 · 35B MoE（权重自备）」区；两个引擎各显示可用/不可用与具体路径或原因；只有至少一个权重就绪时才显示对话表单；选 Qwen4 时才出现 `--act8` 与 `--mtp` 输入。
- **真权重实测（2 核 / 4 GB 共享云主机，2026-12-24）**：
  - Qwen3.5-35B-A3B（24 GB 权重）：prompt 15 tok，prefill 55.98 s，3 new tok 16.14 s ≈ **0.19 tok/s**，`backend=cpp`，VmHWM 2512 MB，整请求 73.2 s；
  - Qwen4-35B-A3B（64 GB 权重）：prompt 27 tok，prefill 62.49 s，3 new tok 20.74 s ≈ **0.14 tok/s**，`backend=cpp`，VmHWM 2388 MB，整请求 84.5 s；
  - 两者均低于上游文档的 0.30 / 0.47–0.55 tok/s（共享宿主机有负载）；只生成 3 token，仅验证跑通与内存/速度量级，不代表回答质量。

### 2. 模型目录（`catalog/models.json` → 272 条）
- 新增 `qwen3.5-35b-a3b`（Apache-2.0，HF 仓库 71.9 GB，官方 GPTQ-Int4 24.46 GB，14 分片），标注 Kevrai hybrid-engine 可直接 mmap；来源经 HF API 核实。
- `qwen4-35b-a3b` 增加社区 `palmfuture/Qwen4-35B-A3B-GPTQ-Int4`（66.95 GB）来源与 hybrid-engine 实测说明。
- `catalog/engines.json` / `catalog/models.json` 版本同步 4.19.8，更新日期 2026-12-27。

### 3. 技术雷达与依赖复核（2026-12-27）
- 完成 16 组不同关键词检索（Electron、MCP 规范与安全、llama.cpp、Qwen4/DeepSeek/Qwen3.8 模型、3DGS、开源视频模型、npm 供应链、LM Studio/Ollama、vLLM、B 站创作声明、Cloudflare Pages），写入 `docs/TECH_RADAR.md`。
- Electron 已是最新稳定版 45.8.2（Chromium 156.0.8078.159 / Node 24.24.0），近期 CVE-2026-113797/113798/115570 均已在 45.8.2 修复线内，无需升级。
- `npm audit` = 0；`pip-audit` 仅保留 Pillow CVE-2026-137940 的 CI 豁免（13.1.0 仍未上 PyPI）。
- 模型目录/技术雷达未写入任何未核实模型或虚构数据。

### 4. B 站内容与评论
- 登录态：账号「橙市橘」（UID 519355394，level 4）有效。
- **本轮新投稿**：`BV1ab2LzaE5d` —《纯 CPU 跑 35B MoE：Kevrai Omni 4.19.8 把自研引擎打进安装包｜2核4GB实测》，链接 <https://www.bilibili.com/video/BV1ab2LzaE5d>，公开（private=false），`state=0 开放浏览`；分区「人工智能」（zone=1011，tid=21）；标签：Kevrai Omni、hybrid-engine、本地大模型、Qwen、35B MoE、开源软件、端侧推理；封面 `video_4.19.8/cover-4.19.8.png`（代码绘制 + 打包版真实引擎页截图）；37.5 秒 1080×1920 30fps，带脚本合成音轨（mean -20.1 dB）；实际 AI 声明为 `ai_declare=false`、`creation_statement="内容无需标注"`（无生成式 AI 画面，按内容判定，未绕过平台）。
- **首评**：主账号发布并置顶，rpid `324370525921`，`comment check` 返回 `visible=true, folded=false, hidden=false`，`comment pin` 返回 `pinned=true`，`comment list` 的 pinned 数组已核实；四段式内容见 `docs/bilibili-first-comments.md`。
- 复核旧稿：`BV1QmUBzeEMp` 开放浏览，`creation_statement="内容无需标注"`、`ai_declare=false`；`BV1KTCczzEfV` 开放浏览，平台仍保留「含AI生成内容」（不绕过）。
- 评论区：新稿首评后暂无观众提问；旧稿与 BV1KTCczzEfV 无新增未回复提问，本轮回复 0 条（无批量、无重复粘贴）。

## 验证方式与结果

- `bash scripts/check-versions.sh`：package.json / pyproject.toml / `app.__version__` / 发布说明一致（4.19.8）。
- `python3 -m pytest -q tests/`：**3121 passed**（3 条第三方弃用 warning，6m29s）；`bash scripts/smoke.sh` 9/9 步全部通过（含 schema、URL 形态、密钥扫描、pytest、node --check、electrobuilder.yml、目录统计）。
- `npm run test:js`：86 个 JS 文件语法通过；`renderer` **547 passed**；`electron` **23 passed**。
- `ruff check .`：All checks passed；`mypy app/ --ignore-missing-imports`：106 个源文件通过。
- `npm audit --registry=https://registry.npmjs.org`：0 vulnerabilities；`pip-audit -r requirements.txt --ignore-vuln CVE-2026-137940`：No known vulnerabilities found, 1 ignored。
- `scripts/check-versions.sh` 通过（package.json / pyproject.toml / `app.__version__` / 发布说明一致；网站 published-version 待发布后切 4.19.8）。
- 冻结 sidecar 重建、Electron 开发版与打包版冒烟：见本轮发布核验记录（`sidecar-linux-x64.tar.gz` 启动检查 + 引擎页 35B MoE 区域实机截图）。
- GitHub Actions `release` 工作流构建 Linux（AppImage/deb）、Windows（x64 exe/zip）、macOS（x64/arm64 dmg）及 `SHA256SUMS.txt`，本页末尾附实际 SHA256。

## 已知限制

- 35B MoE 权重需用户自备（Qwen3.5 GPTQ-Int4 约 24.5 GB，Qwen4 社区 GPTQ-Int4 约 67 GB），应用不自动下载、不打包。
- 2 核 / 4 GB 仅能证明可加载与正确解析统计，速度 0.14–0.19 tok/s 不具备日常对话可用性；`--act8` / `--mtp` 只验证参数透传，未做真权重对比。
- hybrid-engine 的 C++ 内核首次使用需要本机有 C++17 编译器，否则回退 numpy（更慢）。
- 其余边界与 4.19.7 相同：Jinja 沙箱与 vLLM/llama.cpp 模板运行时有细微差异；轨迹审阅为只读；MCP 无状态协议全链路仍为 P2。
- `npm ls --all` 会对 `minimatch@11.0.22` 报 4 条 semver `invalid`（4.19.7 为把 minimatch 中等漏洞清零，有意在 3 个分包上跨主版本覆盖；实际 `npm ci`、`electron-builder 26.18.0` 打包和 86 个 JS 语法检查均通过，`npm audit` 为 0）。待上游 electron-builder 依赖链升级后移除覆盖。

## 升级与回滚

- 升级：安装 4.19.8 安装包（或替换 sidecar 与前端资源）。数据目录（会话 SQLite、MCP 配置、模型目录缓存）无破坏性变更。
- 回滚：安装 4.19.7 即可；新增 `/api/hybrid/moe-chat` 端点与 UI 在旧版不存在，不迁移数据。

## 安装包体积

- Windows：`Kevrai-Omni-4.19.8-x64.exe` 213.8 MB，便携版 `.zip` 262.2 MB
- macOS：`arm64.dmg` 207.1 MB，`x64.dmg` 211.1 MB
- Linux：`amd64.deb` 253.6 MB，`x86_64.AppImage` 305.7 MB
- 独立 sidecar：`sidecar-linux-x64.tar.gz` 191.3 MB
- 以上 7 个主要资产合计约 1.61 GiB（1,644.9 MiB）；GitHub Release 全部 15 个文件合计约 1.65 GiB。

## 发布资产 SHA256（v4.19.8 实际构建）

```text
0c297b0a9f240761f40e7404540f29f20a00e50e54808db8a68512bad458b77e  Kevrai-Omni-4.19.8-amd64.deb
09ab581dc9c23126b86e5ea40d38c6c729898c616b616ca87dc84f6bc6399ccd  Kevrai-Omni-4.19.8-arm64.dmg
e1a301fe9b7b0d180985ee689281eba155167fa3420f31e6dcb966a33e9c7ffe  Kevrai-Omni-4.19.8-x64.dmg
2e253f4d24ede01eed1edd25fb2b708e469cd87fd86eea4c0b8ca31fe95af663  Kevrai-Omni-4.19.8-x64.exe
ec2539ed5ad934f5b5cfa48405edaf808e7ecc3b706a4422e9c4818aa1aec2a5  Kevrai-Omni-4.19.8-x64.zip
58fc0f27252faed030555cf65d6608c27512860f5efe7c67202e26b639d69272  Kevrai-Omni-4.19.8-x86_64.AppImage
c38b8f60640701256b8762d93fa2cc486f6fcc09abe10dbe372d7b6640b8b11e  sidecar-linux-x64.tar.gz
```

下载：<https://github.com/Bullobis/kevrai-omni/releases/tag/v4.19.8>
