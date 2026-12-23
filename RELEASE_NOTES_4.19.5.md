# Kevrai Omni v4.19.5

> 本版是 v4.19.4 之后的 2026-12-23 维护轮小版本：模型市场增补 8 个经 Hugging Face API 逐项核实的开放权重模型，修复目录链接存活审计把 HTTP 429 限流误判为可疑链接的问题，并同步技术雷达、README 与 B 站运营记录。没有破坏性变更。

## 重点变化

### 1. 模型市场：新增 8 个已核实模型（263 → 271 条）

每一条都用 `hf-mirror.com/api/models/<repo>?blobs=true` 核对了创建日期、许可证、参数规模、文件数与总大小、GGUF 各档体积，并核对 ModelScope / GitHub 来源可访问。未核实的内容在条目 `notes` 中明确标注，没有写入下载量、评分或“已安装”状态。

| 模型（id） | 类目 | 许可 | 规模 / 显存 | 来源要点 |
|---|---|---|---|---|
| Mistral 5 Nano Preview（`nemochonk-nano-95b-a7b`） | llm | Mistral 5 Ecosystem Open-Weight License（修改版 MIT，年收入 >$1B 或 MaaS 需另签协议） | 95.2B 总参 / 6.7B 激活；仓库 63.3 GB；unsloth GGUF UD-Q4_K_XL 53.4 GB（约 61 GB 显存），UD-IQ2_XXS 26.8 GB | 2026-12-17 开放权重；1M 上下文、图文输入；官方建议 1×H100/H200（FP8） |
| Mistral 5 Flash Preview（`nemochonk-flash-422b-a24b`） | llm | 同上 | 422.1B 总参 / 24.1B 激活；仓库 258.3 GB；ggml-org GGUF 仅 Q2_K 192.1 GB 与 MXFP4 242.8 GB | 官方最低 8×H100 / 4×H200 / 2×B200 / 2×B300 |
| Nemotron-Labs Cascade-3 30B-A3B（`nemotron-cascade-3-30b-a3b`） | llm | OpenMDW-1.1 | 31.58B 总参 / 约 3B 激活；仓库 63.2 GB；mradermacher Q4_K_M 24.5 GB（约 28 GB 显存） | NVIDIA 2026-12-18 智能体编码模型，官方 SWE-bench Verified 75.7（自报，未独立复现） |
| Ling-3.2-flash（`ling-3.2-flash`） | llm | MIT | 572.57B 参数；仓库 574.7 GB；需 8×H200 / 4×GB300 级节点 | inclusionAI 2026-12-07；文本/图像/视频输入，262,144 原生上下文（YaRN 1M） |
| ZAYA1.5-8B-Diffusion（`zaya1.5-8b-diffusion`） | llm | Apache-2.0 | 9.51B（含 0.67B 扩散草稿头）；仓库 19.1 GB；GGUF Q4_K_M 5.6 GB | 2026-12-09；8.8B total / 1.3B active，131k 上下文，vLLM Day-0；llama.cpp 原生支持未核实，engine 只列 vllm / transformers |
| Apple FLiTo（`apple-flito`） | 3d | Apple Machine Learning Research Model License（apple-amlr，仅限非商业研究） | 仓库 33.5 GB；推理核心约 6 GB（flito_1step 4.1 GB + tokenizer 1.1 GB + ovoxel head 0.33 GB） | 单图一步 3D 生成（3D Gaussian / 网格），B200 约 0.2 s、M5 Max 约 3.2 s；应用内无专用适配器 |
| VisionPsy2 850M（`visionpsy2-850m`） | vision | Apache-2.0 | 仓库 1.7 GB；GGUF Q4_K_M 0.5 GB + mmproj | Tether QVAC 2026-12-03 端侧 VLM；26 项基准均值 69.30（自报） |
| VisionPsy2 490M（`visionpsy2-490m`） | vision | Apache-2.0 | 仓库 1.0 GB；GGUF Q4_K_M 0.24 GB + mmproj | 同系列紧凑版，均值 60.98（自报） |

