# Kevrai Omni v4.19.2

> 本版把 4.19.1 的内容（统一世界画布、Magnitude 三层推理、hybrid-engine 真模型接入）与 4.19.2 的增量（参考 DeepSeek Harness 的工具观测溢出、模型市场更新）一并发布。4.19.1 未单独发过安装包。

## 重点变化

### 1. 统一世界画布（原 4.19.1）

点云世界、可漫游世界、外部 Mesh 场景、开放街景共用同一个 `WorldStage`、同一个 `THREE.Scene` / `WebGLRenderer` / `PerspectiveCamera` 与唯一的 `#ow-stage-canvas`；切换子页只移动 canvas 并切换 `presentation`，不重建 WebGL 上下文。外部 Mesh 的 `groundHeightAt(x, z)` 改为对场景网格做 `Raycaster` 求真实地面高度（示例房间实测 0.2817）。全景贴球体内壁、平面照片按宽高比贴平面；单图 2.5D 点云与多图 PLY 共用一套定位。详见 `RELEASE_NOTES_4.19.1.md`。

### 2. Magnitude：GPU / RAM / SSD 三层推理（原 4.19.1）

引擎页新增 Magnitude 卡片，可探测 `127.0.0.1:10100` 服务并一键设为外部 OpenAI 兼容运行时；`POST /api/magnitude/plan` 按模型总大小、激活权重、VRAM、RAM、SSD、KV 给出分层与 `llamacpp / magnitude / none` 建议；激活专家放不进显存时明确返回不可行。详见 `docs/MAGNITUDE.md`。

### 3. hybrid-engine v1.1.0：真模型对话与 OpenAI 兼容服务

