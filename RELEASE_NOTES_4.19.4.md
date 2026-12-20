# Kevrai Omni v4.19.4

> 本版是 v4.19.3 之后的一次常规小版本发布，把 4.19.3 发布之后合入主干、但**没有进入 4.19.3 安装包**的两项新能力
> 正式带上所有平台安装包，并顺带升级 Electron 安全补丁与文档。

## 重点变化

### 1. Sculta：纯 Rust 无头参数化建模引擎（3D 生成页）

- 上游 [wrong-nebula/sculta](https://github.com/wrong-nebula/sculta)（原名 Forma，GPL-3.0，v0.4.7）。CPU 即可、无权重、确定性、冷启动约 15 ms，
  与已有的神经 3D 生成互补：神经 3D 负责「长得像」，Sculta 负责「尺寸对、能制造、可装配」。
- 新接口：`GET /api/sculta/status`、`POST /api/sculta/install`、`POST /api/sculta/eval`、`POST /api/sculta/lint`、
  `POST /api/sculta/inspect`、`GET /api/sculta/spec`；Electron IPC `api:sculta:status|install|eval|lint|inspect|spec`。
- 安装按当前 OS/架构从 GitHub Release 下载官方静态二进制并用 `.sha256` 校验（失败回退 `ghproxy.net` 镜像；找不到二进制时回退 `npx -y sculta-3d` WASM，约 2 s 启动、无 `inspect`）。
- 界面在「3D 生成」页顶部卡片 `#sculta-card`：示例脚本（法兰盘 / 带盖外壳 / 马克杯 / 齿轮，均通过 strict+critique lint）、
  单位、导出格式多选（GLB / STL / OBJ / STEP / 3MF）、四视图/单视图、尺寸、严格流形与 critique 开关；
  结果区显示四视图 PNG、部件表（顶点/面/三角/亏格/体积/表面积/水密）、lint 结论、文件路径与大小、可折叠 SVG 工程图、单文件「检查几何」。
- 护栏：脚本 ≤ 20,000 字符、不经过 shell（argv 列表）、超时 90 s（eval）/ 60 s（lint）/ 45 s（inspect）、只解包 `sculta` / `sculta-mcp`（忽略路径穿越）。
- 详见 `docs/SCULTA.md`。

### 2. LLM-as-a-Verifier：自验证择优（AI 引擎页）

- 上游 [llm-as-a-verifier/llm-as-a-verifier](https://github.com/llm-as-a-verifier/llm-as-a-verifier)（MIT，v0.3.0，论文 arXiv:2607.05391）。
  不换更强的模型，用同一模型多采样 k 条候选轨迹，再用它自己的 logprob 分布给候选两两打分，把「一次生成」变成「多选一」。
- 纯标准库实现（`python/app/verifier_runtime.py`，无新依赖）：细粒度 logprob 奖励（A–T 20 级量表，取期望而非采样字母）
  + 概率枢轴锦标赛 PPT（O(N·k) 比较，Bradley-Terry 软胜率，交换 A/B 槽位抵消位置偏置；同 `seed` 完全可复现）。
- 新接口：`GET /api/verifier/status`、`POST /api/verifier/config`、`POST /api/verifier/compare`、`POST /api/verifier/select`、
  `POST /api/verifier/usage/reset`；Electron IPC `api:verifier:status|config|compare|select|usage-reset`；
  「AI 引擎」页底部卡片 `#verifier-card`，内置 `coding` 评分标准预设并可自定义。
- **默认关闭**：卡片里打开「启用自验证择优」并保存后才生效；关闭时不发任何网络请求。卡片常驻提示：
  开启后速度会更慢、token 消耗成倍增加（N 条候选轨迹 + 多次成对校验），不用时随时关掉。
- 支持 DeepSeek（`api.deepseek.com`，`deepseek-flash` 即 DeepSeek V4.1 Flash，thinking + reasoning_effort）与任意 OpenAI 兼容端点（本地 vLLM / SGLang）。
- 详见 `docs/VERIFIER.md`。

### 3. 依赖安全补丁

- `electron` 45.3.3 → **45.8.2**；
- `electron-updater` 6.8.9 → **6.8.11**；
- `jsdom` 30.1.1 → **30.1.3**（开发/测试依赖）。
- 已核对：`electron-builder` 26.18.0 与 `builder-util-runtime` 9.7.0 已修复 CVE-2026-54672 / 54673；Electron 45.3.3 已高于 CVE-2026-115570 / CVE-2026-102672 的修复线，本次为跟随上游稳定版更新。

### 4. 文档与记录

- `README.md` 修正过期的版本号（v4.19.2 → v4.19.3 + 发布链接）与模型数量，并补充 Sculta、自验证择优（默认关闭）两条功能说明；
- `docs/TECH_RADAR.md` 新增 2026-12-20 维护轮记录（12 组检索结论、月度「我们落后了吗」对比）；
- `docs/bilibili-first-comments.md` 补记 BV1QmUBzeEMp 的首条置顶评论校验结果。

## 验证

- `npm run test:js`：85 个 JS 文件语法检查通过；
- Electron 主进程 `node --test electron/__tests__/*.test.js`：23 passed；i18n：24 passed；
- Renderer 全量：546 passed；
- Python 全量：3087 passed；`ruff check app tests` 通过；`mypy app/verifier_runtime.py app/sculta_runtime.py` 通过；
- `scripts/check-versions.sh`：全部声明版本一致 4.19.4；
- Electron 45.8.2 开发版实机（Xvfb + CDP）：窗口 title「Kevrai Omni」、AI 引擎页可见、`#verifier-card` 存在且状态「已关闭」、无 pageerror；
- 打包版（`electron-builder --linux --dir`）实机：冻结 sidecar 启动并连接、`#verifier-card` / `#sculta-card` 均存在、无 pageerror；
- 两个官网（https://kevrai.dpdns.org 与 https://kevrai-omni.pages.dev）：首页一致，/、/en/、/downloads/、/docs/ 均 200；
- 模型市场 catalog：models 263 条、engines 39 条，已含 `qwen4-35b-a3b`（2026-12-04）与 `deepseek-v4.1-flash-1214`，来源与字段已核对。

## 已知限制

- `npm audit` 在本环境镜像源上不可用（审计端点返回 NOT_IMPLEMENTED），CVE 通过 NVD / 安全厂商公告逐条人工核对；
- Sculta 的 WASM 回退（`npx -y sculta-3d`）不支持 `inspect`；
- 自验证择优默认关闭，开启后 token 消耗成倍增加、耗时更长；
- 自验证择优目前是卡片里手动粘贴候选轨迹 / 任务描述，尚未自动串联 Agent 的多条候选。

## 升级与回滚

- 升级：覆盖安装即可，用户数据目录 `<data_root>` 与已下载模型不受影响；旧的 4.19.0–4.19.3 可直接升级。
- 回滚：重新安装 v4.19.3 安装包即可；本版未改动用户数据格式，回滚无迁移步骤。
- 安装包 SHA256 见 Release 附件 `SHA256SUMS.txt`。