# Kevrai Omni 4.19.7

本版把 12-23 技术雷达里“仍落后”的每一项 P2 遗留全部收口：MRTR 应用内输入表单、完整轨迹审阅界面、模板 Jinja 沙箱渲染与更多家族、外部 MCP 配置导入（连接器生态）、CI 依赖审计门归零、目录审计脚本静态告警清零，并逐项核实 5 个未核实项与 magi2 两条 unsupported 条目。

## 重点变化

### 1. MCP MRTR 交互输入：应用内表单弹窗
- 后端：`MCPManager` 增加待处理输入队列（`list_pending_inputs` / `submit_input` / `wait_for_user_input`）；侧车启动时把 `wait_for_user_input` 注册为默认 `input_handler`。工具调用遇到 `input_required`（elicitation）时会停住等待用户，最长 90s，超时按 **decline** 处理（绝不自动同意）。
- 新 API：`GET /api/mcp/input-requests` 列出等待中的请求；`POST /api/mcp/input-requests/{request_id}` 提交 `{action: accept|decline|cancel, content}`，未知 id 返回 404。
- 前端：新模块 `renderer/modules/mcp-input.js` 每 2.5s 轮询，按服务器给出的 JSON Schema 生成表单（string / number / boolean / enum / array），支持“发送 / 拒绝 / Esc”；Electron IPC `kevrai:mcp-input-requests`、`kevrai:mcp-respond-input` 与 preload/api 已接线。

### 2. Agent 轨迹审阅界面（只读回放）
- Agent 页新增“审阅轨迹”按钮：在当前页面弹窗中调用 `/api/agent/sessions/{id}/trace?replay=1`，展示结构校验摘要（步数 / 工具调用数 / 校验状态）和按时间顺序的步骤、工具调用参数、执行结果时间线，并可在弹窗内直接下载轨迹 JSON。
- 仅只读回放，不重跑任何工具，不修改会话。

### 3. 对话模板：Jinja 沙箱渲染 + 更多家族
- `chat_template.py` 新增 `render_with_jinja`：在 Jinja2 `ImmutableSandboxedEnvironment` 中执行模型自带模板（注册 `raise_exception` / `tojson` / `fromjson` / `strftime_now`，输出上限 16 MiB，拒绝非模板字符串），与 LM Studio 行为一致；沙箱阻止 `__class__` 等属性穿越。
- 新增 `render_auto` 三级策略：Jinja → 已审阅家族兜底 → `none`（附错误信息）；家族检测与兜底新增 `phi3`、`phi`、`zephyr`、`llama2`（连同既有 chatml/qwen、llama3、mistral、gemma、deepseek 共 9 类）。
- 新 API：`POST /api/chat-template/render`，body `{path, messages, add_generation_prompt?, tools?, prefer_jinja?}`，路径仍限制在 `MODELS_DIR` 内。

### 4. 连接器生态：导入 Claude Code / Codex / Cursor 的 MCP 配置
- 新增 `POST /api/mcp/import-external`：读取本机 `~/.claude.json`、`~/.claude/settings.json`、`~/.codex/config.toml`、`~/.cursor/mcp.json` 中的 MCP 服务器定义，按 stdio / streamable HTTP / SSE 导入；重名、shell 解释器命令、非法 URL 等逐条跳过并说明原因，不因单个文件损坏中断。
- 设置页 MCP 面板新增“导入外部配置”按钮，导入后自动刷新列表并提示导入/跳过数量。

### 5. CI 依赖审计门与静态告警
- `package.json` 增加按父包限定的 `overrides`：`minimatch 11.0.22`、`plist 6.0.2`、`semver 7.8.6`、`tar 8.2.0`，重新生成 lock 后本地 `npm audit` 报告 **0 vulnerabilities**，`npm ls --all` invalid=0；`electron-builder --linux --dir` 打包冒烟 EXIT=0。
- `scripts/audit_catalog_liveness.py` 的 3 条 ruff 告警（BLE001、两处 ISC004）修复，`ruff check` 全通过。
- `pip-audit` 门：CI 复核发现 Pillow 13.0.0（`requirements.txt` 传递依赖）命中 CVE-2026-137940，修复版本 13.1.0 截至 2026-12-24 尚未发布到 PyPI；本应用不使用 ImageMath 的整除/取模路径，按标准流程在 CI 中显式豁免该 CVE 并写明移除条件（Pillow 13.1.0 发布后移除），其余依赖 0 漏洞。