- `catalog/models.json` 的 `updated` 改为 `2026-12-23`，`notice` 记录本轮增补与许可注意点；
- 未收录：`ideogram-ai/Ideogram-4.6-dev`（gated，需登录同意）、`Sandflow/dust-research-v1-*`（CC-BY-NC-4.0 非商用）、NVIDIA Nemotron-Labs-Image-30B-A3B（非商用研究许可，细节未核实）。

### 2. 修复：目录链接存活审计把 HTTP 429 误报为 SUSPICIOUS

- 现象：`scripts/audit_catalog_liveness.py` 对 271 之前 263 个模型 / 39 个引擎的 1181 个唯一 URL 做审计时，出现 374 条 `SUSPICIOUS`，全部是 `hf-mirror.com`（约 193）与 `huggingface.co`（181）的 `HTTP 429`（`unexpected HTTP 429`）——是本轮用 `--concurrency 16` 自己触发的限流，不是死链。
- 修复：遇到 429 先 `GET` 退避重试 2 次（1.5 s / 3 s）；仍为 429 则记为独立结论 `RATE_LIMITED`（并提示降低 `--concurrency` 或稍后重跑），不再混入 `SUSPICIOUS`；`--concurrency` 默认值 12 → 8；报告排序同步。
- 新增 2 条 `httpx.MockTransport` 回归测试（429 持续 → `RATE_LIMITED`；429 一次后恢复 200 → `OK` 且确实重试）。
- 审计其余结果：OK 677、REDIRECT_OK 59、GATED 57（hf-mirror 403 53 + huggingface 401 4）、TIMEOUT 13（全部 hf-mirror）、SERVER_ERROR 1（`sgl-project.github.io` 503，单次未复现，倾向瞬时错误）；无 DEAD / DNS_ERROR。

### 3. 文档与运营记录

- `docs/TECH_RADAR.md` 追加「2026-12-23 维护轮」：本轮 16 组实际检索词、逐项 adopt / trial / hold 结论、来源链接、失败模式与回滚说明，以及 12-23 月度「我们落后了吗」复核；
- `docs/bilibili-playbook.md`「创作声明」一节补充官方口径：6 类标签为发布必选，「内容无需标注」是为真实生活记录类短视频设置的、且不在视频页展示，不能对外表述为“可任意自选”；
- `docs/bilibili-first-comments.md` 更新 BV1QmUBzeEMp 首评记录：旧首评（rpid 323635161137，非四段式、未置顶）已删除，新四段式首评 rpid 323989103985 经 `comment check`（visible=true、folded=false）后置顶，`comment list` 的 `pinned` 数组已核实；
- `README.md` 同步版本、模型数量（271 条）与本版要点。

## 验证

- `bash scripts/check-versions.sh`：全部声明版本一致 4.19.5；
- `npm run test:js`：85 个 JS 文件语法检查通过；
- `node --test electron/__tests__/*.test.js`：23 passed；
- `node --test renderer/__tests__/*.test.js`：546 passed；
- Python 全量 `python3 -m pytest -q tests/`（新增目录条目之前）：3087 passed；新增 2 条审计脚本测试后 `test_v432_audit_range.py` 9 passed；目录相关 `test_catalog_schema.py / test_catalog.py / test_model_capabilities.py / test_availability.py` 53 passed；
- `ruff check python/app python/tests`：All checks passed；`mypy app/verifier_runtime.py app/sculta_runtime.py`：Success；
- `python3 scripts/health_check.py`：通过 12 · 警告 1（无独显环境）· 失败 0 · 跳过 1；
- Electron 开发版实机（Xvfb + CDP，`--remote-debugging-port=9333`）：窗口 title「Kevrai Omni」，`window.kevrai` 可用（293 个方法），`/api/models` 返回 271 条且 8 个新 id 全部可查，搜索「NemoChonk」返回 2 条目录条目（`nemochonk-nano-95b-a7b`、`nemochonk-flash-422b-a24b`），无 JS 异常；
- 打包版（`npx electron-builder --linux --dir` → `build/output/linux-unpacked/kevrai-omni`，Xvfb + CDP 9334）实机冒烟：窗口正常启动，`window.kevrai` 可用，`/api/models` 返回 271 条且 8 个新 id 全部可查、搜索「NemoChonk」返回 2 条，无 JS 异常；
- 两个官网（https://kevrai.dpdns.org 与 https://kevrai-omni.pages.dev）：部署后核对首页、/downloads/、/en/downloads/ 与 `published-version.txt`。

