# DeepSeek Harness（deepseek-harness）源码参考笔记

- 上游：<https://github.com/deepseek-ai/deepseek-harness>，许可证 **MIT**（LICENSE: Copyright (c) 2026 DeepSeek）。
- 参考快照：`master` 提交 `d87fa15e`（2026-12-16，Merge PR #10654 "release dsh-0.3.0-0.3.0-rc.3 to master"），`package.json` 版本 **0.3.0-rc.3**；源码已拷到 `references/deepseek-harness/`（未入本仓库 git）。
- 形态：pnpm / TypeScript monorepo（`packages/*` 数十个包，`apps/*` CLI 与桌面壳），插件基于自研 `cordis` 上下文（`ctx.tools`、`ctx.llm`、`ctx.session`、`ctx.spillStore`…），文档在 `docs/`（`architecture.md`、`docs/subsystems/*.md`）。

## 读过的部分

| 文件 | 要点 |
|---|---|
| `docs/architecture.md` | 分层：`agent-loop` 主线很薄；工具执行、会话日志、压缩、spill、权限都是可选插件。 |
| `docs/subsystems/spill.md` + `packages/spill/*` | **Spill 存储**：`saveText` 只负责原样落盘并返回 locator + 取回提示；策略层（`spill-policy`）决定何时溢出：按估算 token 超 `maxInlineTokens` 时保存全文，模型侧只留 head + `\n\n[...]\n\n` + tail + 一行 `(N bytes omitted. Full formatted result stored at: <path>. <hint>)`。落盘失败不把成功调用变成错误，保持内联原文。 |
| `packages/spill/spill-local/src/store.ts` | 本地上游实现：私有根（0700）+ `sha256(sessionId)` 子目录 + `wx`（`O_CREAT|O_EXCL`）0600 独占写，防预置符号链接重定向。 |
| `packages/spill/spill-policy/src/index.ts` / `notice.ts` | `retainContent` 头尾保留预算、溢出通知格式，以及"通知本身不能超过预算"的守卫。 |
| `docs/subsystems/compaction.md` | 压缩是可选能力：`compaction/start`→`compaction/summary`→`compaction/end` 三个仅日志事件，先写锁再写摘要，崩溃时留下可检测的孤儿锁；摘要用 `user/message` + `surfaceOp:{op:'replace',startSeq,endSeq}` 替换旧区间。 |
| `packages/tools/*`（概览） | 工具执行管线含 pre/post-execute 决策点（`PostToolDecision`），spill-policy 即挂在这里。 |
| `docs/agent-lifecycle.md` | 会话生命周期事件驱动，模型调用/工具调用/轮次都有可重放记录。 |

## 对 Kevrai 的取舍（2026-12-17）

**已采纳**

- **工具观测溢出（spill）**：新增 `python/app/agent/spill.py`，`_format_observation()` 超过 `MAX_OBSERVATION_CHARS`（2000 字）时把完整 JSON 原样写入 `~/.kevrai/agent-spills/<sha256(session)[:16]>/<工具>-<时间>-<随机>.txt`（目录 0700、文件 `O_CREAT|O_EXCL` 0600、工具名进文件名前做白名单化），内联改为 head(1/3)+通知+tail(2/3)，通知里给出完整路径并提示用 `read_file` 读取；落盘失败退回旧版 `...(truncated)`，不把成功工具调用变失败。
- **只读例外**：`WorkspaceRuntime._resolve_readable()` 仅对 `read_file` 放开 spill 目录内的绝对路径；`write_file`/`edit_file` 与其它外部路径仍被拒绝（有测试锁住）。

**暂不采纳（成本/收益比不合适）**

- `cordis` 插件容器与 TypeScript 包拆分：Kevrai 的 Python Agent 是单进程 1.2k 行，拆成能力 seam 收益不大。
- 三事件压缩协议（start/summary/end + `surfaceOp`）：Kevrai 会话是条数裁剪（`history.py` 的 turns 分组），要做压缩需要先有 token 计量与持久会话日志；记为后续候选。
- 子代理/工作树/沙箱等重型编排：与 Kevrai 的本地小模型定位不匹配（4 GB 机器跑不动并行子代理）。

## 其它发现

- `docs/deepseek-llm-api-wire-extensions.md` 记录了 DSH 与 DeepSeek 模型 API 的线级扩展；Kevrai 接 DeepSeek 官方 API 时值得再读。
- 上游 `README` 标注其为实验性项目，`master` 上仍是 `0.3.0-rc.3`；接口变动频繁，不适合直接嵌入。