- 接入 [hybrid-engine](https://github.com/Bullobis/hybrid-engine) v1.1.0（MIT）：`POST /api/hybrid/chat` 走 `runtime/qwen.py` 的纯 numpy 前向，真权重（Qwen2.5-0.5B-Instruct，Apache-2.0，用户本地转换的 `qwen05b.hbe` 容器），ChatML 提示词，上限 96 token / 300 s，返回真模型回答、实测 tok/s、prefill 秒数、每 token 读盘字节与层命中情况；
- 引擎卡片按容器类型切换控件：Qwen 容器显示「问题 / 回答 token 上限 / 驻留层数 dev_layers」与「对话（Qwen）」；`tiny_moe.hbe` 保留字符级生成与同机基准；
- 卡片底部新增 OpenAI 兼容服务区：填 `runtime.serve` 地址（`/v1` 会自动归一）→「检测服务」→「设为外部运行时」（写入 `~/.kevrai/config/vllm.json`，与 Magnitude 卡片同一约定）；
- `status()` 新增 `release`（取 `CHANGELOG-v*.md`，上游 v1.1.0 未 bump `runtime/__version__`）、`features`、`chat_models`；`list_models()` 同时认 `.tok.json` 与 `.tokenizer.json`；Qwen2 形状参数估算 494.0 M；
- **低内存默认**：`navigator.deviceMemory ≤ 4` 的机器上 `dev_layers` 默认 **8** 而不是 24（24 层峰值约 3.3 GB，在 4 GB 机器上会被 OOM 杀掉）；
- **OOM 可读提示**：子进程被信号杀掉时接口返回「子进程被信号 9 终止（SIGKILL，常见原因是内存不足：Qwen 对话可把 dev_layers 降到 4–8、n 降到 16 再试）」，不再是裸「退出码 -9」；
- 上游 `qwen05b.hbe`（720 MB）不进 git，需用 `python3 -m runtime.convert_qwen --src <hf> --out models/qwen05b --block 32` 本地生成；`qwen05b.tokenizer.json` 已在仓库内。

详见 `docs/HYBRID_ENGINE.md`。

### 4. Agent：参考 DeepSeek Harness 的工具观测溢出（spill）

阅读 [deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)（MIT，`master@d87fa15e`，0.3.0-rc.3）的 `packages/spill` 后，给 Agent 的 ReAct 观测回填加了同类机制：

- 工具结果超过 2000 字时，完整 JSON 原样落盘到 `~/.kevrai/agent-spills/<sha256(session)[:16]>/<工具>-<时间>-<随机>.txt`（目录 0700、文件 `O_CREAT|O_EXCL` 0600、工具名白名单化），内联只留 1/3 头部 + 通知 + 2/3 尾部，通知里写明完整路径并提示用 `read_file` 读取（可配 `offset` / `limit`）；
- 落盘失败退回原来的 `...(truncated)`，不会把成功工具调用变成错误；
- `read_file` 仅对 spill 目录内的绝对路径放开只读；写文件、编辑与其它工作区外路径仍被拒绝（有测试覆盖）；
- 对照笔记与取舍见 `docs/DSH-REFERENCE.md`（未采纳 cordis 插件容器、三事件压缩协议等重型设计，原因已写明）。

### 5. 模型市场

- 新增 **DeepSeek V4.1-Flash-1214**（2026-12-14 开放权重）：MIT，约 763B（552B 主干 + 196B Engram 记忆模块），1M 上下文，原生图像理解，官方仓库 blobs 合计 **510.3 GB**（85 个文件）；社区 GGUF（`unsloth/DeepSeek-V4.1-Flash-1214-GGUF`）最小档 UD-IQ1_S 233.0 GB、UD-IQ2_XXS 300.5 GB、UD-Q2_K_XL 334.8 GB；
- 新增 **DeepSeek V4.1-Flash-1017**（2026-10-17）：同规格 MIT / 510.3 GB（84 个文件）；社区 GGUF 最小档 UD-IQ2_XXS 135.2 GB、UD-IQ3_XXS 161.3 GB、UD-Q3_K_XL 202.8 GB；
- 旧条目 `deepseek-v4.1-flash` 标注为已被 1017 / 1214 取代，保留可下载；
- 目录清理：去掉 13 个条目 `sources` 里的重复链接；`updated` 改为 2026-12-17。
- 没有改写许可证原始写法（`mit` / `apache-2.0` 等仍按上游原文保留，既有测试锁着这些值）：改为在市场层用许可证族归并（见下）；也没有批量给所有 HF 源补镜像（个别条目有「源平台恰好两个」的锁值测试），只给新增的两个 DeepSeek 条目配了 hf-mirror。

### 6. 模型市场前端

- 许可证分面从「按原始字符串」改为「按许可证族」归并（`search.license_family()`：Apache-2.0 / MIT / CC-BY-NC-SA / CC-BY-NC / 其他 / 腾讯社区许可 …），`/api/search` 的许可证筛选与分面同族匹配；此前 59 种写法各算一类、分面里几乎全是只有 1 个模型的选项；
- 市场分面栏新增**许可证**一行（取前 6 个族，点击可筛选/再点取消）——此前 `license` 筛选状态只在代码里、界面上没有任何入口，属于死功能；
- 卡片上的许可证标签超过 22 字截断显示（完整文本留在 tooltip），长社区许可不再把元信息行挤成两行；
- `renderer/index.html` 修复 4 个标签上的重复属性（模型搜索框、对比按钮、翻译源/目标文本框各重复 `data-i18n-*`），浏览器只取第一个、后写的属性此前静默失效。

## 兼容性

- 版本号：`package.json`、`package-lock.json`、`pyproject.toml`、`app/__init__.py`、`catalog/*.json` 均为 4.19.2。
- 不新增运行时依赖，不升级 Electron / Three.js。
- spill 文件默认存 `~/.kevrai/agent-spills/`（可用 `KEVRAI_SPILL_ROOT` 覆盖）；旧会话不受影响。

## 验收

- Python 全量：**3004 passed, 0 failed**（含新增 `tests/test_agent_spill.py` 9 项、`tests/test_license_family.py` 4 项；`test_hybrid_runtime.py` 40 项）。
- Renderer 全量：**542 passed, 0 failed**；Electron 主进程：**23 passed**；JS 语法 83 个文件通过。
- `scripts/check-versions.sh`：通过。
- 本地冻结 sidecar 重建后 Electron 实机：启动与模型市场/引擎页走查结果见交付报告。
- Windows / macOS 安装包由 tag 触发的 GitHub Actions 构建。

## 已知边界

- Qwen 对话在 2 核 CPU 上约 0.5–2 tok/s（上游全驻留 0.99–1.20 tok/s），是「验证层存储前向」而非日常聊天后端；4 GB 机器建议 `dev_layers ≤ 8`，即使 4 层每 token 仍读盘约 895 MB（LRU 顺序扫描在容量 < 24 层时每趟都会换出全部层）。
- DeepSeek V4.1-Flash 系列 233 GB 起步，个人机器不可直接运行，只保证目录信息与来源链接准确。
- Agent 观测溢出只改回填给模型的内容，不改变工具本身的返回值与审计记录；`read_file` 的单文件 1 MB 上限仍适用。
- hybrid-engine 仿真层、Magnitude 的边界同 4.19.1 说明。

## 升级与回滚

- 升级：直接安装本版安装包覆盖旧版；配置、模型目录、会话记忆均在用户目录不受影响。
- 回滚：重新安装 v4.19.0 安装包即可；4.19.2 未修改任何数据文件格式。`~/.kevrai/agent-spills/` 可整目录删除。

## 安装包 SHA256

以 Release 附件里的 `SHA256SUMS.txt` 为准（由 release 工作流对安装包/归档计算）。