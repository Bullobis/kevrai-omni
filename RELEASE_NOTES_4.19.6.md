# Kevrai Omni 4.19.6

本版收口 12-23 技术雷达里“我们落后了吗”的四项 P2 差距（MCP 新协议、轨迹导出/回放、对话侧模板解析、审阅入口），全部本地实现、可离线验证。

## 重点变化

### 1. Agent 会话轨迹导出与回放（ATIF-v1.0）
- 新增 `python/app/agent/trace_export.py`：把会话历史转成带 schema 的轨迹文档（steps：source / message / tool_calls / observation），提供结构校验与无副作用回放时间线（不重跑任何工具）。
- 新 API：`GET /api/agent/sessions/{id}/trace`（下载 JSON，`?replay=1` 附带扁平事件流）；Electron IPC `kevrai:agent-export-trace` 与 Agent 页“导出轨迹”按钮（中英文文案已补）。
- 导出内容仅限本机会话历史本身，不含隐藏提示词与模型权重。

### 2. MCP 2026-07-28 无状态核心：MRTR 交互输入
- `mcp_manager` 的 `tools/call` 现在处理服务器的 `input_required` 返回：解析 elicitation / roots 请求，带 `input_responses` 与 `request_state` 重试，最多 4 轮，超限报错不循环。
- 默认策略：未注册处理器时 elicitation 一律 **decline**，绝不自动同意；可通过 `MCPManager.set_input_handler(fn)` 注册回调（支持同步/异步）。不支持的输入类型（如 sampling）给出明确错误。
-  `server/discover` 探测与旧版 `initialize` 回退此前已存在，本次补齐交互输入这一半。

### 3. 对话侧本地模板解析
- 新增 `python/app/chat_template.py`：纯 Python 读取 GGUF 头与 KV 元数据（不依赖 `gguf` 包、不加载权重），提取 `tokenizer.chat_template`、tokenizer 型号、BOS/EOS id；无 GGUF 模板时回退读取 `tokenizer_config.json`。
- 识别模板家族（llama3 / gemma / mistral / deepseek / qwen / chatml / phi）与推理、工具调用标记；提供五类家族（chatml/qwen、llama3、mistral、gemma、deepseek）的兜底 prompt 渲染，未知家族明确报错而不是猜测。
- 新 API：`GET /api/chat-template/inspect?path=<models 目录内相对路径>`，路径解析后限制在 `MODELS_DIR` 内。

### 4. 其他
- 版本同步至 4.19.6（package.json / pyproject / catalog / 官网页面）。
- 新增测试 `python/tests/test_v4196_agent_upgrades.py`（14 条）：GGUF 解析、模板检测与渲染、轨迹校验/回放、Agent 导出、MRTR 接受/拒绝/轮数上限/不支持类型。
- 文档：`docs/TECH_RADAR.md` 追加“12-23 追平轮”，`docs/API.md` 补充两个新端点。

## 验证方式与结果

- `python3 -m pytest -q tests/`：全量通过（日志 /tmp/m24-pytest.log）。
- `ruff check` / `mypy`：新增与修改文件无告警。
- `node --check`：Electron 主进程、preload、renderer 模块语法通过。
- Electron 开发版实机冒烟：启动并调用 `/api/agent/sessions/{id}/trace`、`/api/chat-template/inspect`，页面“导出轨迹”按钮渲染正常。

## 已知限制

- 轨迹导出覆盖持久化在会话表中的消息与工具名/参数，不包含 ReAct scratchpad 的逐 token 推理内容。
- MRTR 默认 decline；应用内暂未提供交互弹窗让用户填写 elicitation 表单，接入方需调用 `set_input_handler`。
- GGUF 模板只做字符串检查，不执行 Jinja 模板；兜底渲染仅覆盖五类已知家族。
- 模板检查端点仅接受 `MODELS_DIR` 内的路径。
- 依赖审计门（npm `plist`/`minimatch`/`semver` 传递依赖）在本版发布时为已知遗留，已在 4.19.7 通过 `package.json` overrides 修复（`npm audit` 0 漏洞），不影响本版功能。

## 升级与回滚

- 升级：安装 4.19.6 安装包或替换 `sidecar` 与前端资源即可；数据目录（会话 SQLite、MCP 配置）无 schema 变更，向前兼容。
- 回滚：安装 4.19.5 即可；新增的轨迹导出与模板检查端点不被旧版本使用，无迁移成本。

## 安装包 SHA256


| 文件 | SHA256 |
|---|---|
| Kevrai-Omni-4.19.6-amd64.deb | `db40da1e3cfeada79f16a4c52a49fc9e7e8eca9136d29f4cb1d652f40c16d8f2` |
| Kevrai-Omni-4.19.6-arm64.dmg | `8606cde95e2873f56879a445178a0c75a89a91eeb2d4300703d73f1338908582` |
| Kevrai-Omni-4.19.6-x64.dmg | `0f806aeac805b7d602cc9349a0587cdd9fb674c38e60114b09bad860381f3056` |
| Kevrai-Omni-4.19.6-x64.exe | `973dfebc9cbd9f409066fa846e05ac08c3459107a81e7c32ed6280a9adb58352` |
| Kevrai-Omni-4.19.6-x64.zip | `eec506afe0ff2f5947c64bbc1d00b801e881b04c0798297d44c0b807e99aba9a` |
| Kevrai-Omni-4.19.6-x86_64.AppImage | `b93d1638f18187aac1b2e61b58b82dc489df90ad762dada856fd225aedc1efd4` |
| sidecar-linux-x64.tar.gz | `b6c844c9105c364d148d732f07d8854c8d82b69e27782fbeb18d51ae1adf70de` |
