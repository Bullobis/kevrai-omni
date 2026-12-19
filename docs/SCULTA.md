# Sculta — 纯 Rust 无头 3D/CAD 参数化建模引擎接入

上游：[wrong-nebula/sculta](https://github.com/wrong-nebula/sculta)（原名 Forma；GPL-3.0；v0.4.7，2026-12-14）。
它是 **AI 专用的无头多边形建模引擎**，与 Kevrai 里已接的神经 3D 生成（TripoSR / TRELLIS / Hunyuan3D，需要 GPU + 权重）
是互补关系：**CPU 即可、无权重、确定性、冷启动约 15 ms**，用声明式脚本建参数化/工程类模型，并可直接出工程图。

## 为什么接它

| 维度 | Sculta | 现有神经 3D（TripoSR 等） |
|---|---|---|
| 运行条件 | 纯 CPU，静态二进制约 4 MB（musl） | NVIDIA 显存 ≥6 GB + torch/diffusers + 数 GB 权重 |
| 输入 | `Sculta-Pipe` 脚本（`box|cyl|gear|bevel|shell|cut…` + 语义选择器） | 文字提示 / 单张图 |
| 输出 | 水密流形网格：GLB / STL / OBJ / STEP(AP214) / 3MF + 四视图 PNG + SVG 工程图 | GLB / OBJ / PLY 网格 |
| 质量校验 | 内置 `lint --critique`（壁厚、流形、装配体干涉接触图），确定性，零 token | 无 |
| 适用 | 零件、外壳、夹具、齿轮、法兰等功能性建模 | 有机造型 / 图片重建 |

职责不重叠：神经 3D 负责“长得像”，Sculta 负责“尺寸对、能制造、可装配”。

## Kevrai 里的实现

- **运行时**：`python/app/sculta_runtime.py`
  - CLI 发现顺序：`KEVRAI_SCULTA_BIN` 环境变量 → `<data_root>/engines/sculta/sculta(.exe)` → `PATH` 上的 `sculta`
    → 回退 `npx -y sculta-3d`（同版本 WASM，启动约 2 s；**没有** `inspect` 子命令）。
  - `install()`：按当前 OS/架构从 GitHub Release 下载官方资产（linux x86_64/aarch64 musl、macOS x86_64/arm64、Windows x86_64），
    用 `.sha256` 中与资产名对应那一行校验 SHA-256，只解包 `sculta` / `sculta-mcp`（忽略其它成员与路径穿越），
    落到 `engines/sculta/` 并 chmod 755；失败回退镜像 `ghproxy.net`。
  - `eval_script()`：把脚本写入 `<data_root>/outputs/3d/sculta/<时间戳>-<名>/model.sculta`，执行
    `eval --json --unit … --strict|--no-strict [--critique] [--scene] --out a.glb,b.step … --render preview.png --view quad|iso|… --size 128–1024 --draw blueprint.svg`，
    解析 stdout 最后一行 JSON（`NOTE:` 通知行被跳过），返回 `parts`（顶点/面/三角/亏格/体积/表面积/水密标记）、`lint`、
    `warnings`、已生成文件列表、PNG data URI、SVG 文本；脚本错误返回 `{ok:false,error,exit_code}`。
  - `lint_script()`：`lint --json --critique`，返回 `clean / findings / contacts / warnings`。
  - `inspect_model()`：`inspect --json <file>`（GLB/STL/OBJ），提取平面、孔（直径/轴线）、壁厚、对称性；仅原生二进制支持。
  - `spec(topic)`：`spec [--topic deform|curves|uv|remesh|scene]` 语言速查。
  - 约束：脚本 ≤ 20,000 字符、路径 ≤ 600 字符、不经过 shell（argv 列表）、单次超时 90 s（eval）/60 s（lint）/45 s（inspect）。
- **HTTP 路由**（`python/app/main.py`）：`GET /api/sculta/status?force=`、`POST /api/sculta/install`、`POST /api/sculta/eval`、
  `POST /api/sculta/lint`、`POST /api/sculta/inspect`、`GET /api/sculta/spec?topic=`。统一 `{ok:…}` 语义，失败不抛 5xx。
- **Electron / 渲染层**：`api:sculta:status|install|eval|lint|inspect|spec`（`electron/main.js` + `preload.js` + `renderer/modules/api.js`），
  界面在「3D 生成」页顶部卡片 `#sculta-card`（`renderer/modules/sculta.js`）：示例脚本（法兰盘 / 带盖外壳 / 马克杯 / 齿轮，均通过 strict+critique lint）、
  单位、导出格式多选（GLB/STL/OBJ/STEP/3MF）、四视图/单视图、尺寸、严格流形与 critique 开关、
  结果区显示四视图 PNG、部件表、lint 结论、文件路径与大小、可折叠 SVG 工程图、单文件「检查几何」。
  原生未安装时一键「安装 Sculta」，检测到 Node.js 时自动用 npx 回退可用。

## 实测（2026-12-19，2 核 4 GB 云主机，无 GPU）

- 原生 `sculta-linux-x86_64-musl.tar.gz`（4.1 MB）下载 + SHA-256 校验通过（`6372c368…`）。
- `eval --strict --critique` 法兰盘 + 5 种格式 + 四视图 PNG + SVG 工程图：进程总耗时约 0.03 s（引擎自报 8.3 ms）。
- 外壳（mm，两部件）`--scene`：`parts={case,lid}`，lint clean、warnings 0；杯子、齿轮 lint clean。
- 错误脚本 `bevel(rubbish)` → `{"ok":false,"error":"line 1: unknown identifier 'rubbish'"}`，exit_code=1。
- 安装流程：51.6 s（含 ~4.1 MB 下载）；npx 回退每次启动 1.8–2.2 s，无 `inspect`。

## 许可

Sculta 为 **GPL-3.0**，仅通过独立进程（CLI）调用、不链接、不修改其源码；Kevrai 本体许可不受影响。
如需分发原生二进制，请随包附带 GPL-3.0 文本与上游来源链接。