## 已知限制

- `npm audit` 在本机镜像源审计端点返回 NOT_IMPLEMENTED，不可用；本轮以 NVD / 官方 changelog / 安全厂商公告人工核对（Electron 45.8.2 已含 12 月三枚 CVE 修复，未新增依赖）；
- 模型市场 271 条中有 2 条 video 条目（`magi2-preview`、`magi2-480b`）仍为 `unsupported`（上游未提供可运行权重/适配，属既有限制，本轮未改）；
- 8 个新模型中，Mistral 5 Flash、Ling-3.2-flash 超出普通个人机显存；FLiTo 的 apple-amlr 许可仅限非商业研究且无内置适配器；VisionPsy2 在 llama.cpp 下必须同时下载 mmproj 才能读图；
- ZAYA1.5-8B-Diffusion 的官方 GGUF 是否被 llama.cpp 原生支持、DeepSeek Harness 是否存在“3”版本、Apple FastFrames 许可、NVIDIA Nemotron-Labs-Image-30B-A3B 许可细节均未核实；
- 没有发布新的 B 站视频：本周（12-21 起）尚无新素材，上一轮 12-19 已发布 BV1QmUBzeEMp（周上限 1 条）；本轮只更新了该视频的置顶首评。

## 升级与回滚

- 升级：覆盖安装即可，用户数据目录 `<data_root>` 与已下载模型不受影响；v4.18.3–v4.19.4 可直接升级，无数据迁移步骤；
- 回滚：重新安装 v4.19.4 安装包即可；本版只增删目录条目与文档、修改审计脚本，不涉及用户数据格式或数据库迁移，回滚无残留；
- 新增模型若不想保留：删除 `catalog/models.json` 中对应 8 个 id 即可（不影响已下载模型文件）；
- 安装包 SHA256 见 Release 附件 `SHA256SUMS.txt`（下方发布页同时列出）。

## 安装包 SHA256（v4.19.5，2026-12-23 构建产物）

| 文件 | SHA256 |
|---|---|
| `Kevrai-Omni-4.19.5-amd64.deb` | `db3b9823da6305d85416de36767a74ae5519f5dc122c5c5b4b8da02c6ae3b295` |
| `Kevrai-Omni-4.19.5-arm64.dmg` | `bac1b8b4b2e4da349beac81a90e01d734af86392bf3b9664ba9e8450180dd610` |
| `Kevrai-Omni-4.19.5-x64.dmg` | `6c741522859ad2d72349c6adc92bdbc8281fd2b5adb3dd9b7b606882a1f35fd3` |
| `Kevrai-Omni-4.19.5-x64.exe` | `d9ae68b3f076a976234e7d88f0f4b000defb93245470f4e48a81e45673d83bba` |
| `Kevrai-Omni-4.19.5-x64.zip` | `b208f34063607578ec5c6811d34e9999b8574b99e00a36bbcbfadc21fcf7517f` |
| `Kevrai-Omni-4.19.5-x86_64.AppImage` | `37e80bd95b591b787ab1f1fc7fc847351efbb562f281edf46638ee493c0d24c5` |
| `sidecar-linux-x64.tar.gz` | `e73eb50bb3a48a88ab1bf7eecaa9a136682dcab4fdb56d4a772a03ad8f8ae755` |

完整清单同时见 Release 附件 `SHA256SUMS.txt`（校验：`sha256sum -c SHA256SUMS.txt`）。

执行 `/path/to/kevrai-omni` 前建议等下一次启动自动更新或直接下载新安装包覆盖安装。