### 6. 目录与事实核查（2026-12-24）
- `magi2-preview`：复核确认上游 vLLM-Omni 已原生支持（仍需 8 卡），但本应用未集成 vLLM-Omni，更新说明为“已核实、暂不可本地运行”；`magi2-480b`：12-24 复核权重仍未开源，维持 coming_soon。
- 5 个未核实项全部查清：DeepSeek Harness 无“3”版本（最新 `dsh-v0.3.0-rc.4`）；Apple FastFrames 代码为 Apple Sample Code License、权重为非商业研究许可（apple-amlr），LingBot 部分 CC BY-NC-SA 4.0；Nemotron-Labs-Image-30B-A3B 为 NVIDIA License 仅非商业研究/评估、非 Diffusers、附 vLLM 推理代码；ZAYA1.5 有官方 GGUF 仓库且 Zaya1 已并入 llama.cpp（GGUF 路径为自回归解码）；`sgl-project.github.io` 12-24 复访 200，确认此前 503 为瞬时故障。

## 验证方式与结果

- `python3 -m pytest -q tests/`：全量通过。
- `ruff check .` / `mypy`：通过。
- 新增测试 `python/tests/test_v4197_review_and_mrtr.py`（10 条）：MRTR 队列接受/超时/非法动作、Jinja 渲染与沙箱拦截、三级回退、新家族检测与渲染、外部配置导入（Claude JSON / Codex TOML、重名与非法条目跳过）。
- `npm audit` = 0；`npm ls --all` invalid=0；`npx electron-builder --linux --dir` EXIT=0。
- `node --check`：Electron 主进程、preload、renderer 修改模块语法通过。

## 已知限制

- Jinja 沙箱覆盖标准过滤器与常用全局函数，与 vLLM / llama.cpp 的模板运行时可能存在细小差异；异常时自动回退到家族渲染器并附错误。
- 审阅界面为只读回放，不做 PR 级代码审阅；连接器为 MCP + 外部配置导入，不含各 SaaS 官方 OAuth 连接器与 IM 机器人插件。
- `magi2-preview` 仍不可在本应用本地运行（需要 vLLM-Omni 与 8×Hopper 级硬件）。

## 升级与回滚

- 升级：安装 4.19.7 安装包或替换 sidecar 与前端资源；数据目录（会话 SQLite、MCP 配置、依赖 lock）无破坏性变更。
- 回滚：安装 4.19.6 即可；新增端点不被旧版本使用，无数据迁移。

## 发布资产 SHA256（v4.19.7 实际构建）

- `88b64f673486db3dea958278d51614209d99551fa8dbc9e1cd1f1d5900aa694b`  `Kevrai-Omni-4.19.7-amd64.deb`
- `ab2bb43ceaf97d9dd74ebbd790d453498f2a45a8f6e29ed48ed33b2be808ceb6`  `Kevrai-Omni-4.19.7-arm64.dmg`
- `524a6d7f3ec5b8ef5efef8dfd63d2dd38f6631f334f02d6d78d492aa62a77ec4`  `Kevrai-Omni-4.19.7-x64.dmg`
- `641f4de70311a2fdfadb3c766e55fdac2f8d0138a8ae442aac677a1c570dbc3e`  `Kevrai-Omni-4.19.7-x64.exe`
- `6e74a677bf3fbf3966edda2ff8ddfdf9e986763df29f11a87e3c2cdd9074514f`  `Kevrai-Omni-4.19.7-x64.zip`
- `7f9959363829e45d989a82e2c1ad39d35beb43ccdc72a8e659a21f02e33a25d3`  `Kevrai-Omni-4.19.7-x86_64.AppImage`
- `675b85a8f9fd7b33cf093e98f1dbd4492c5ef0df6ba2d2efb2273cfcb9e3c7fa`  `sidecar-linux-x64.tar.gz`

- 发布页：<https://github.com/Bullobis/kevrai-omni/releases/tag/v4.19.7>
