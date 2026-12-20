# LLM-as-a-Verifier — 自验证 / 概率枢轴锦标赛 best-of-N

上游：[llm-as-a-verifier/llm-as-a-verifier](https://github.com/llm-as-a-verifier/llm-as-a-verifier)（MIT，v0.3.0；论文 arXiv:2607.05391；斯坦福团队）。
一句话：**不换更强的模型，用同一模型多采样 k 条候选轨迹，再用它自己的 logprob 分布给候选两两打分，把“一次生成”变成“多选一”。**

## 关键结果（上游实测）

| 配置 | Pass@1 | LLM-as-a-Verifier | Oracle（上限） |
|---|---|---|---|
| Terminal-Bench 2.1 · DeepSeek V4 Flash 自验证 · Best-of-3 | 79.4% | **86.5% ±1.1%** | 92.1% |
| Terminal-Bench 2.1 · DeepSeek V4 Flash 自验证 · Best-of-5 | 78.7% | **88.0% ±0.6%** | 96.6% |
| Terminal-Bench 4.0 · Opus 5.5 轨迹，用更弱的 DeepSeek V4.1 Flash 当 verifier · Best-of-5 | 64.8% | **69.2% ±1.7%** | 78.8% |

- 自验证 Best-of-5 在 Terminal-Bench 2.1 上 88.0%，高于同图上的 Claude Fable 5（约 83%）/ Opus 4.8，单任务成本约 **$0.25**，约为 Fable 5 的 1/11（已按 DeepSeek 涨价后价格算）。
- **代价是 token 消耗成倍增加**：N 条完整轨迹 + `N + k(N−k) + C(k,2)` 次成对校验 × 评分标准数 × 重复次数 K。上游 v0.3.0 为了跑 ~100k token 的 Claude Code 轨迹，把 DeepSeek 输出预算默认提到 65536、推理强度 high。
- 延迟：候选并行生成，整体 ≈ 最长一条 rollout + 若干轮验证。

## 两个核心机制（Kevrai 已按 MIT 源码逐行移植为纯标准库实现）

1. **细粒度奖励（不是 Judge 标签）**  
   verifier 在 A–T 20 级量表上打分；不读采样出的那一个字母，而是取 `<score_A>` / `<score_B>` 位置上 token 概率分布的期望：
   `R = Σ p(letter)·φ(letter)`，归一化到 `[0,1]`（A=20 … T=1，0.5=无信息/失败回退）。
   DeepSeek API 直接返回带 logprobs 的答案，并融合 `>` 与字母（`>A`）；本地 vLLM/SGLang 在模型不主动吐分数标签时用 prefill + `structured_outputs` 把该位置约束到 20 个字母上读取分布。
2. **概率枢轴锦标赛 PPT（O(N·k) 而非 O(N²)）**  
   环赛（随机哈密顿环 N 对）消槽位偏置 → 环赛均值前 k 名当枢轴 → 所有非枢轴 vs 枢轴（+枢轴之间）用 Bradley-Terry `σ(R_a−R_b)` 累计软胜率 `w_i/c_i` → `argmax` 即最优；奇数重复交换 A/B 槽位抵消位置偏置。`k=1` 时比较数为 `2N−1`。

## Kevrai 实现

- **运行时**：`python/app/verifier_runtime.py`（纯标准库 `urllib`，无新依赖）
  - 配置：环境变量 `KEVRAI_VERIFIER_BASE_URL / _API_KEY / _MODEL / _EFFORT / _MAX_TOKENS` → `<data_root>/config/verifier.json` → 回退到 Kevrai 已保存的 vLLM 配置（`config/vllm.json`）。`api.deepseek.com` 自动进入 DeepSeek 模式（`thinking` + `reasoning_effort`，`deepseek-flash` 即 DeepSeek V4.1 Flash）。
  - `compare(problem, a, b, criteria, n_evaluations)` → `{ok, reward_a, reward_b, errors, usage}`。
  - `select(problem, candidates, criteria, n_evaluations, pivots, seed, max_workers)` → `{ok, index, best, scores, ranking, n_comparisons, pivots_used, errors, usage}`；同 `seed` 结果完全可复现；并发 `ThreadPoolExecutor`（≤16）。
  - 内置评分标准预设 `coding`（Terminal-Bench 2 的规范遵循 / 输出匹配 / 错误信号 + ground-truth note，英文原文），也可传 `{名称: 描述}` 或列表。
  - 用量统计 `USAGE`：calls / input / cached_input / output / reasoning tokens（线程安全）。
  - 护栏：problem ≤ 20k 字符、每条轨迹 ≤ 120k、候选 ≤ 8、K ≤ 8、base_url 仅 http(s)、响应 ≤ 64 MB、单次超时 180 s、所有调用失败时返回可读错误而不是静默平局。
- **HTTP 路由**（`main.py`）：`GET /api/verifier/status?probe=`、`POST /api/verifier/config`、`POST /api/verifier/compare`、`POST /api/verifier/select`、`POST /api/verifier/usage/reset`。
- **Electron / 界面**：`api:verifier:status|config|compare|select|usage-reset`；「AI 引擎」页底部卡片 `#verifier-card`（`renderer/modules/verifier.js`）：后端配置（地址 / 模型 / Key / 推理强度 / max_tokens）、任务描述、候选轨迹（`---` 分隔）、自定义评分标准、K / 枢轴 k / 种子、择优与两两比较结果（排名条 + 最优候选预览 + 调用数 + token 用量）。

## 开关（默认关闭）

这是一个**可选**功能：默认 `enabled=false`，卡片里打开「启用自验证择优」开关并保存后才生效；关闭后 `/api/verifier/compare`、`/api/verifier/select` 直接返回 `自验证择优已关闭`，不会发出任何网络请求，`/api/verifier/status` 也不会去探测后端。

卡片常驻提示：**开启后速度会更慢、token 消耗成倍增加**（N 条候选轨迹 + 多次成对校验），不用时随时关掉。配置保存在 `<data_root>/config/verifier.json` 的 `enabled` 字段，也可用环境变量 `KEVRAI_VERIFIER_ENABLED=1/0` 强制覆盖（环境变量优先于保存的配置）。

## 使用前提

需要一个**返回 token logprobs** 的 OpenAI 兼容 `/chat/completions`：
- 本地：`vllm serve <模型> --port 8000`（或 SGLang），base_url 填 `http://127.0.0.1:8000/v1`；Kevrai 的 vLLM 配置会被自动复用。
- 云端：DeepSeek 官方 API，base_url `https://api.deepseek.com`，模型 `deepseek-flash`，需 API Key。

## 实测（2026-12-20，离线 mock OpenAI 服务器，vLLM 形状）

- `compare`：HIGH vs LOW 候选 → `reward_a≈0.993`, `reward_b≈0.003`；K=2 时第二次请求 A/B 槽位交换；每次比较 1 次文本调用 + 2 次 prefill 约束调用；usage 的 input/cached/output/reasoning 精确累计。
- `select`：4 候选（BROKEN/PERFECT/MID/BROKEN）+ `k=2` → 9 次成对比较（4+4+1），选出 PERFECT，排名与分数同种子完全复现。
- DeepSeek 路径：请求体含 `thinking:{type:enabled}`、`reasoning_effort`、`logprobs:true`、`top_logprobs:20`，无 prefill 参数；`finish_reason='length'` 给出明确报错。
- 22 项 Python 测试全部通过。

## 许可

上游为 MIT（`Copyright (c) 2026 llm-as-a-verifier`）；本移植保留机制与提示词结构，已在文档与代码注释中注明来源。
