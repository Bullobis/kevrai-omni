# Kevrai Omni v4.18.7

> 2026-12-05。Linux AppImage/deb、Windows NSIS 安装器 + 便携 zip、macOS dmg（x64 + arm64）由 GitHub Actions 原生构建。安装包内置冻结 sidecar 与 pip-runner。

## 重点变化

- **Agent 可以选择自己的代码工作区**：在「AI Agent → 执行方式」里通过系统文件夹选择器指定任意项目目录，不再被限制在应用数据目录下的固定 `agent/workspace`。选择结果会持久化，重启后保留；可一键恢复默认。
- **文件工具支持工作区内绝对路径**：`read_file` / `write_file` / `edit_file` / `edit_lines` / `list_dir` / `search_text` 现在同时接受相对路径和绝对路径。绝对路径必须落在当前工作区内，路径守卫、`..` 拒绝和符号链接逃逸检查继续生效。
- **大文件按行读取**：`read_file` 新增 `offset` / `limit`，返回 `start_line` / `end_line` / `line_count`；带行号时行号与文件真实行号一致，不需要为了看中段而整文件读入。
- **工具提示同步更新**：Agent 的系统提示会明确告知当前工作区边界；项目不在工作区时先请用户切换，而不是尝试越界访问。

## 安全与边界

- 工作区根目录只能由用户在原生文件夹选择器中修改，模型不能通过工具调用改根目录。
- 选择状态与命令审计写在应用数据目录，不写进用户项目，避免只读仓库或 Git 工作树被污染。
- 删除、移动、重命名仍通过需审批的 Shell 完成；本次没有放宽命令执行权限。

## 修复

- **CI mypy 类型错误**：`structured_output.py` 的类型映射显式标注为 `dict[str, Any]`，恢复 CI 的零 mypy 错误门禁。
- **无 torch 环境的测试**：LTX FP8 用例在缺少 torch 时跳过，不再把“依赖缺失”误报成产品回归。

## 验证

- Python 全量：**2920 passed，0 failed**（11:53）。
- Renderer 全量：**493 passed，0 failed**。
- `ruff check python/app python/tests`、`mypy python/app`、全部 Renderer/Electron JS `node --check`、`git diff --check` 均通过。
- 实机：Electron 中打开 AI Agent → 执行方式，确认工作区路径展示、选择后重载保留、恢复默认均正常；源码 sidecar 与冻结 sidecar 的 `/api/agent/workspace` 均返回一致结果。
- 版本一致性：`package.json` / `pyproject.toml` / `app.__version__` / catalog 均为 `4.18.7`。

## 已知限制

- 一次只能选一个工作区；多项目并行需要切换根目录。
- 没有内置逐文件撤销；写文件前仍会显示改动并等待确认，建议项目使用 Git。
- 工作区守卫是路径边界，不是操作系统沙箱；完整 Shell 模式仍按原有风险提示执行。
